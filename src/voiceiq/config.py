from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    openai_api_key: str | None = None
    openai_model: str = "gpt-4.1-mini"

    sarvam_api_key: str | None = None
    sarvam_stt_model: str = "saaras:v2"

    smallest_api_key: str | None = None
    smallest_tts_voice: str | None = None
    smallest_tts_model: str = "lightning-v3.1"

    nothing_db_host: str = "127.0.0.1"
    nothing_db_port: int = 3306
    nothing_db_name: str = "nothing"
    nothing_db_user: str = "voiceiq_readonly"
    nothing_db_password: str = ""

    nothing_customer_table: str = "customer_master"
    nothing_customer_id_column: str = "customer_id"
    nothing_customer_name_column: str = "name"
    nothing_customer_phone_columns: str = "phone_number,mobile,alternate_mobile"
    nothing_product_columns: str = "product_name,model,serial_number,imei"

    nothing_jobsheet_table: str = "jobsheet_data"
    nothing_jobsheet_customer_id_column: str = "customer_id"
    nothing_jobsheet_date_column: str = "created_at"
    nothing_jobsheet_columns: str = (
        "jobsheet_id,created_at,product_name,model,complaint,remarks,status"
    )
    nothing_history_limit: int = 10

    jira_project_key: str | None = None
    voiceiq_use_mock_tools: bool = True
    voiceiq_filler_audio_dir: Path = Field(default=Path("assets/filler"))
    pluggy_nothing_mcp_url: str = (
        "https://pluggy-app.prismberry.com/api/v1/pluggy/mcp/NOTHING"
        "?tenant=fcc4f32e-5420-4058-9113-9c98268778a2"
    )
    pluggy_jira_mcp_url: str = (
        "https://pluggy-app.prismberry.com/api/v1/pluggy/mcp/JIRA_TEST"
        "?tenant=f4cfc6b3-7018-443a-9a05-e1f4e0120497"
    )

    @property
    def phone_columns(self) -> list[str]:
        return split_csv(self.nothing_customer_phone_columns)

    @property
    def product_columns(self) -> list[str]:
        return split_csv(self.nothing_product_columns)

    @property
    def jobsheet_columns(self) -> list[str]:
        return split_csv(self.nothing_jobsheet_columns)


def split_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


