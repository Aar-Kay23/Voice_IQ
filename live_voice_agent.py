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

from voiceiq.config import get_settings
from voiceiq.filler import FillerAudioController
from voiceiq.orchestrator import SupportCallOrchestrator
from voiceiq.pluggy_mcp_client import PluggyMcpInvoker
from voiceiq.pluggy_tools import JiraPluggyTools, PluggyNothingTools
from voiceiq.tool_clients import MockJiraTools, MockNothingTools, ToolBroker
from voiceiq.voice_providers import SarvamSaarasStt, SmallestAiTts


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


def split_tts_chunks(text: str, max_chars: int = 65) -> list[str]:
    cleaned = " ".join(text.split())
    if not cleaned:
        return []
    chunks: list[str] = []
    # Split on punctuation boundaries (sentence endings and major clause breaks)
    parts = re.split(r"(?<=[.!?,;:\-])\s+", cleaned)
    current = ""
    for i, part in enumerate(parts):
        if not part:
            continue
        # For the very first chunk, flush immediately if it ends in punctuation/comma and is under 40 chars
        # so audio begins playing out of the speakers within ~300ms
        if len(chunks) == 0 and not current and len(part) <= 40 and any(part.endswith(p) for p in (".", ",", "!", "?")):
            chunks.append(part)
            continue

        candidate = part if not current else f"{current} {part}"
        if len(candidate) <= max_chars:
            current = candidate
            continue
        if current:
            chunks.append(current)
        while len(part) > max_chars:
            split_at = part.rfind(" ", 0, max_chars)
            if split_at < 15:
                split_at = max_chars
            chunks.append(part[:split_at].strip())
            part = part[split_at:].strip()
        current = part
    if current:
        chunks.append(current)
    return chunks


async def speak_and_play(text: str, tts: SmallestAiTts) -> None:
    print(f"\n[AGENT] {text}")
    chunks = split_tts_chunks(text)
    if not chunks:
        return
    tasks: list[asyncio.Task[bytes]] = [asyncio.create_task(tts.synthesize(c)) for c in chunks]

    for i, task in enumerate(tasks):
        try:
            audio_bytes = await asyncio.wait_for(task, timeout=12.0)
            await asyncio.to_thread(play_audio, audio_bytes)
        except Exception as exc:
            print(f"[TTS FALLBACK] {type(exc).__name__}: {exc}. Using local Windows voice...")
            await asyncio.to_thread(speak_windows_local, chunks[i])



def record_speech_vad(
    sample_rate: int = 16000,
    energy_threshold: float = 40.0,
    silence_duration: float = 0.38,
    max_duration: float = 9.0,
) -> bytes:
    print("\n[MIC] Listening... Speak now (auto-stops when you finish speaking)")
    chunk_duration = 0.1
    chunk_samples = int(sample_rate * chunk_duration)

    recorded_chunks: list[np.ndarray] = []
    pre_buffer: list[np.ndarray] = []
    speaking = False
    silence_timer = 0.0
    total_timer = 0.0

    stream = sd.InputStream(samplerate=sample_rate, channels=1, dtype="int16")
    stream.start()
    try:
        while total_timer < max_duration:
            chunk, _ = stream.read(chunk_samples)
            chunk_flat = chunk.flatten()
            rms = float(np.sqrt(np.mean(chunk_flat.astype(np.float32) ** 2)))

            if not speaking:
                pre_buffer.append(chunk_flat)
                if len(pre_buffer) > 3:
                    pre_buffer.pop(0)

            if rms > energy_threshold:
                if not speaking:
                    print(f"   >> Voice detected (Level: {int(rms)})! Capturing speech...")
                    speaking = True
                    recorded_chunks.extend(pre_buffer)
                silence_timer = 0.0
                recorded_chunks.append(chunk_flat)
            elif speaking:
                recorded_chunks.append(chunk_flat)
                silence_timer += chunk_duration
                if silence_timer >= silence_duration:
                    print("   >> Silence detected. Processing speech...")
                    break
            total_timer += chunk_duration
    finally:
        stream.stop()
        stream.close()

    if not recorded_chunks:
        return b""

    # Strip trailing silence frames so Sarvam transcribes faster and does not bill dead air
    silence_chunks_count = int(silence_duration / chunk_duration)
    if len(recorded_chunks) > silence_chunks_count:
        recorded_chunks = recorded_chunks[:-silence_chunks_count]

    full_audio = np.concatenate(recorded_chunks, axis=0)
    buf = io.BytesIO()
    sf.write(buf, full_audio, sample_rate, format="WAV")
    return buf.getvalue()


async def build_tool_broker(use_mock: bool, stack: AsyncExitStack) -> ToolBroker:
    settings = get_settings()
    filler = FillerAudioController(settings.voiceiq_filler_audio_dir, enabled=True)
    if use_mock:
        print("[TOOLS] Using local mock tools. No real MCP/Jira ticket will be created.")
        return ToolBroker(MockNothingTools(), MockJiraTools(), filler)

    print("[TOOLS] Using Pluggy MCP servers:")
    print(f"        NOTHING   {settings.pluggy_nothing_mcp_url}")
    print(f"        JIRA_TEST {settings.pluggy_jira_mcp_url}")
    nothing_invoker = PluggyMcpInvoker(settings.pluggy_nothing_mcp_url)
    jira_invoker = PluggyMcpInvoker(settings.pluggy_jira_mcp_url)
    await stack.enter_async_context(nothing_invoker)
    await stack.enter_async_context(jira_invoker)
    return ToolBroker(
        PluggyNothingTools(nothing_invoker, settings),
        JiraPluggyTools(jira_invoker, settings),
        filler,
    )


async def next_customer_turn(stt: SarvamSaarasStt, text_queue: list[str]) -> str:
    if text_queue:
        user_text = text_queue.pop(0)
        print(f"\n[CUSTOMER TEXT] {user_text}")
        return user_text

    audio_bytes = await asyncio.to_thread(record_speech_vad)
    if not audio_bytes:
        return ""

    print("[STT] Sending audio to Sarvam Saaras...")
    return (await stt.transcribe_file_ws(audio_bytes)).strip()


async def run_live_call(use_mock: bool = False, direct_mode: bool = False, text_turns: list[str] | None = None) -> None:
    configure_stdout()
    settings = get_settings()
    text_queue = text_turns or []

    print("=" * 68)
    print("VOICEIQ LIVE AFTER-SALES COMPLAINT AGENT")
    print("=" * 68)

    async with AsyncExitStack() as stack:
        tools = await build_tool_broker(use_mock=use_mock, stack=stack)
        agent = SupportCallOrchestrator(tools)
        stt = await stack.enter_async_context(SarvamSaarasStt(settings))
        tts = await stack.enter_async_context(SmallestAiTts(settings))

        if direct_mode:
            from voiceiq.models import Customer
            from voiceiq.orchestrator import CallState
            cust = Customer(
                customer_id="CUST-1001",
                name="SAKSHI GOUD",
                product_info={"product_name": "Nothing Phone 2", "imei": "356789000000001"},
                jira_account_id="712020:fac3be21-6120-44ff-a6fe-d219a6d3667f",
            )
            agent.context.customer = cust
            agent.context.state = CallState.NEW_TICKET
            welcome_msg = (
                f"Hello {cust.name}, I can see your {cust.product_info.get('product_name')} on record. "
                "Please tell me what issue you are facing today."
            )
            await speak_and_play(welcome_msg, tts)
        else:
            await speak_and_play(await agent.start(), tts)

        empty_turns = 0
        while True:
            try:
                user_text = await next_customer_turn(stt, text_queue)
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
            response = await agent.handle_user_turn(user_text)
            await speak_and_play(response, tts)

            if response == "Thank you for calling, have a good day.":
                break

    print("\n[CALL ENDED]")
    print("=" * 68)


def main() -> None:
    parser = argparse.ArgumentParser(description="VoiceIQ Live After-Sales Voice Agent")
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Use local mock tools instead of the Pluggy MCP servers",
    )
    parser.add_argument(
        "--direct",
        action="store_true",
        help="Jump directly to complaint intake mode with verified customer profile",
    )
    parser.add_argument(
        "--text",
        action="append",
        default=None,
        help="Simulate one customer turn. Pass multiple --text values for a full test call.",
    )
    args = parser.parse_args()
    asyncio.run(run_live_call(use_mock=args.mock, direct_mode=args.direct, text_turns=args.text))


if __name__ == "__main__":
    main()

