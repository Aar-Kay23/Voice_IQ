from __future__ import annotations

import argparse
import asyncio
import io
import re
import subprocess
import sys
import time
from contextlib import AsyncExitStack

import numpy as np
import sounddevice as sd
import soundfile as sf
from pathlib import Path
import torch

sys.path.insert(0, str(Path(__file__).parent / "src"))
from voiceiq.config import get_settings
from voiceiq.filler import FillerAudioController
from voiceiq.models import LeadProfile
from voiceiq.orchestrator import InboundSalesOrchestrator, OutboundSalesOrchestrator
from voiceiq.tool_clients import MockSalesTools, ToolBroker
from voiceiq.voice_providers import KyutaiTtsProvider, KyutaiSttProvider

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


from typing import AsyncGenerator

# Global event for barge-in detection
barge_in_event = asyncio.Event()

async def speak_and_play(text_input: AsyncGenerator[str, None] | str, tts: KyutaiTtsProvider, filler: FillerAudioController | None = None) -> None:
    print(f"\n[AGENT] ", end="", flush=True)
    barge_in_event.clear()
    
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
                if barge_in_event.is_set():
                    break
                audio_bytes = await asyncio.wait_for(tts_task, timeout=20.0)
                if first and filler:
                    await filler.stop()
                    first = False
                
                if barge_in_event.is_set():
                    break
                    
                # We use a separate thread for sounddevice playback
                # To support barge-in perfectly, we would need a stream with a callback
                # For simplicity, we just check if barge_in is set before playing the chunk
                # and sd.stop() when barge-in happens
                await asyncio.to_thread(play_audio, audio_bytes)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                if first and filler:
                    await filler.stop()
                    first = False
                print(f"\n[TTS ERROR] {type(exc).__name__}: {exc}")
            finally:
                audio_queue.task_done()
            
    player_task = asyncio.create_task(audio_player())
    
    buffer = ""
    try:
        async for token in stream:
            if barge_in_event.is_set():
                print("\n[BARGE-IN DETECTED, STOPPING SPEECH]", flush=True)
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
        await player_task
    except asyncio.CancelledError:
        player_task.cancel()
        sd.stop()

# VAD Loading
try:
    vad_model, utils = torch.hub.load(repo_or_dir='snakers4/silero-vad', model='silero_vad', force_reload=False)
    (get_speech_timestamps, save_audio, read_audio, VADIterator, collect_chunks) = utils
except Exception as e:
    print(f"Warning: silero-vad could not be loaded: {e}")
    vad_model = None

async def next_customer_turn(text_queue: list[str], stt_provider: KyutaiSttProvider) -> str:
    if text_queue:
        user_text = text_queue.pop(0)
        print(f"\n[CUSTOMER TEXT] {user_text}")
        return user_text

    if vad_model is None:
        return ""

    sample_rate = 16000
    chunk_size = 512
    
    stream = sd.InputStream(samplerate=sample_rate, channels=1, dtype="float32", blocksize=chunk_size)
    stream.start()
    print(f"\r\033[K[MIC] Listening... (Speak now, auto-stops on silence)", flush=True)
    
    audio_buffer = []
    has_spoken = False
    silence_frames = 0
    max_silence_frames = int((sample_rate / chunk_size) * 1.5) # 1.5 seconds of silence
    
    try:
        while True:
            chunk, _ = await asyncio.to_thread(stream.read, chunk_size)
            audio_buffer.append(chunk)
            
            # Check VAD
            tensor_chunk = torch.from_numpy(chunk.flatten())
            speech_prob = vad_model(tensor_chunk, sample_rate).item()
            
            if speech_prob > 0.5:
                if not has_spoken:
                    print("\r\033[K[VAD] Speech started...", end="", flush=True)
                    # Trigger barge-in if the agent was speaking
                    barge_in_event.set()
                    sd.stop() # stop any currently playing agent audio
                has_spoken = True
                silence_frames = 0
            else:
                if has_spoken:
                    silence_frames += 1
                    
            if has_spoken and silence_frames > max_silence_frames:
                print("\n[VAD] Silence detected — transcribing...", flush=True)
                break
                
            if not has_spoken and len(audio_buffer) > (sample_rate / chunk_size) * 10:
                print("\n[VAD] No speech detected for 10s — timing out...", flush=True)
                break
                
    finally:
        stream.stop()
        stream.close()

    if not has_spoken:
        return ""

    # Compile the audio buffer to bytes (WAV format) for STT
    import io
    import scipy.io.wavfile as wavfile
    audio_np = np.concatenate(audio_buffer, axis=0)
    audio_np = (audio_np * 32767).astype(np.int16) # Convert back to int16 for wav
    
    byte_io = io.BytesIO()
    wavfile.write(byte_io, sample_rate, audio_np)
    wav_bytes = byte_io.getvalue()
    
    print("[STT] Running Kyutai STT-1B inference...", flush=True)
    transcript = await stt_provider.transcribe_audio_chunk(wav_bytes)
    return transcript.strip()


async def build_tool_broker(use_mock: bool, stack: AsyncExitStack) -> ToolBroker:
    settings = get_settings()
    filler = FillerAudioController(settings.voiceiq_filler_audio_dir, enabled=False)
    
    print("[TOOLS] Using Sales Mock tools.")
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
            
        tts = await stack.enter_async_context(KyutaiTtsProvider(settings))
        stt = await stack.enter_async_context(KyutaiSttProvider(settings))

        await speak_and_play(await agent.start(), tts)

        empty_turns = 0
        while True:
            try:
                user_text = await next_customer_turn(text_queue, stt)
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
            print()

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
