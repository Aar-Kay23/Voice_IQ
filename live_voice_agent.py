from __future__ import annotations

import argparse
import asyncio
import io
import re
import subprocess
import sys
from contextlib import AsyncExitStack

import numpy as np
import sounddevice as sd
import soundfile as sf
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))
from voiceiq.config import get_settings
from voiceiq.filler import FillerAudioController
from voiceiq.models import LeadProfile
from voiceiq.orchestrator import InboundSalesOrchestrator, OutboundSalesOrchestrator
from voiceiq.tool_clients import MockSalesTools, ToolBroker
from voiceiq.voice_providers import SmallestAiTts


def configure_stdout() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def play_audio(audio_bytes: bytes) -> None:
    data, samplerate = sf.read(io.BytesIO(audio_bytes))
    sd.play(data, samplerate)
    sd.wait()


def speak_windows_local(text: str) -> None:
    clean_text = text.replace('"', "'").replace("\n", " ")
    cmd = (
        "Add-Type -AssemblyName System.Speech; "
        "$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f'$synth.Speak("{clean_text}")'
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", cmd], check=False, capture_output=True, text=True)


from typing import AsyncGenerator

async def speak_and_play(text_input: AsyncGenerator[str, None] | str, tts: SmallestAiTts, filler: FillerAudioController | None = None) -> None:
    print(f"\n[AGENT] ", end="", flush=True)
    
    if isinstance(text_input, str):
        async def _mock_stream():
            yield text_input
        stream = _mock_stream()
    else:
        stream = text_input

    audio_queue = asyncio.Queue()
    
    async def audio_player():
        first = True
        while True:
            item = await audio_queue.get()
            if item is None:
                break
            tts_task, text_chunk = item
            try:
                audio_bytes = await asyncio.wait_for(tts_task, timeout=20.0)
                if first and filler:
                    await filler.stop()
                    first = False
                await asyncio.to_thread(play_audio, audio_bytes)
            except Exception as exc:
                if first and filler:
                    await filler.stop()
                    first = False
                print(f"\n[TTS FALLBACK] {type(exc).__name__}: {exc}. Using local Windows voice...")
                await asyncio.to_thread(speak_windows_local, text_chunk)
            audio_queue.task_done()
            
    player_task = asyncio.create_task(audio_player())
    
    buffer = ""
    async for token in stream:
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
                clean_chunk = re.sub(r'[*_#]', '', chunk) # Strip markdown
                clean_chunk = re.sub(r'<[^>]+>', '', clean_chunk) # Strip leaked XML tool calls
                tts_task = asyncio.create_task(tts.synthesize(clean_chunk))
                await audio_queue.put((tts_task, clean_chunk))
                
    if buffer.strip():
        chunk = buffer.strip()
        if len(re.sub(r'[^a-zA-Z0-9]', '', chunk)) > 1:
            clean_chunk = re.sub(r'[*_#]', '', chunk) # Strip markdown
            clean_chunk = re.sub(r'<[^>]+>', '', clean_chunk) # Strip leaked XML tool calls
            tts_task = asyncio.create_task(tts.synthesize(clean_chunk))
            await audio_queue.put((tts_task, clean_chunk))
        
    await audio_queue.put(None)
    await player_task



async def next_customer_turn(text_queue: list[str]) -> str:
    if text_queue:
        user_text = text_queue.pop(0)
        print(f"\n[CUSTOMER TEXT] {user_text}")
        return user_text

    import websockets
    import json
    import sounddevice as sd
    import numpy as np

    settings = get_settings()
    if not settings.deepgram_api_key or settings.deepgram_api_key == "YOUR_DEEPGRAM_KEY_HERE":
        raise RuntimeError("DEEPGRAM_API_KEY is missing from .env")

    url = "wss://api.deepgram.com/v1/listen?model=nova-2&encoding=linear16&sample_rate=16000&endpointing=1000&interim_results=true"
    headers = {"Authorization": f"Token {settings.deepgram_api_key}"}

    final_transcript = ""
    stop_event = asyncio.Event()
    import time
    last_speech_time = time.time()
    has_spoken = False

    async def sender(ws):
        nonlocal last_speech_time, has_spoken
        stream = sd.InputStream(samplerate=16000, channels=1, dtype="int16", blocksize=480)
        stream.start()
        
        print(f"\r\033[K[MIC] Listening... (Speak now, auto-stops on silence)", flush=True)
        
        try:
            while not stop_event.is_set():
                chunk, _ = await asyncio.to_thread(stream.read, 480)
                await ws.send(chunk.tobytes())
                
                current_time = time.time()
                if has_spoken:
                    if current_time - last_speech_time > 1.8:
                        print("\n[VAD] Silence detected — finishing listening...", flush=True)
                        stop_event.set()
                        break
                else:
                    if current_time - last_speech_time > 8.0:
                        print("\n[VAD] No speech detected — timing out...", flush=True)
                        stop_event.set()
                        break
        finally:
            stream.stop()
            stream.close()
            try:
                await ws.send(json.dumps({"type": "CloseStream"}))
            except Exception:
                pass

    async def receiver(ws):
        nonlocal final_transcript, last_speech_time, has_spoken
        try:
            while not stop_event.is_set():
                msg = await ws.recv()
                data = json.loads(msg)
                if data.get("type") == "Results":
                    is_final = data.get("is_final", False)
                    alts = data.get("channel", {}).get("alternatives", [])
                    if alts:
                        sentence = alts[0].get("transcript", "")
                        if sentence:
                            has_spoken = True
                            last_speech_time = time.time()
                            print(f"\r\033[K[INTERIM] {sentence}", end="", flush=True)
                        if is_final and sentence:
                            final_transcript += sentence + " "
                    if data.get("speech_final"):
                        stop_event.set()
                        break
                elif data.get("type") in ("UtteranceEnd", "CloseStream"):
                    break
        except (asyncio.CancelledError, websockets.exceptions.ConnectionClosed):
            pass

    try:
        async with websockets.connect(url, additional_headers=headers) as ws:
            sender_task = asyncio.create_task(sender(ws))
            receiver_task = asyncio.create_task(receiver(ws))
            
            await sender_task # wait for silence
            
            try:
                async with asyncio.timeout(2.0):
                    await receiver_task # Wait for final Deepgram flush
            except asyncio.TimeoutError:
                pass
            
            stop_event.set()
    except Exception as e:
        print(f"\n[STT ERROR] {e}")

    print()
    return final_transcript.strip()


async def build_tool_broker(use_mock: bool, stack: AsyncExitStack) -> ToolBroker:
    settings = get_settings()
    filler = FillerAudioController(settings.voiceiq_filler_audio_dir, enabled=False)
    
    print("[TOOLS] Using Sales Mock tools. No real CRM MCP will be written yet.")
    return ToolBroker(MockSalesTools(), filler)


async def run_live_call(mode: str = "inbound", use_mock: bool = False, text_turns: list[str] | None = None) -> None:
    configure_stdout()
    settings = get_settings()
    text_queue = text_turns or []

    print("=" * 68)
    print(f"VOICEIQ LIVE SALES AGENT - {mode.upper()} MODE")
    print("=" * 68)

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
            
        tts = await stack.enter_async_context(SmallestAiTts(settings))

        await speak_and_play(await agent.start(), tts)

        empty_turns = 0
        while True:
            try:
                user_text = await next_customer_turn(text_queue)
            except Exception as exc:
                print(f"[STT WARNING] {type(exc).__name__}: {exc}")
                await speak_and_play("I'm sorry, I couldn't hear that clearly. Could you repeat that?", tts)
                continue

            if not user_text:
                empty_turns += 1
                if empty_turns == 1:
                    await speak_and_play("I didn't hear anything. Please go ahead.", tts)
                else:
                    print("[MIC] No speech detected. Still listening...")
                continue

            empty_turns = 0
            print(f"[CUSTOMER] {user_text}")
            if user_text.lower() in {"exit", "quit", "bye", "hang up", "thank you bye"}:
                await speak_and_play("Thank you for calling, have a good day.", tts)
                break

            tools.filler.begin_turn()
            await tools.filler.start("generic")
            response_stream = agent.handle_user_turn_stream(user_text)
            await speak_and_play(response_stream, tts, filler=tools.filler)
            print() # add a newline after the stream is done

    print("\n[CALL ENDED]")
    print("=" * 68)


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="VoiceIQ Live Sales Voice Agent")
    parser.add_argument(
        "--mode",
        choices=["inbound", "outbound"],
        default="inbound",
        help="Run as inbound or outbound sales agent",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Use local mock tools instead of the Pluggy MCP servers",
    )
    parser.add_argument(
        "--text",
        action="append",
        default=None,
        help="Simulate one customer turn. Pass multiple --text values for a full test call.",
    )
    args = parser.parse_args()

    asyncio.run(run_live_call(mode=args.mode, use_mock=args.mock, text_turns=args.text))

if __name__ == "__main__":
    main()

