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
        print("[SERVER] Loading Silero VAD into GPU memory...")
        try:
            import torch
            vad_model, utils = torch.hub.load(repo_or_dir='snakers4/silero-vad', model='silero_vad', force_reload=False)
            app.state.vad_model = vad_model
        except Exception as e:
            print(f"Warning: silero-vad could not be loaded: {e}")
            app.state.vad_model = None
            
        print("[SERVER] Models loaded successfully! Ready for WebSocket connections.")
        yield
    finally:
        await app.state.stack.aclose()


app = FastAPI(lifespan=lifespan)

async def build_tool_broker(use_mock: bool, stack: AsyncExitStack, websocket: WebSocket = None) -> ToolBroker:
    print("[TOOLS] Using Sales Mock tools.")
    from voiceiq.filler import FillerAudioController
    settings = get_settings()
    filler = FillerAudioController(settings.voiceiq_filler_audio_dir, websocket=websocket, enabled=False, delay_seconds=0.1)
    return ToolBroker(MockSalesTools(), filler)


@app.websocket("/ws/chat")
async def websocket_endpoint(websocket: WebSocket, mode: str = "outbound", use_mock: bool = False):
    await websocket.accept()
    tts: KyutaiTtsProvider = websocket.app.state.tts
    stt: KyutaiSttProvider = websocket.app.state.stt
    
    vad_model = websocket.app.state.vad_model
    
    print(f"\n[CLIENT CONNECTED] Mode: {mode}")

    # For barge-in, we use an asyncio.Event per connection
    barge_in_event = asyncio.Event()

    # Receive task loop
    incoming_audio_queue = asyncio.Queue()
    has_spoken = False
    silence_frames = 0

    async def receive_loop():
        nonlocal has_spoken, silence_frames
        import numpy as np
        import torch
        import io
        import scipy.io.wavfile as wavfile
        
        audio_buffer = []
        sample_rate = 16000
        chunk_size = 512 # frames
        # Wait 0.6 seconds of silence before deciding the user is finished speaking (drastically lowers perceived STT latency)
        max_silence_frames = int((sample_rate / chunk_size) * 0.6)
        
        byte_buffer = bytearray()
        
        try:
            while True:
                message = await websocket.receive()
                if "text" in message:
                    data = json.loads(message["text"])
                    if data.get("action") == "barge_in":
                        print("\n[BARGE-IN RECEIVED]", flush=True)
                        barge_in_event.set()
                elif "bytes" in message:
                    byte_buffer.extend(message["bytes"])
                    
                    # Process in 512-frame (1024 byte) chunks for VAD
                    while len(byte_buffer) >= chunk_size * 2:
                        chunk_bytes = byte_buffer[:chunk_size * 2]
                        byte_buffer = byte_buffer[chunk_size * 2:]
                        
                        chunk_np = np.frombuffer(chunk_bytes, dtype=np.int16).astype(np.float32) / 32767.0
                        audio_buffer.append(chunk_np)
                        
                        if vad_model is not None:
                            tensor_chunk = torch.from_numpy(chunk_np)
                            speech_prob = vad_model(tensor_chunk, sample_rate).item()
                            
                            if speech_prob > 0.5:
                                if not has_spoken:
                                    print("\r\033[K[VAD] Speech detected! (Barge-in)", flush=True)
                                    barge_in_event.set()
                                    if len(audio_buffer) > 0:
                                        full_audio_np = np.concatenate(audio_buffer, axis=0)
                                    else:
                                        full_audio_np = chunk_np
                                    await incoming_audio_queue.put(("start_speech", full_audio_np))
                                    audio_buffer = []
                                else:
                                    await incoming_audio_queue.put(("audio_chunk", chunk_np))
                                    
                                has_spoken = True
                                silence_frames = 0
                            else:
                                if has_spoken:
                                    silence_frames += 1
                                    await incoming_audio_queue.put(("audio_chunk", chunk_np))
                                else:
                                    # Keep a rolling buffer of 10 chunks (~0.32s) before speech
                                    if len(audio_buffer) > 10:
                                        audio_buffer.pop(0)
                                    
                            if has_spoken and silence_frames > max_silence_frames:
                                print("\n[VAD] Silence detected — finishing transcript...", flush=True)
                                await incoming_audio_queue.put(("end_speech", None))
                                
                                audio_buffer = []
                                has_spoken = False
                                silence_frames = 0
        except WebSocketDisconnect:
            print("\n[CLIENT DISCONNECTED]")
            await incoming_audio_queue.put(None)
        except Exception as e:
            print(f"\n[WS RECV ERROR] {e}")
            await incoming_audio_queue.put(None)

    recv_task = asyncio.create_task(receive_loop())

    async def speak_and_stream(text_input: AsyncGenerator[str, None] | str, tools_ref=None) -> None:
        nonlocal has_spoken, silence_frames
        
        # Reset VAD state so it doesn't immediately barge-in on itself
        has_spoken = False
        silence_frames = 0
        barge_in_event.clear()
        
        print(f"\n[AGENT] ", end="", flush=True)
        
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
                tts_task, chunk_text = item
                try:
                    if barge_in_event.is_set():
                        break
                    audio_chunk = await asyncio.wait_for(tts_task, timeout=20.0)
                    
                    if barge_in_event.is_set():
                        break
                    
                    try:
                        await websocket.send_json({"type": "agent_text", "text": chunk_text})
                        await websocket.send_bytes(audio_chunk)
                    except Exception:
                        break
                except Exception as exc:
                    print(f"\n[TTS ERROR] {exc}")
                finally:
                    audio_queue.task_done()

        sender_task = asyncio.create_task(tts_sender())
        buffer = ""
        first_token_received = False
        
        try:
            async for token in stream:
                if not first_token_received:
                    first_token_received = True
                    if tools_ref and hasattr(tools_ref, 'filler'):
                        await tools_ref.filler.stop()
                        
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
            tools = await build_tool_broker(use_mock=use_mock, stack=stack, websocket=websocket)
            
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

            await speak_and_stream(await agent.start(), tools_ref=tools)

            moshi_stream = None
            
            while True:
                # Wait for next event from receive_loop
                event = await incoming_audio_queue.get()
                if event is None:
                    break # Client disconnected
                
                msg_type, payload = event
                
                if msg_type == "start_speech":
                    # Start filler since they started speaking? No, filler is for agent thinking.
                    moshi_stream = await stt.start_stream()
                    await asyncio.to_thread(moshi_stream.push_audio, payload)
                    
                elif msg_type == "audio_chunk":
                    if moshi_stream:
                        transcript = await asyncio.to_thread(moshi_stream.push_audio, payload)
                        # Could send interim transcript here to frontend if we wanted
                        if transcript:
                            try:
                                await websocket.send_json({"type": "interim_text", "text": transcript})
                            except Exception:
                                pass
                        
                elif msg_type == "end_speech":
                    if moshi_stream:
                        # Wait for the final padding and EOS processing
                        user_text = await asyncio.to_thread(moshi_stream.end_stream)
                        moshi_stream = None
                        
                        if not user_text:
                            await speak_and_stream("I didn't hear anything. Please go ahead.", tools_ref=tools)
                            continue
                        
                        print(f"[CUSTOMER] {user_text}")
                        try:
                            await websocket.send_json({"type": "customer_text", "text": user_text})
                        except Exception:
                            pass
                            
                        if user_text.lower() in {"exit", "quit", "bye", "hang up", "thank you bye"}:
                            await speak_and_stream("Thank you for calling, have a good day.", tools_ref=tools)
                            break
                        
                        # LLM + TTS
                        response_stream = agent.handle_user_turn_stream(user_text)
                        await speak_and_stream(response_stream, tools_ref=tools)
                        
                        print()
    finally:
        recv_task.cancel()
        print("\n[CALL ENDED]")


from fastapi.staticfiles import StaticFiles
app.mount("/", StaticFiles(directory="frontend", html=True), name="frontend")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("voice_server:app", host="0.0.0.0", port=8000)
