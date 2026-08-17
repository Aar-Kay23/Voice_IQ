import asyncio
from voiceiq.config import get_settings
from voiceiq.voice_providers import KyutaiSttProvider, KyutaiTtsProvider
import sounddevice as sd
import soundfile as sf
import io

async def run_demo():
    print("=" * 40)
    print("Local Kyutai Pipeline Demo")
    print("=" * 40)

    settings = get_settings()

    print("[1] Loading Pocket TTS...")
    tts = KyutaiTtsProvider(settings)
    print("[1] Pocket TTS loaded successfully.")

    print("\n[2] Synthesizing audio...")
    text = "Hello, this is a test of the Kyutai Pocket TTS running locally on your machine."
    audio_bytes = await tts.synthesize(text)
    print("[2] Synthesis complete. Playing audio...")
    data, samplerate = sf.read(io.BytesIO(audio_bytes))
    sd.play(data, samplerate)
    sd.wait()

    print("\n[3] Loading Kyutai STT-1B Provider...")
    async with KyutaiSttProvider(settings) as stt:
        print("[4] Generating test dummy audio for STT...")
        # Just reusing the generated audio to test STT inference script
        print("[5] Running Kyutai STT-1B inference on the synthesized audio (this will download model weights on first run)...")
        transcript = await stt.transcribe_audio_chunk(audio_bytes)
        
        print("\n" + "=" * 40)
    print("DEMO RESULTS:")
    print("Original Text: ", text)
    print("STT Transcript:", transcript)
    print("=" * 40)

if __name__ == "__main__":
    asyncio.run(run_demo())
