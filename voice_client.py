import asyncio
import io
import json
import websockets
import sounddevice as sd
import numpy as np
import scipy.io.wavfile as wavfile
import torch

# Load VAD Model Locally
print("[CLIENT] Loading Silero VAD locally...")
try:
    vad_model, utils = torch.hub.load(repo_or_dir='snakers4/silero-vad', model='silero_vad', force_reload=False)
except Exception as e:
    print(f"Warning: silero-vad could not be loaded: {e}")
    print("Cannot run client without VAD.")
    exit(1)


class VoiceClient:
    def __init__(self, server_url="ws://127.0.0.1:8081/ws/chat?mode=outbound"):
        self.server_url = server_url
        self.ws = None
        
        # Audio playback state
        self.playback_queue = asyncio.Queue()
        self.is_agent_speaking = False
        
        # We need a long-running output stream to play incoming audio chunks seamlessly
        self.output_stream = sd.OutputStream(samplerate=24000, channels=1, dtype='float32')
        
    async def play_audio_worker(self):
        self.output_stream.start()
        try:
            while True:
                audio_bytes = await self.playback_queue.get()
                if audio_bytes is None:
                    break
                
                # If we were interrupted, discard incoming bytes
                if not self.is_agent_speaking:
                    self.playback_queue.task_done()
                    continue
                
                try:
                    # Parse WAV bytes
                    sr, audio_data = wavfile.read(io.BytesIO(audio_bytes))
                    # Wait for thread to write to output stream
                    await asyncio.to_thread(self.output_stream.write, audio_data)
                except Exception as e:
                    print(f"\n[CLIENT ERROR] Failed to play chunk: {e}")
                finally:
                    self.playback_queue.task_done()
        finally:
            self.output_stream.stop()
            self.output_stream.close()

    async def mic_worker(self):
        sample_rate = 16000
        chunk_size = 512
        stream = sd.InputStream(samplerate=sample_rate, channels=1, dtype="float32", blocksize=chunk_size)
        stream.start()
        
        try:
            while True:
                audio_buffer = []
                has_spoken = False
                silence_frames = 0
                max_silence_frames = int((sample_rate / chunk_size) * 1.5) # 1.5 seconds silence
                
                if not self.is_agent_speaking:
                    print(f"\r\033[K[MIC] Listening...", end="", flush=True)
                
                while True:
                    chunk, _ = await asyncio.to_thread(stream.read, chunk_size)
                    audio_buffer.append(chunk)
                    
                    tensor_chunk = torch.from_numpy(chunk.flatten())
                    speech_prob = vad_model(tensor_chunk, sample_rate).item()
                    
                    if speech_prob > 0.5:
                        if not has_spoken:
                            print("\r\033[K[VAD] Speech detected! (Barge-in)", flush=True)
                            self.is_agent_speaking = False
                            
                            # Abort playback
                            self.output_stream.abort()
                            self.output_stream.start()
                            
                            # Drain playback queue
                            while not self.playback_queue.empty():
                                self.playback_queue.get_nowait()
                                self.playback_queue.task_done()
                                
                            # Tell server to shut up
                            if self.ws:
                                await self.ws.send(json.dumps({"action": "barge_in"}))
                        
                        has_spoken = True
                        silence_frames = 0
                    else:
                        if has_spoken:
                            silence_frames += 1
                            
                    if has_spoken and silence_frames > max_silence_frames:
                        print("\n[VAD] Silence detected — sending audio to server...", flush=True)
                        break
                
                # We have a full speech segment
                audio_np = np.concatenate(audio_buffer, axis=0)
                audio_np = (audio_np * 32767).astype(np.int16)
                
                byte_io = io.BytesIO()
                wavfile.write(byte_io, sample_rate, audio_np)
                wav_bytes = byte_io.getvalue()
                
                if self.ws:
                    await self.ws.send(wav_bytes)
                    self.is_agent_speaking = True # Expect agent to speak soon
                
        finally:
            stream.stop()
            stream.close()


    async def start(self):
        print(f"[CLIENT] Connecting to {self.server_url} ...")
        async with websockets.connect(self.server_url) as ws:
            self.ws = ws
            print("[CLIENT] Connected!")
            self.is_agent_speaking = True # Outbound mode starts with agent speaking
            
            # Start workers
            play_task = asyncio.create_task(self.play_audio_worker())
            mic_task = asyncio.create_task(self.mic_worker())
            
            try:
                while True:
                    message = await ws.recv()
                    if isinstance(message, bytes):
                        # Audio chunk from agent
                        self.is_agent_speaking = True
                        await self.playback_queue.put(message)
                    else:
                        data = json.loads(message)
                        if data.get("action") == "agent_finished_speaking":
                            self.is_agent_speaking = False
                            print("\r\033[K[AGENT] Done speaking.", flush=True)
            except websockets.exceptions.ConnectionClosed:
                print("\n[CLIENT] Server disconnected.")
            finally:
                mic_task.cancel()
                await self.playback_queue.put(None)
                await play_task


if __name__ == "__main__":
    client = VoiceClient()
    try:
        asyncio.run(client.start())
    except KeyboardInterrupt:
        print("\nExiting...")
