"""Tests for Nano-GPT LLMService configuration and JSON fence stripping."""

from __future__ import annotations

from urfu_assistant.config import Settings
from urfu_assistant.llm.llm_service import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    LLMService,
    _strip_json_fences,
)


def test_nanogpt_defaults_in_settings_and_service() -> None:
    settings = Settings(
        _env_file=None,
        bot_token="123:test",
        allowed_user_id=12345,
        llm_api_key="test-key",
    )
    assert settings.llm_model == "z-ai/glm-5.3-flash"
    assert settings.llm_base_url == "https://api.nano-gpt.com/api/v1"

    svc = LLMService(api_key="test-key")
    assert svc.model == DEFAULT_MODEL == "z-ai/glm-5.3-flash"
    assert svc.base_url == DEFAULT_BASE_URL == "https://api.nano-gpt.com/api/v1"


def test_strip_json_fences() -> None:
    fenced = '```json\n{"events": []}\n```'
    assert _strip_json_fences(fenced) == '{"events": []}'
    assert _strip_json_fences('{"events": []}') == '{"events": []}'
