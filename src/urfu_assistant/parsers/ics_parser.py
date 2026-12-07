"""UrFU .ics schedule parser using icalendar + recurring-ical-events.

Supports direct HTTPS URL with automatic fallback to a local .ics file.
All event dates are normalized to Asia/Yekaterinburg (+05:00).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from pathlib import Path

import httpx
import icalendar
import recurring_ical_events

from urfu_assistant.db.models import EventRecord
from urfu_assistant.db.repository import Database
from urfu_assistant.utils.datetime_utils import normalize_iso_ekb, now_ekb

logger = logging.getLogger(__name__)


class ICSParser:
    """Fetches and expands recurring .ics calendar events for the next N days."""

    def __init__(
        self,
        db: Database,
        ics_url: str | None = None,
        ics_file_path: Path | str | None = None,
        horizon_days: int = 30,
    ) -> None:
        self.db = db
        self.ics_url = ics_url
        self.ics_file_path = Path(ics_file_path) if ics_file_path else None
        self.horizon_days = horizon_days

    async def _load_ics_bytes(self) -> bytes | None:
        if self.ics_url:
            try:
                async with httpx.AsyncClient(timeout=25.0, follow_redirects=True) as client:
                    resp = await client.get(self.ics_url)
                    resp.raise_for_status()
                    logger.info("Loaded ICS schedule from URL (%d bytes)", len(resp.content))
                    return resp.content
            except Exception:
                logger.warning(
                    "Failed to fetch ICS from URL; attempting local file fallback",
                    exc_info=True,
                )

        if self.ics_file_path and self.ics_file_path.exists():
            data = await asyncio.to_thread(self.ics_file_path.read_bytes)
            logger.info("Loaded ICS schedule from local file %s (%d bytes)", self.ics_file_path, len(data))
            return data

        logger.warning("No ICS source available (neither ICS_URL nor existing ICS_FILE_PATH).")
        return None

    def parse_ics_bytes(self, raw_ics: bytes) -> list[EventRecord]:
        """Parse raw .ics bytes and expand recurring events within [now, now + horizon_days]."""
        cal = icalendar.Calendar.from_ical(raw_ics)
        start_window = now_ekb().replace(hour=0, minute=0, second=0, microsecond=0)
        end_window = start_window + timedelta(days=self.horizon_days)

        components = recurring_ical_events.of(cal).between(start_window, end_window)
        events: list[EventRecord] = []

        for comp in components:
            summary = str(comp.get("SUMMARY", "")).strip()
            if not summary:
                continue

            dtstart_prop = comp.get("DTSTART")
            dtend_prop = comp.get("DTEND")
            start_iso = normalize_iso_ekb(dtstart_prop.dt if dtstart_prop else None)
            end_iso = normalize_iso_ekb(dtend_prop.dt if dtend_prop else None)

            uid = str(comp.get("UID", summary)).strip()
            location = str(comp.get("LOCATION", "")).strip()
            description = str(comp.get("DESCRIPTION", "")).strip()

            category = self._infer_category(summary, description)
            external_id = f"ics:{uid}:{start_iso or 'nodate'}"

            events.append(
                EventRecord(
                    external_id=external_id,
                    title=summary,
                    category=category,
                    start_time=start_iso,
                    end_time=end_iso,
                    location=location,
                    source="ics",
                    details=description,
                )
            )
        return events

    @staticmethod
    def _infer_category(summary: str, description: str) -> str:
        text = f"{summary} {description}".lower()
        if any(kw in text for kw in ("экзамен", "зачет", "зачёт", "коллоквиум")):
            return "exam"
        if "прокторинг" in text:
            return "proctoring"
        return "lecture"

    async def sync(self) -> int:
        """Fetch, expand, and upsert ICS events into SQLite. Returns count of saved events."""
        raw_ics = await self._load_ics_bytes()
        if not raw_ics:
            return 0

        events = await asyncio.to_thread(self.parse_ics_bytes, raw_ics)
        changed_count = 0
        for ev in events:
            _, changed = await self.db.upsert_event(ev)
            if changed:
                changed_count += 1
        logger.info("ICS sync complete: %d expanded, %d inserted/updated", len(events), changed_count)
        return len(events)
