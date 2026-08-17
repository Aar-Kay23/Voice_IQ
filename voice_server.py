import asyncio
import json
import re
from contextlib import asynccontextmanager, AsyncExitStack
from typing import AsyncGenerator

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))
from voiceiq.config import get_settings
from voiceiq.models import LeadProfile
from voiceiq.orchestrator import InboundSalesOrchestrator, OutboundSalesOrchestrator
from voiceiq.tool_clients import MockSalesTools, ToolBroker
from voiceiq.voice_providers import KyutaiTtsProvider, KyutaiSttProvider


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    app.state.stack = AsyncExitStack()
    try:
        print("=" * 68)
        print("STARTING GPU VOICE SERVER")
        print("=" * 68)
        print("[SERVER] Loading Kyutai TTS & STT models into GPU memory...")
        app.state.tts = await app.state.stack.enter_async_context(KyutaiTtsProvider(settings))
        app.state.stt = await app.state.stack.enter_async_context(KyutaiSttProvider(settings))
        app.state.settings = settings
        print("[SERVER] Models loaded successfully! Ready for WebSocket connections.")
        yield
    finally:
        await app.state.stack.aclose()


app = FastAPI(lifespan=lifespan)

async def build_tool_broker(use_mock: bool, stack: AsyncExitStack) -> ToolBroker:
    print("[TOOLS] Using Sales Mock tools.")
    from voiceiq.filler import FillerAudioController
    settings = get_settings()
    filler = FillerAudioController(settings.voiceiq_filler_audio_dir, enabled=False)
    return ToolBroker(MockSalesTools(), filler)


@app.websocket("/ws/chat")
async def websocket_endpoint(websocket: WebSocket, mode: str = "outbound", use_mock: bool = False):
    await websocket.accept()
    tts: KyutaiTtsProvider = websocket.app.state.tts
    stt: KyutaiSttProvider = websocket.app.state.stt
    
    print(f"\n[CLIENT CONNECTED] Mode: {mode}")

    # For barge-in, we use an asyncio.Event per connection
    barge_in_event = asyncio.Event()

    # Receive task loop
    incoming_audio_queue = asyncio.Queue()

    async def receive_loop():
        try:
            while True:
                message = await websocket.receive()
                if "text" in message:
                    data = json.loads(message["text"])
                    if data.get("action") == "barge_in":
                        print("\n[BARGE-IN RECEIVED]", flush=True)
                        barge_in_event.set()
                elif "bytes" in message:
                    # Received a WAV chunk of user speech
                    await incoming_audio_queue.put(message["bytes"])
        except WebSocketDisconnect:
            print("\n[CLIENT DISCONNECTED]")
            await incoming_audio_queue.put(None)
        except Exception as e:
            print(f"\n[WS RECV ERROR] {e}")
            await incoming_audio_queue.put(None)

    recv_task = asyncio.create_task(receive_loop())

    async def speak_and_stream(text_input: AsyncGenerator[str, None] | str) -> None:
        print(f"\n[AGENT] ", end="", flush=True)
        barge_in_event.clear()
        
        if isinstance(text_input, str):
            async def _mock_stream(): yield text_input
            stream = _mock_stream()
        else:
            stream = text_input

        # Task to synthesize chunks and send via websocket
        audio_queue = asyncio.Queue()
        
        async def tts_sender():
            while True:
                item = await audio_queue.get()
                if item is None:
                    break
                tts_task, text_chunk = item
                try:
                    if barge_in_event.is_set():
                        break
                    audio_bytes = await asyncio.wait_for(tts_task, timeout=20.0)
                    if barge_in_event.is_set():
                        break
                    
                    # Send bytes to client (WAV data directly from our updated provider)
                    await websocket.send_bytes(audio_bytes)
                except asyncio.CancelledError:
                    break
                except Exception as exc:
                    print(f"\n[TTS ERROR] {exc}")
                finally:
                    audio_queue.task_done()

        sender_task = asyncio.create_task(tts_sender())
        buffer = ""
        
        try:
            async for token in stream:
                if barge_in_event.is_set():
                    print(" [INTERRUPTED]", flush=True)
                    break
                    
                buffer += token
                print(token, end="", flush=True)
                
                while True:
                    match = re.search(r'([.,?!;:])(?=\s|$)', buffer)
                    if not match:
                        break
                    idx = match.end()
                    chunk = buffer[:idx].strip()
                    buffer = buffer[idx:].lstrip()
                    if chunk and len(re.sub(r'[^a-zA-Z0-9]', '', chunk)) > 1:
                        clean_chunk = re.sub(r'[*_#]', '', chunk)
                        clean_chunk = re.sub(r'<[^>]+>', '', clean_chunk)
                        tts_task = asyncio.create_task(tts.synthesize(clean_chunk))
                        await audio_queue.put((tts_task, clean_chunk))
                        
            if buffer.strip() and not barge_in_event.is_set():
                chunk = buffer.strip()
                if len(re.sub(r'[^a-zA-Z0-9]', '', chunk)) > 1:
                    clean_chunk = re.sub(r'[*_#]', '', chunk)
                    clean_chunk = re.sub(r'<[^>]+>', '', clean_chunk)
                    tts_task = asyncio.create_task(tts.synthesize(clean_chunk))
                    await audio_queue.put((tts_task, clean_chunk))
                
            await audio_queue.put(None)
            await sender_task
        except asyncio.CancelledError:
            sender_task.cancel()
        
        # Tell the client we are done speaking so it can start local VAD!
        try:
            await websocket.send_json({"action": "agent_finished_speaking"})
        except Exception:
            pass

    try:
        async with AsyncExitStack() as stack:
            tools = await build_tool_broker(use_mock=use_mock, stack=stack)
            
            if mode == "outbound":
                lead = LeadProfile(
                    name="Abhishek",
                    role="Engineering Leader",
                    company_size="500-1000",
                    industry="Enterprise Software",
                )
                agent = OutboundSalesOrchestrator(tools, lead=lead)
            else:
                agent = InboundSalesOrchestrator(tools)

            await speak_and_stream(await agent.start())

            while True:
                # Wait for next audio chunk from client
                audio_bytes = await incoming_audio_queue.get()
                if audio_bytes is None:
                    break # Client disconnected
                
                print("\n[STT] Audio received. Running inference...", flush=True)
                user_text = await stt.transcribe_audio_chunk(audio_bytes)
                
                if not user_text:
                    await speak_and_stream("I didn't hear anything. Please go ahead.")
                    continue
                
                print(f"[CUSTOMER] {user_text}")
                if user_text.lower() in {"exit", "quit", "bye", "hang up", "thank you bye"}:
                    await speak_and_stream("Thank you for calling, have a good day.")
                    break
                
                response_stream = agent.handle_user_turn_stream(user_text)
                await speak_and_stream(response_stream)
                print()
    finally:
        recv_task.cancel()
        print("\n[CALL ENDED]")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("voice_server:app", host="0.0.0.0", port=8000)
