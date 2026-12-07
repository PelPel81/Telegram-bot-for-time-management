"""Tests for SQLite repository, Asia/Yekaterinburg date normalization, and deduplication."""

from __future__ import annotations

from pathlib import Path

import pytest

from urfu_assistant.db.models import EventRecord, MaterialRecord
from urfu_assistant.db.repository import Database
from urfu_assistant.utils.datetime_utils import normalize_iso_ekb


def test_normalize_iso_ekb_converts_utc_and_naive() -> None:
    # UTC 05:00 -> EKB 10:00+05:00
    assert normalize_iso_ekb("2026-05-10T05:00:00Z") == "2026-05-10T10:00:00+05:00"
    # Moscow (+03:00) 08:00 -> EKB 10:00+05:00
    assert normalize_iso_ekb("2026-05-10T08:00:00+03:00") == "2026-05-10T10:00:00+05:00"
    # Naive datetime is tagged +05:00
    assert normalize_iso_ekb("2026-05-10 14:30") == "2026-05-10T14:30:00+05:00"


@pytest.mark.asyncio
async def test_upsert_event_normalizes_dates_and_updates_in_place(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    await db.connect()
    try:
        ev = EventRecord(
            external_id="tg:100:42:0",
            title="Экзамен по БД",
            category="exam",
            start_time="2026-06-15T05:00:00Z",
            end_time="2026-06-15T07:00:00Z",
            location="Р-201",
            source="tg:study",
            details="Взять зачетку",
        )
        is_new, changed = await db.upsert_event(ev)
        assert is_new is True
        assert changed is True

        # Re-inserting identical record reports unchanged
        is_new2, changed2 = await db.upsert_event(ev)
        assert is_new2 is False
        assert changed2 is False

        # Editing room updates existing row without duplicating
        ev_edited = ev.model_copy(update={"location": "Р-305"})
        is_new3, changed3 = await db.upsert_event(ev_edited)
        assert is_new3 is False
        assert changed3 is True

        async with db.conn.execute("SELECT * FROM events WHERE external_id = ?", (ev.external_id,)) as cur:
            rows = await cur.fetchall()
        assert len(rows) == 1
        assert rows[0]["start_time"] == "2026-06-15T10:00:00+05:00"
        assert rows[0]["end_time"] == "2026-06-15T12:00:00+05:00"
        assert rows[0]["location"] == "Р-305"
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_hashes_kv_state_and_material_search(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    await db.connect()
    try:
        assert await db.is_hash_processed("abc123") is False
        await db.mark_hash_processed("abc123", "tg:1")
        assert await db.is_hash_processed("abc123") is True

        assert await db.get_state("tg_backfill_done", "0") == "0"
        await db.set_state("tg_backfill_done", "1")
        assert await db.get_state("tg_backfill_done", "0") == "1"

        mat = MaterialRecord(
            external_id="elearn:10:deadbeef",
            course_name="Базы данных",
            title="Вопросы к экзамену.pdf",
            source_url="https://elearn.urfu.ru/mod/resource/view.php?id=1",
            content_text="Билет 1: Нормальные формы 1НФ, 2НФ, 3НФ, НФБК.",
            content_hash="hash1",
        )
        assert await db.upsert_material(mat) is True
        assert await db.upsert_material(mat) is False

        found = await db.search_materials("нормальные формы")
        assert len(found) == 1
        assert found[0].title == "Вопросы к экзамену.pdf"
    finally:
        await db.close()
