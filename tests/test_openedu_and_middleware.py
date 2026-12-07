"""Tests for Open edX JSON REST API parsing and OwnerOnlyMiddleware."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from urfu_assistant.bot.middlewares import OwnerOnlyMiddleware
from urfu_assistant.parsers.openedu_parser import OpenEduParser


def test_openedu_parse_enrollments_and_dates() -> None:
    enroll_payload = [
        {
            "is_active": True,
            "course_details": {
                "course_id": "course-v1:urfu+PROG+spring_2026",
                "course_name": "Программирование на Python",
            },
        },
        {
            "is_active": False,
            "course_details": {
                "course_id": "course-v1:urfu+OLD+fall_2025",
                "course_name": "Старый курс",
            },
        },
    ]
    courses = OpenEduParser.parse_enrollments(enroll_payload)
    assert courses == [("course-v1:urfu+PROG+spring_2026", "Программирование на Python")]

    dates_payload = {
        "course_date_blocks": [
            {
                "title": "Итоговый экзамен (Examus прокторинг)",
                "description": "Запись на прокторинг открыта",
                "date": "2026-06-20T09:00:00Z",
                "date_type": "exam",
                "link": "https://courses.openedu.ru/exam/1",
            },
            {
                "title": "Контрольная точка 2",
                "description": "Дедлайн сдачи теста",
                "date": "2026-05-12T18:59:00Z",
                "date_type": "assignment-due-date",
                "link": "",
            },
        ]
    }
    events = OpenEduParser.parse_course_dates(
        "course-v1:urfu+PROG+spring_2026",
        "Программирование на Python",
        dates_payload,
    )
    assert len(events) == 2
    assert events[0].category == "proctoring"
    assert events[0].start_time == "2026-06-20T14:00:00+05:00"
    assert events[1].category == "homework"
    assert events[1].start_time == "2026-05-12T23:59:00+05:00"


@pytest.mark.asyncio
async def test_owner_only_middleware_allows_owner_and_drops_others() -> None:
    middleware = OwnerOnlyMiddleware(allowed_user_id=777)
    called_with: list[Any] = []

    async def dummy_handler(event: Any, data: dict[str, Any]) -> str:
        called_with.append(data["event_from_user"].id)
        return "ok"

    # Non-owner is silently ignored
    res_other = await middleware(
        dummy_handler,
        SimpleNamespace(),
        {"event_from_user": SimpleNamespace(id=999)},
    )
    assert res_other is None
    assert called_with == []

    # Missing user is silently ignored
    res_none = await middleware(dummy_handler, SimpleNamespace(), {})
    assert res_none is None
    assert called_with == []

    # Owner passes through
    res_owner = await middleware(
        dummy_handler,
        SimpleNamespace(),
        {"event_from_user": SimpleNamespace(id=777)},
    )
    assert res_owner == "ok"
    assert called_with == [777]
