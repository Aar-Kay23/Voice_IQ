from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    openai_api_key: str | None = None
    openai_model: str = "gpt-4o"

    groq_api_key: str | None = None
    groq_model: str = "llama-3.1-8b-instant"

    sarvam_api_key: str | None = None
    sarvam_stt_model: str = "saaras:v3"

    smallest_api_key: str | None = None
    smallest_tts_voice: str | None = None
    smallest_tts_model: str = "lightning-v3.1"

    deepgram_api_key: str | None = None

    huggingface_api_key: str | None = None

    voiceiq_filler_audio_dir: Path = Field(default=Path("assets/filler"))


@lru_cache
def get_settings() -> Settings:
    return Settings()
