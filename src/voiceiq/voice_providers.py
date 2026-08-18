from __future__ import annotations
import asyncio
from dataclasses import dataclass, field
from typing import Any, AsyncGenerator

from openai import AsyncOpenAI
from voiceiq.config import Settings
import torch

try:
    from pocket_tts import TTSModel
except ImportError:
    TTSModel = None

@dataclass
class OpenAiTurnLlm:
    settings: Settings
    _client: AsyncOpenAI | None = field(default=None, init=False, repr=False)
    _model: str = field(default="", init=False, repr=False)

    def __post_init__(self) -> None:
        if self.settings.groq_api_key:
            self._client = AsyncOpenAI(
                api_key=self.settings.groq_api_key,
                base_url="https://api.groq.com/openai/v1",
                timeout=12.0
            )
            self._model = self.settings.groq_model
        elif self.settings.openai_api_key:
            self._client = AsyncOpenAI(api_key=self.settings.openai_api_key, timeout=12.0)
            self._model = self.settings.openai_model

    async def complete(self, system_prompt: str, messages: list[dict[str, str]]) -> str:
        if self._client is None:
            raise RuntimeError("Neither GROQ_API_KEY nor OPENAI_API_KEY is configured")
        full_messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        full_messages.extend(messages)
        response = await asyncio.wait_for(
            self._client.chat.completions.create(
                model=self._model,
                messages=full_messages,
                temperature=0.3,
            ),
            timeout=12.0,
        )
        return response.choices[0].message.content or ""

    async def chat_with_tools(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> Any:
        if self._client is None:
            raise RuntimeError("Neither GROQ_API_KEY nor OPENAI_API_KEY is configured")
        kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "temperature": 0.3,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        response = await asyncio.wait_for(
            self._client.chat.completions.create(**kwargs),
            timeout=12.0,
        )
        return response.choices[0].message

    async def chat_stream_with_tools(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> AsyncGenerator[str | dict[str, Any], None]:
        if self._client is None:
            raise RuntimeError("Neither GROQ_API_KEY nor OPENAI_API_KEY is configured")
        kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "temperature": 0.55,
            "stream": True,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        
        try:
            response = await self._client.chat.completions.create(**kwargs)
            tool_call_buffer: dict[str, Any] | None = None

            async for chunk in response:
                delta = chunk.choices[0].delta if chunk.choices else None
                if not delta:
                    continue

                if delta.tool_calls:
                    tc = delta.tool_calls[0]
                    if tc.id:
                        if tool_call_buffer:
                            yield tool_call_buffer
                        tool_call_buffer = {
                            "id": tc.id,
                            "type": "function",
                            "function": {"name": tc.function.name, "arguments": tc.function.arguments or ""}
                        }
                    elif tool_call_buffer:
                        tool_call_buffer["function"]["arguments"] += tc.function.arguments or ""
                elif delta.content:
                    yield delta.content
                    
            if tool_call_buffer:
                yield tool_call_buffer
        except Exception as e:
            print(f"\n[LLM API ERROR] Stream interrupted: {e}")


@dataclass
class KyutaiTtsProvider:
    settings: Settings
    _tts: Any = field(default=None, init=False, repr=False)

    def __post_init__(self):
        if TTSModel is None:
            raise RuntimeError("pocket_tts is not installed.")
        # Load pocket TTS (it downloads weights if necessary)
        self._tts = TTSModel.load_model()
    
    async def __aenter__(self) -> KyutaiTtsProvider:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        pass

    async def synthesize(self, text: str) -> bytes:
        """Synchronously generates audio via to_thread"""
        def _generate():
            model_state = self._tts.get_state_for_audio_prompt("alba")
            audio_tensor = self._tts.generate_audio(model_state, text)
            import io
            import scipy.io.wavfile as wavfile
            import numpy as np
            audio_np = audio_tensor.cpu().numpy()
            if audio_np.ndim > 1:
                audio_np = audio_np.squeeze()
            # Convert to Int16 PCM
            audio_np = (audio_np * 32767).astype(np.int16)
            
            byte_io = io.BytesIO()
            wavfile.write(byte_io, getattr(self._tts, 'sample_rate', 24000), audio_np)
            return byte_io.getvalue()
            
        return await asyncio.to_thread(_generate)



@dataclass
class KyutaiSttProvider:
    settings: Settings
    _mimi: Any = field(default=None, init=False, repr=False)
    _lm: Any = field(default=None, init=False, repr=False)
    _checkpoint_info: Any = field(default=None, init=False, repr=False)
    _text_tokenizer: Any = field(default=None, init=False, repr=False)
    _device: str = field(default="cpu", init=False, repr=False)

    async def __aenter__(self) -> KyutaiSttProvider:
        print("\n[STT] Loading Kyutai STT-1B model into memory (this takes ~15 seconds on boot)...", flush=True)
        def _load():
            from moshi.models import loaders
            import torch
            import os
            # Disable inductor to prevent cl.exe missing error on Windows
            os.environ["TORCHDYNAMO_DISABLE"] = "1"
            
            device = "cuda" if torch.cuda.is_available() else "cpu"
            checkpoint_info = loaders.CheckpointInfo.from_hf_repo(
                "kyutai/stt-1b-en_fr", None, None, None, None
            )
            mimi = checkpoint_info.get_mimi(device=device)
            text_tokenizer = checkpoint_info.get_text_tokenizer()
            lm = checkpoint_info.get_moshi(device=device, dtype=torch.float32 if device=="cpu" else torch.bfloat16)
            
            return mimi, lm, checkpoint_info, text_tokenizer, device

        self._mimi, self._lm, self._checkpoint_info, self._text_tokenizer, self._device = await asyncio.to_thread(_load)
        print("[STT] Kyutai STT-1B model loaded successfully!", flush=True)
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        pass

    async def transcribe_audio_chunk(self, audio_data: bytes) -> str:
        def _transcribe():
            import torch
            import tempfile
            import os
            import sphn
            from moshi.run_inference import InferenceState
            
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
                f.write(audio_data)
                fname = f.name
            
            try:
                # Read and automatically resample to 24000
                in_pcms, _ = sphn.read(fname, sample_rate=self._mimi.sample_rate)
                in_pcms = torch.from_numpy(in_pcms).to(device=self._device)
                in_pcms = in_pcms[None, 0:1].expand(1, -1, -1)
                
                # Clear previous streaming state before creating InferenceState
                if hasattr(self._mimi, '_stop_streaming'):
                    self._mimi._stop_streaming()
                if hasattr(self._lm, '_stop_streaming'):
                    self._lm._stop_streaming()
                
                # Instantiate a fresh InferenceState to clear previous conversational context
                state = InferenceState(
                    self._checkpoint_info,
                    self._mimi,
                    self._text_tokenizer,
                    self._lm,
                    1, # batch size
                    1.0, # cfg_coef
                    self._device,
                    **self._checkpoint_info.lm_gen_config,
                )
                
                class CapturePrinter:
                    def __init__(self):
                        self.text = ""
                    def print_token(self, token_text):
                        self.text += token_text
                    def print_header(self, *args, **kwargs):
                        pass
                    def log(self, *args, **kwargs):
                        pass
                        
                capture_printer = CapturePrinter()
                state.printer = capture_printer
                
                _ = state.run(in_pcms)
                return capture_printer.text.strip()
            finally:
                os.remove(fname)
                
        try:
            return await asyncio.to_thread(_transcribe)
        except Exception as e:
            print(f"[STT Error] {e}")
            return ""
class MoshiStream:
    def __init__(self, provider: 'KyutaiSttProvider'):
        self.provider = provider
        import torch
        import torchaudio
        from moshi.run_inference import InferenceState
        
        self.device = provider._device
        self.resampler = torchaudio.transforms.Resample(16000, 24000).to(self.device)
        self.audio_buffer = torch.empty((1, 1, 0), device=self.device)
        
        # Clear previous state
        if hasattr(provider._mimi, '_stop_streaming'):
            provider._mimi._stop_streaming()
        if hasattr(provider._lm, '_stop_streaming'):
            provider._lm._stop_streaming()
            
        self.state = InferenceState(
            provider._checkpoint_info,
            provider._mimi,
            provider._text_tokenizer,
            provider._lm,
            1, 1.0, self.device,
            **provider._checkpoint_info.lm_gen_config
        )
        self.frame_size = int(provider._mimi.sample_rate / provider._mimi.frame_rate)
        self.transcript = ""
        
        class CapturePrinter:
            def __init__(self, parent):
                self.parent = parent
            def print_token(self, token_text):
                self.parent.transcript += token_text
            def print_header(self, *args, **kwargs): pass
            def log(self, *args, **kwargs): pass
            
        self.printer = CapturePrinter(self)
        self.state.printer = self.printer

    def push_audio(self, pcm_16k_np) -> str:
        """Push a numpy array of 16kHz float32 audio. Returns the current transcript."""
        import torch
        chunk_16k = torch.from_numpy(pcm_16k_np).to(self.device, dtype=torch.float32).unsqueeze(0).unsqueeze(0)
        chunk_24k = self.resampler(chunk_16k)
        self.audio_buffer = torch.cat([self.audio_buffer, chunk_24k], dim=-1)
        
        while self.audio_buffer.shape[-1] >= self.frame_size:
            frame = self.audio_buffer[:, :, :self.frame_size]
            self.audio_buffer = self.audio_buffer[:, :, self.frame_size:]
            self.state.run(frame)
            
        return self.transcript.strip()

    def end_stream(self) -> str:
        # Flush remaining buffer with padding
        import torch
        if self.audio_buffer.shape[-1] > 0:
            pad_size = self.frame_size - self.audio_buffer.shape[-1]
            pad = torch.zeros((1, 1, pad_size), device=self.device)
            frame = torch.cat([self.audio_buffer, pad], dim=-1)
            self.state.run(frame)
            self.audio_buffer = torch.empty((1, 1, 0), device=self.device)
        return self.transcript.strip()

    async def start_stream(self) -> 'MoshiStream':
        def _create():
            return MoshiStream(self)
        import asyncio
        return await asyncio.to_thread(_create)
