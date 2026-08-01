from __future__ import annotations

import argparse
import asyncio
import io
import sys

import sounddevice as sd
import soundfile as sf

from voiceiq.config import get_settings
from voiceiq.filler import FillerAudioController
from voiceiq.models import CallState, Customer
from voiceiq.orchestrator import SupportCallOrchestrator
from voiceiq.tool_clients import MockJiraTools, MockNothingTools, ToolBroker
from voiceiq.voice_providers import SarvamSaarasStt, SmallestAiTts


def record_microphone(duration_seconds: float = 6.0, sample_rate: int = 16000) -> bytes:
    print(f"\n[MIC] Recording from microphone for {duration_seconds} seconds... Speak now!")
    recording = sd.rec(
        int(duration_seconds * sample_rate),
        samplerate=sample_rate,
        channels=1,
        dtype="int16",
    )
    sd.wait()
    print("[MIC] Recording stopped. Processing audio...")

    buf = io.BytesIO()
    sf.write(buf, recording, sample_rate, format="WAV")
    return buf.getvalue()


def play_audio(audio_bytes: bytes) -> None:
    print("[TTS] Playing back agent response audio...")
    data, samplerate = sf.read(io.BytesIO(audio_bytes))
    sd.play(data, samplerate)
    sd.wait()
    print("[TTS] Playback completed.")


async def run_end_to_end_test(
    use_mic: bool = True,
    duration: float = 6.0,
    input_file: str | None = None,
    text_override: str | None = None,
) -> None:
    settings = get_settings()

    print("=" * 60)
    print("VOICEIQ END-TO-END VOICE AGENT TEST")
    print("=" * 60)

    # STEP 1: Get user input (Microphone -> STT, Audio File -> STT, or Text override)
    transcript = ""
    if text_override:
        print(f"[INPUT] Using text override: {text_override!r}")
        transcript = text_override
    else:
        stt = SarvamSaarasStt(settings)
        if input_file:
            print(f"[INPUT] Reading audio from file: {input_file}")
            with open(input_file, "rb") as f:
                audio_bytes = f.read()
        else:
            audio_bytes = record_microphone(duration_seconds=duration)

        print("[STT] Calling Sarvam Saaras STT...")
        try:
            transcript = await stt.transcribe_file(audio_bytes)
            print(f"[STT] Transcribed Text: {transcript!r}")
        except Exception as e:
            print(f"[STT WARNING] Transcription error ({e}). Falling back to sample complaint text.")
            transcript = "My phone battery is draining very quickly and device gets hot."

    # STEP 2: Agent Orchestration & Jira Ticket Creation
    print("\n[AGENT] Running Agent & Jira Ticket Workflow...")
    filler = FillerAudioController(settings.voiceiq_filler_audio_dir)
    tools = ToolBroker(
        nothing=MockNothingTools(),
        jira=MockJiraTools(),
        filler=filler,
    )
    agent = SupportCallOrchestrator(tools)

    # Pre-seed verified customer state so the spoken turn directly logs a new ticket
    agent.context.customer = Customer(
        customer_id="CUST-1001",
        name="Aarav Sharma",
        product_info={"product_name": "Phone 2a", "imei": "356789000000001"},
        jira_account_id="mock-account-1001",
    )
    agent.context.state = CallState.NEW_TICKET

    response_text = await agent.handle_user_turn(transcript)
    print(f"\n[AGENT] Agent Response:\n   {response_text}")

    if agent.context.created_ticket:
        t = agent.context.created_ticket
        print(f"\n[JIRA] Jira Ticket Generated:")
        print(f"   * Issue Key : {t.issue_key}")
        print(f"   * Summary   : {t.summary}")
        print(f"   * Priority  : {t.priority}")
        print(f"   * Status    : {t.status}")

    # STEP 3: TTS Synthesis & Playback
    print("\n[TTS] Synthesizing response with Smallest.ai TTS...")
    tts = SmallestAiTts(settings)
    try:
        audio_out = await tts.synthesize(response_text)
        play_audio(audio_out)
    except Exception as e:
        import traceback
        print(f"[TTS WARNING] TTS synthesis or playback failed ({type(e).__name__}: {e})")
        traceback.print_exc()
        print("[TTS INFO] Ensure SMALLEST_API_KEY is configured in .env.")

    print("\nEnd-to-End Test Complete!")
    print("=" * 60)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    parser = argparse.ArgumentParser(description="VoiceIQ End-To-End Voice & Jira Ticket Test")
    parser.add_argument(
        "--duration",
        type=float,
        default=6.0,
        help="Microphone recording duration in seconds (default: 6.0)",
    )
    parser.add_argument("--file", type=str, help="Path to input WAV file instead of microphone")
    parser.add_argument("--text", type=str, help="Direct text input instead of STT")
    args = parser.parse_args()

    asyncio.run(
        run_end_to_end_test(
            use_mic=(not args.file and not args.text),
            duration=args.duration,
            input_file=args.file,
            text_override=args.text,
        )
    )


if __name__ == "__main__":
    main()
