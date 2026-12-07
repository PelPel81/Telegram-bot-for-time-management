"""Application configuration loaded strictly from environment variables / .env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Telegram Bot (aiogram)
    bot_token: SecretStr
    allowed_user_id: int

    # Telethon Userbot (optional to allow running without TG userbot if unset)
    tg_api_id: int | None = None
    tg_api_hash: SecretStr | None = None
    tg_session_name: str = "urfu_userbot"
    tg_target_chats: Annotated[list[int | str], NoDecode] = Field(default_factory=list)
    tg_backfill_limit: int = Field(default=45, ge=1, le=100)

    # UrFU SSO
    urfu_login: str = ""
    urfu_password: SecretStr = SecretStr("")
    urfu_auth_state_path: Path = Path("urfu_auth.json")
    elearn_course_ids: Annotated[list[int], NoDecode] = Field(default_factory=list)

    # ICS Schedule (direct URL + local file fallback)
    ics_url: str | None = None
    ics_file_path: Path | None = None
    ics_horizon_days: int = Field(default=30, ge=1, le=180)

    # Nano-GPT LLM (OpenAI-compatible)
    llm_api_key: SecretStr
    llm_base_url: str = "https://api.nano-gpt.com/api/v1"
    llm_model: str = "z-ai/glm-5.3-flash"

    # Storage & Scheduler
    db_path: Path = Path("study_data.db")
    timezone: str = "Asia/Yekaterinburg"
    sync_interval_hours: int = Field(default=2, ge=1, le=24)
    morning_digest_hour: int = Field(default=8, ge=0, le=23)
    morning_digest_minute: int = Field(default=0, ge=0, le=59)
    log_level: str = "INFO"

    @field_validator("tg_target_chats", mode="before")
    @classmethod
    def _parse_target_chats(cls, value: object) -> list[int | str]:
        if value is None or value == "":
            return []
        if isinstance(value, list):
            items = value
        else:
            items = [part.strip() for part in str(value).split(",") if part.strip()]

        parsed: list[int | str] = []
        for item in items:
            if isinstance(item, int):
                parsed.append(item)
                continue
            text = str(item).strip()
            if not text:
                continue
            try:
                parsed.append(int(text))
            except ValueError:
                parsed.append(text)
        return parsed

    @field_validator("elearn_course_ids", mode="before")
    @classmethod
    def _parse_elearn_course_ids(cls, value: object) -> list[int]:
        if value is None or value == "":
            return []
        if isinstance(value, list):
            return [int(v) for v in value]
        return [int(part.strip()) for part in str(value).split(",") if part.strip()]

    @field_validator("ics_url", mode="before")
    @classmethod
    def _empty_str_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("ics_file_path", mode="before")
    @classmethod
    def _empty_path_to_none(cls, value: object) -> object:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        return Path(str(value).strip())

    @property
    def tg_api_hash_value(self) -> str | None:
        return self.tg_api_hash.get_secret_value() if self.tg_api_hash else None

    @property
    def has_telethon_config(self) -> bool:
        return bool(self.tg_api_id and self.tg_api_hash_value and self.tg_target_chats)

    @property
    def has_urfu_credentials(self) -> bool:
        return bool(self.urfu_login and self.urfu_password.get_secret_value())


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
