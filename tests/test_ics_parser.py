"""Tests for ICS recurring event expansion and local file fallback."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from urfu_assistant.db.repository import Database
from urfu_assistant.parsers.ics_parser import ICSParser
from urfu_assistant.utils.datetime_utils import now_ekb


def _build_sample_ics() -> bytes:
    start = (now_ekb() + timedelta(days=1)).replace(hour=10, minute=15, second=0, microsecond=0)
    end = start + timedelta(hours=1, minutes=30)
    dtstart = start.strftime("%Y%m%dT%H%M%S")
    dtend = end.strftime("%Y%m%dT%H%M%S")

    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//UrFU Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:urfu-lecture-1@urfu.ru\r\n"
        f"DTSTART;TZID=Asia/Yekaterinburg:{dtstart}\r\n"
        f"DTEND;TZID=Asia/Yekaterinburg:{dtend}\r\n"
        "RRULE:FREQ=WEEKLY;COUNT=4\r\n"
        "SUMMARY:Математический анализ (Лекция)\r\n"
        "LOCATION:РИ-301\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    return ics.encode("utf-8")


@pytest.mark.asyncio
async def test_ics_parser_expands_weekly_recurrence_from_local_fallback(tmp_path: Path) -> None:
    ics_file = tmp_path / "schedule.ics"
    ics_file.write_bytes(_build_sample_ics())

    db = Database(tmp_path / "test.db")
    await db.connect()
    try:
        parser = ICSParser(
            db=db,
            ics_url=None,
            ics_file_path=ics_file,
            horizon_days=30,
        )
        count = await parser.sync()
        assert count == 4

        upcoming = await db.get_upcoming_events(days=30)
        assert len(upcoming) == 4
        for ev in upcoming:
            assert ev.category == "lecture"
            assert ev.start_time is not None and ev.start_time.endswith("+05:00")
            assert ev.location == "РИ-301"
    finally:
        await db.close()
