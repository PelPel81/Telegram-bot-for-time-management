"""Open edX JSON REST API parser for openedu.ru (courses.openedu.ru).

Uses clean JSON endpoints without HTML scraping:
1. GET /api/enrollment/v1/enrollment
2. GET /api/course_home/dates/{course_id}?browser_timezone=Asia%2FYekaterinburg
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import quote

import httpx

from urfu_assistant.auth.sso_manager import SSOManager
from urfu_assistant.db.models import EventRecord
from urfu_assistant.db.repository import Database
from urfu_assistant.utils.datetime_utils import normalize_iso_ekb, sha256_text

logger = logging.getLogger(__name__)

OPENEDU_BASE = "https://courses.openedu.ru"
ENROLLMENT_URL = f"{OPENEDU_BASE}/api/enrollment/v1/enrollment"
COURSE_DATES_URL_TMPL = (
    f"{OPENEDU_BASE}/api/course_home/dates/{{course_id}}"
    "?browser_timezone=Asia%2FYekaterinburg"
)


class OpenEduParser:
    """Fetches active Open edX courses and their deadlines / Examus proctoring dates."""

    def __init__(self, db: Database, sso_manager: SSOManager) -> None:
        self.db = db
        self.sso = sso_manager

    async def _get_json(self, client: httpx.AsyncClient, url: str) -> tuple[Any | None, bool]:
        resp = await client.get(url, headers={"Accept": "application/json"})
        if self.sso.is_auth_expired(resp):
            return None, True
        if resp.status_code >= 400:
            logger.warning("OpenEdu API %s returned HTTP %d", url, resp.status_code)
            return None, False
        try:
            return resp.json(), False
        except ValueError:
            logger.warning("OpenEdu API %s returned non-JSON response", url)
            return None, True

    @staticmethod
    def parse_enrollments(payload: Any) -> list[tuple[str, str]]:
        if not isinstance(payload, list):
            return []
        courses: list[tuple[str, str]] = []
        for item in payload:
            if not isinstance(item, dict) or not item.get("is_active", True):
                continue
            details = item.get("course_details") or {}
            course_id = details.get("course_id") or item.get("course_id")
            course_name = details.get("course_name") or str(course_id or "")
            if course_id:
                courses.append((str(course_id), str(course_name)))
        return courses

    @staticmethod
    def parse_course_dates(course_id: str, course_name: str, payload: Any) -> list[EventRecord]:
        if not isinstance(payload, dict):
            return []
        blocks = payload.get("course_date_blocks") or []
        events: list[EventRecord] = []

        for block in blocks:
            if not isinstance(block, dict):
                continue
            start_iso = normalize_iso_ekb(block.get("date"))
            if not start_iso:
                continue

            title = str(block.get("title") or "").strip()
            description = str(block.get("description") or "").strip()
            date_type = str(block.get("date_type") or "").lower()
            link = str(block.get("link") or "").strip()
            if not title:
                title = description or "Контрольная точка OpenEdu"

            combined = f"{title} {description} {date_type}".lower()
            if any(k in combined for k in ("прокторинг", "examus", "proctor")):
                category = "proctoring"
            elif any(k in combined for k in ("экзамен", "итогов", "exam", "final")):
                category = "exam"
            elif any(k in combined for k in ("assignment", "due", "дедлайн", "тест", "контрольн", "задан")):
                category = "homework"
            else:
                category = "event"

            stable_key = sha256_text(f"{course_id}|{title}|{start_iso}")[:16]
            details_parts = [p for p in (description, link) if p]
            events.append(
                EventRecord(
                    external_id=f"openedu:{course_id}:{stable_key}",
                    title=f"{course_name}: {title}",
                    category=category,
                    start_time=start_iso,
                    end_time=None,
                    location=link or "courses.openedu.ru",
                    source="openedu",
                    details=" | ".join(details_parts),
                )
            )
        return events

    async def sync(self) -> int:
        await self.sso.ensure_session()
        saved = 0

        for attempt in range(2):
            async with self.sso.build_httpx_client() as client:
                enroll_data, expired = await self._get_json(client, ENROLLMENT_URL)
                if expired:
                    if attempt == 0 and await self.sso.refresh_session():
                        continue
                    logger.warning("OpenEdu auth expired and could not be refreshed.")
                    return 0

                courses = self.parse_enrollments(enroll_data)
                logger.info("OpenEdu active courses discovered: %d", len(courses))

                for course_id, course_name in courses:
                    encoded_id = quote(course_id, safe="")
                    dates_url = COURSE_DATES_URL_TMPL.format(course_id=encoded_id)
                    dates_payload, dates_expired = await self._get_json(client, dates_url)
                    if dates_expired:
                        logger.warning("OpenEdu session expired mid-sync on %s", course_id)
                        break
                    for ev in self.parse_course_dates(course_id, course_name, dates_payload):
                        await self.db.upsert_event(ev)
                        saved += 1
                break

        logger.info("OpenEdu sync complete: %d date events processed", saved)
        return saved
