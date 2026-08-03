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

    import io
    import wave
    import warnings
    import sounddevice as sd
    from voiceiq.voice_providers import SarvamSaarasStt

    settings = get_settings()
    if not settings.sarvam_api_key:
        raise RuntimeError("SARVAM_API_KEY is missing from .env")

    import numpy as np

    print("\n[MIC] Listening... (speak now, will auto-stop on silence)")

    final_transcript = ""
    raw_audio = bytearray()
    
    # Pre-roll buffer to keep a little bit of audio before VAD triggers
    from collections import deque
    pre_roll = deque(maxlen=10) # 300ms pre-roll

    # --- PHASE 1: Collect Mic Audio locally ---
    stream = sd.InputStream(samplerate=16000, channels=1, dtype="int16", blocksize=480)
    stream.start()

    is_speaking = False
    silent_frames = 0
    speech_frames = 0
    MAX_SILENT_FRAMES = 25  # 750ms cutoff
    RMS_THRESHOLD = 50      # Lowered threshold significantly

    try:
        while True:
            chunk, _ = await asyncio.to_thread(stream.read, 480)
            chunk_bytes = chunk.tobytes()

            # Calculate RMS energy of the audio chunk
            chunk_arr = np.frombuffer(chunk_bytes, dtype=np.int16)
            rms = np.sqrt(np.mean(chunk_arr.astype(np.float32)**2))
            
            # Print a tiny live volume meter for debugging
            meter = "|" * min(int(rms / 20), 20)
            status = "SPEAKING" if is_speaking else "silence"
            print(f"\r\033[K[MIC] {status:<8} RMS: {rms:4.0f} {meter}", end="", flush=True)

            speech = rms > RMS_THRESHOLD

            if speech:
                speech_frames += 1
                if speech_frames > 2:  # Just 60ms of volume to trigger
                    is_speaking = True
                silent_frames = 0
            elif is_speaking:
                silent_frames += 1
            else:
                speech_frames = 0

            if is_speaking:
                raw_audio.extend(chunk_bytes)
            else:
                pre_roll.append(chunk_bytes)

            # Once we've heard solid speech and 750ms of silence → stop recording
            if is_speaking and silent_frames >= MAX_SILENT_FRAMES:
                print("\r\033[K[VAD] Silence detected — processing audio...", end="", flush=True)
                break
    finally:
        stream.stop()
        stream.close()

    # --- PHASE 2: Convert to WAV and send to Sarvam ---
    try:
        full_audio = bytearray()
        for b in pre_roll:
            full_audio.extend(b)
        full_audio.extend(raw_audio)

        wav_io = io.BytesIO()
        with wave.open(wav_io, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(bytes(full_audio))

        async with SarvamSaarasStt(settings) as sarvam:
            final_transcript = await sarvam.transcribe_file(wav_io.getvalue())
            
        print(f"\r\033[K[CUSTOMER] {final_transcript}", flush=True)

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

