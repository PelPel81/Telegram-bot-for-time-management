"""Tests for Moodle URL safety guard, keyword filter, and SSO low-memory Chromium flags."""

from __future__ import annotations

import httpx
import pytest

from urfu_assistant.auth.sso_manager import CHROMIUM_LOW_MEMORY_ARGS, SSOManager
from urfu_assistant.parsers.moodle_parser import (
    ForbiddenMoodleURLError,
    MoodleParser,
    assert_safe_moodle_url,
    matches_elearn_keywords,
)


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://exam1.urfu.ru/mod/quiz/startattempt.php?cmid=123",
        "https://exam2.urfu.ru/mod/quiz/attempt.php?attempt=999",
        "https://elearn.urfu.ru/mod/quiz/processattempt.php",
        "https://exam1.urfu.ru/mod/quiz/STARTATTEMPT.PHP?cmid=1",
    ],
)
def test_forbidden_moodle_urls_are_blocked(bad_url: str) -> None:
    with pytest.raises(ForbiddenMoodleURLError):
        assert_safe_moodle_url(bad_url)


def test_safe_quiz_view_url_is_allowed() -> None:
    assert_safe_moodle_url("https://exam1.urfu.ru/mod/quiz/view.php?id=456")
    assert_safe_moodle_url("https://elearn.urfu.ru/mod/resource/view.php?id=789")


@pytest.mark.asyncio
async def test_safe_get_blocks_redirect_to_startattempt() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302,
            headers={"Location": "https://exam1.urfu.ru/mod/quiz/startattempt.php?cmid=1"},
        )

    transport = httpx.MockTransport(_handler)
    sso = SSOManager(login="", password="")
    parser = MoodleParser(db=None, sso_manager=sso, llm=None)  # type: ignore[arg-type]

    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(ForbiddenMoodleURLError):
            await parser.safe_get(client, "https://exam1.urfu.ru/mod/quiz/view.php?id=1")


def test_elearn_keyword_filter() -> None:
    assert matches_elearn_keywords("Вопросы к экзамену 2026") is True
    assert matches_elearn_keywords("Презентация лекции 4") is True
    assert matches_elearn_keywords("Билеты к зачету") is True
    assert matches_elearn_keywords("Форум новостей и объявлений") is False


def test_chromium_low_memory_flags_present() -> None:
    for flag in ("--disable-dev-shm-usage", "--no-gpu", "--disable-extensions", "--no-sandbox"):
        assert flag in CHROMIUM_LOW_MEMORY_ARGS
