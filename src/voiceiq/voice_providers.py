from __future__ import annotations
import asyncio
from dataclasses import dataclass, field
from typing import Any

import httpx
from openai import AsyncOpenAI

from voiceiq.config import Settings


@dataclass
class SarvamSaarasStt:
    settings: Settings
    _client: httpx.AsyncClient | None = field(default=None, init=False, repr=False)

    async def __aenter__(self) -> SarvamSaarasStt:
        await self.connect()
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()

    async def connect(self) -> None:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=20.0)

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
        self._client = None

    async def transcribe_file_ws(self, audio_bytes: bytes) -> str:
        # Sarvam saaras:v3 streaming over WS currently does not return text messages until close/REST fallback.
        # Using persistent HTTP/2 REST connection (`transcribe_file`) returns cleanly in ~400ms without timeout.
        return await self.transcribe_file(audio_bytes)

    async def transcribe_file(self, audio_bytes: bytes, mime_type: str = "audio/wav") -> str:
        if not self.settings.sarvam_api_key:
            raise RuntimeError("SARVAM_API_KEY is not configured")
        await self.connect()
        if self._client is None:
            raise RuntimeError("Sarvam client is not connected")
        stt_model = self.settings.sarvam_stt_model
        if stt_model in ("saaras:v1", "saaras:v2"):
            stt_model = "saaras:v3"
        response = await self._client.post(
            "https://api.sarvam.ai/speech-to-text",
            headers={"api-subscription-key": self.settings.sarvam_api_key},
            files={"file": ("audio.wav", audio_bytes, mime_type)},
            data={"model": stt_model},
        )
        if response.is_error:
            raise RuntimeError(f"Sarvam STT error ({response.status_code}): {response.text}")
        payload = response.json()
        return str(payload.get("transcript") or payload.get("text") or "")


@dataclass
class OpenAiTurnLlm:
    settings: Settings
    _client: AsyncOpenAI | None = field(default=None, init=False, repr=False)
    _model: str = field(default="", init=False, repr=False)

    def __post_init__(self) -> None:
        # Groq is prioritized: ~2× faster TTFT for short conversational turns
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

    from typing import AsyncGenerator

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
class SmallestAiTts:
    settings: Settings
    _client: httpx.AsyncClient | None = field(default=None, init=False, repr=False)
    _cache: dict[str, bytes] = field(default_factory=dict, init=False, repr=False)
    _sem: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(5), init=False, repr=False)

    async def __aenter__(self) -> SmallestAiTts:
        await self.connect()
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()

    async def connect(self) -> None:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(25.0, connect=5.0),
                limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
            )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
        self._client = None

    async def synthesize(self, text: str) -> bytes:
        if not self.settings.smallest_api_key:
            raise RuntimeError("SMALLEST_API_KEY is not configured")
        if text in self._cache:
            return self._cache[text]

        voice_id = (self.settings.smallest_tts_voice or "kaustubh").lower().strip()
        if voice_id in ("thunder", "aravind"):
            voice_id = "kaustubh"
        tts_model = getattr(self.settings, "smallest_tts_model", "lightning-v3.1") or "lightning-v3.1"
        url_model = tts_model.replace("_", "-")
        json_model = tts_model.replace("-", "_")

        async with self._sem:
            last_err: Exception | None = None
            for attempt in range(3):
                try:
                    await self.connect()
                    if self._client is None:
                        raise RuntimeError("Smallest AI client is not connected")
                    response = await self._client.post(
                        f"https://api.smallest.ai/waves/v1/{url_model}/get_speech",
                        headers={"Authorization": f"Bearer {self.settings.smallest_api_key}"},
                        json={
                            "text": text,
                            "voice_id": voice_id,
                            "model": json_model,
                            "output_format": "wav",
                            "speed": 1.0,
                            "sample_rate": 24000,
                        },
                    )
                    if response.is_error:
                        raise RuntimeError(f"Smallest AI error ({response.status_code}): {response.text}")
                    audio = response.content
                    if len(text) <= 180:
                        self._cache[text] = audio
                    return audio
                except (httpx.ReadError, httpx.RemoteProtocolError, httpx.ConnectError, httpx.PoolTimeout, RuntimeError) as exc:
                    last_err = exc
                    await self.close()
                    if attempt < 2:
                        await asyncio.sleep(0.15 * (2 ** attempt))
            raise last_err or RuntimeError("Failed to synthesize audio from Smallest AI")


@dataclass
class SmallestAiStreamingTts:
    """WebSocket-based streaming TTS for sub-100ms TTFA.
    
    Uses wss://api.smallest.ai/waves/v1/tts/live to stream raw PCM
    audio chunks in real-time as they are generated.
    """
    settings: Settings
    _ws: Any = field(default=None, init=False, repr=False)
    _voice_id: str = field(default="kaustubh", init=False, repr=False)

    async def connect(self, voice_id: str | None = None) -> None:
        """Open a new WS connection. Smallest AI Waves WS expects 1 synthesis per connection."""
        self._voice_id = (voice_id or self.settings.smallest_tts_voice or "kaustubh").lower().strip()
        if self._voice_id in ("thunder", "aravind"):
            self._voice_id = "kaustubh"
        
        await self.close()
        
        import websockets
        url = "wss://api.smallest.ai/waves/v1/tts/live?timeout=120"
        headers = {"Authorization": f"Bearer {self.settings.smallest_api_key}"}
        self._ws = await websockets.connect(url, additional_headers=headers)

    async def close(self) -> None:
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

    async def __aenter__(self) -> SmallestAiStreamingTts:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()

    from typing import AsyncGenerator

    async def stream_speech(self, text: str) -> AsyncGenerator[bytes, None]:
        """Send text to Smallest AI WS and yield raw PCM audio chunks."""
        import json as _json
        await self.connect()
        
        tts_model = getattr(self.settings, "smallest_tts_model", "lightning-v3.1") or "lightning-v3.1"
        
        payload = {
            "text": text,
            "voice_id": self._voice_id,
            "model": tts_model.replace("-", "_"),
            "sample_rate": 24000,
            "speed": 1.0,
        }
        try:
            await self._ws.send(_json.dumps(payload))
            
            # Receive audio chunks until we get a text control message
            # indicating the synthesis is complete
            async for message in self._ws:
                if isinstance(message, bytes):
                    yield message
                else:
                    # Control/status message (JSON) — synthesis done for this text
                    break
        except Exception as e:
            raise RuntimeError(f"Smallest AI streaming TTS error: {e}")
        finally:
            await self.close()


