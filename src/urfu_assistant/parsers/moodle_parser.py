"""Shared Moodle parser for elearn.urfu.ru, exam1.urfu.ru, and exam2.urfu.ru.

Safety guarantees against accidental quiz/exam starts:
1. Strictly GET-only HTTP requests (no POST/PUT/DELETE).
2. Hard URL blacklist rejecting `startattempt.php`, `attempt.php`, `processattempt.php`
   both before sending requests and on redirect hops.
"""

from __future__ import annotations

import logging
import os
import re
from urllib.parse import unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from urfu_assistant.auth.sso_manager import SSOManager
from urfu_assistant.db.models import EventRecord, MaterialRecord
from urfu_assistant.db.repository import Database
from urfu_assistant.llm.llm_service import LLMService
from urfu_assistant.parsers.doc_extractor import extract_document_text
from urfu_assistant.utils.datetime_utils import sha256_text

logger = logging.getLogger(__name__)

FORBIDDEN_MOODLE_PATTERNS: tuple[str, ...] = (
    "startattempt.php",
    "attempt.php",
    "processattempt.php",
)

ELEARN_KEYWORDS: tuple[str, ...] = (
    "экзамен",
    "экзамену",
    "вопросы",
    "билеты",
    "зачет",
    "зачёт",
    "презентация",
    "презентации",
    "лекции",
    "лекция",
)

ELEARN_BASE = "https://elearn.urfu.ru"
EXAM_PORTALS: tuple[tuple[str, str], ...] = (
    ("exam1", "https://exam1.urfu.ru"),
    ("exam2", "https://exam2.urfu.ru"),
)


class ForbiddenMoodleURLError(ValueError):
    """Raised whenever a Moodle URL matches the forbidden quiz-attempt blacklist."""


def assert_safe_moodle_url(url: str) -> None:
    """Block any URL referencing quiz attempt endpoints."""
    lowered = url.lower()
    for forbidden in FORBIDDEN_MOODLE_PATTERNS:
        if forbidden in lowered:
            raise ForbiddenMoodleURLError(
                f"Blocked forbidden Moodle URL matching '{forbidden}': {url}"
            )


def matches_elearn_keywords(text: str) -> bool:
    lowered = text.lower()
    return any(kw in lowered for kw in ELEARN_KEYWORDS)


def _parse_course_ids_env(raw: str) -> set[int]:
    return {int(match) for match in re.findall(r"\d+", raw)}


class MoodleParser:
    """Unified httpx + BeautifulSoup4 (lxml) parser for elearn, exam1, and exam2."""

    def __init__(
        self,
        db: Database,
        sso_manager: SSOManager,
        llm: LLMService,
        elearn_course_ids: list[int] | None = None,
        elearn_ignore_course_ids: list[int] | None = None,
    ) -> None:
        self.db = db
        self.sso = sso_manager
        self.llm = llm
        self.elearn_course_ids = elearn_course_ids or []

        ignore_ids = set(elearn_ignore_course_ids or [])
        ignore_ids.update(_parse_course_ids_env(os.getenv("ELEARN_IGNORE_COURSE_IDS", "")))
        self.elearn_ignore_course_ids: set[int] = ignore_ids

    async def safe_get(
        self,
        client: httpx.AsyncClient,
        url: str,
        max_redirects: int = 5,
    ) -> httpx.Response:
        """Execute a strictly GET-only request with hop-by-hop blacklist validation."""
        current_url = url
        for _ in range(max_redirects + 1):
            assert_safe_moodle_url(current_url)
            resp = await client.get(current_url, follow_redirects=False)
            if resp.is_redirect and "location" in resp.headers:
                next_url = urljoin(str(resp.url), resp.headers["location"])
                assert_safe_moodle_url(next_url)
                current_url = next_url
                continue
            return resp
        raise httpx.TooManyRedirects(f"Too many redirects while fetching {url}")

    async def sync_all(self) -> dict[str, int]:
        """Sync elearn materials and exam1/exam2 announcements & quiz intro pages."""
        await self.sso.ensure_session()
        stats = {"elearn_materials": 0, "exam_events": 0}

        for attempt in range(2):
            auth_expired = False
            async with self.sso.build_httpx_client() as client:
                elearn_count, elearn_expired = await self._sync_elearn(client)
                if elearn_expired:
                    auth_expired = True
                else:
                    stats["elearn_materials"] += elearn_count

                if not auth_expired:
                    for portal_name, base_url in EXAM_PORTALS:
                        ev_count, portal_expired = await self._sync_exam_portal(
                            client, portal_name, base_url
                        )
                        if portal_expired:
                            auth_expired = True
                            break
                        stats["exam_events"] += ev_count

            if auth_expired and attempt == 0:
                logger.info("Moodle session expired; refreshing urfu_auth.json and retrying...")
                if await self.sso.refresh_session():
                    continue
            break

        return stats

    async def _discover_courses(
        self,
        client: httpx.AsyncClient,
        base_url: str,
        fallback_ids: list[int] | None = None,
        ignore_ids: set[int] | None = None,
    ) -> tuple[list[tuple[int, str, str]], bool]:
        """Discover enrolled courses from `/my/`, merge fallback IDs, and filter ignored IDs."""
        resp = await self.safe_get(client, f"{base_url}/my/")
        if self.sso.is_auth_expired(resp):
            return [], True

        ignored = ignore_ids or set()
        soup = BeautifulSoup(resp.text, "lxml")
        courses_map: dict[int, tuple[str, str]] = {}

        for a in soup.select("a[href*='/course/view.php?id=']"):
            href = a.get("href") or ""
            match = re.search(r"[?&]id=(\d+)", href)
            if not match:
                continue
            cid = int(match.group(1))
            if cid in ignored:
                continue
            title = a.get_text(" ", strip=True) or f"Курс {cid}"
            full_url = urljoin(base_url, href)
            if cid not in courses_map or len(title) > len(courses_map[cid][0]):
                courses_map[cid] = (title, full_url)

        for cid in fallback_ids or []:
            if cid in ignored:
                continue
            if cid not in courses_map:
                courses_map[cid] = (f"Курс {cid}", f"{base_url}/course/view.php?id={cid}")

        courses = [(cid, title, url) for cid, (title, url) in courses_map.items()]
        return courses, False

    async def _sync_elearn(self, client: httpx.AsyncClient) -> tuple[int, bool]:
        """Parse exam/lecture-related blocks, folders, and files from elearn.urfu.ru."""
        courses, expired = await self._discover_courses(
            client,
            ELEARN_BASE,
            fallback_ids=self.elearn_course_ids,
            ignore_ids=self.elearn_ignore_course_ids,
        )
        if expired:
            return 0, True

        if self.elearn_ignore_course_ids:
            logger.info(
                "elearn.urfu.ru courses to inspect: %d (ignored IDs: %s)",
                len(courses),
                sorted(self.elearn_ignore_course_ids),
            )
        else:
            logger.info("elearn.urfu.ru courses to inspect: %d", len(courses))

        saved_materials = 0

        for cid, course_name, course_url in courses:
            try:
                resp = await self.safe_get(client, course_url)
                if self.sso.is_auth_expired(resp):
                    return saved_materials, True
                soup = BeautifulSoup(resp.text, "lxml")
                page_h1 = soup.select_one("h1")
                if page_h1 and page_h1.get_text(strip=True):
                    course_name = page_h1.get_text(" ", strip=True)

                resource_links: list[tuple[str, str]] = []
                folder_links: list[tuple[str, str]] = []
                sections = soup.select("li.section, .course-section, div.content") or [soup]
                for section in sections:
                    sec_heading_el = section.select_one("h2, h3, .sectionname")
                    sec_heading = sec_heading_el.get_text(" ", strip=True) if sec_heading_el else ""
                    sec_matches = matches_elearn_keywords(sec_heading)

                    for a in section.select("a[href*='mod/resource/view.php'], a[href*='pluginfile.php']"):
                        link_text = a.get_text(" ", strip=True)
                        href = a.get("href") or ""
                        if not href or "/user/icon/" in href or "/theme/" in href:
                            continue
                        if sec_matches or matches_elearn_keywords(link_text):
                            resource_links.append((link_text or "Материал", urljoin(ELEARN_BASE, href)))

                    for a in section.select("a[href*='mod/folder/view.php']"):
                        link_text = a.get_text(" ", strip=True)
                        href = a.get("href") or ""
                        if not href:
                            continue
                        if sec_matches or matches_elearn_keywords(link_text):
                            folder_links.append((link_text or "Папка", urljoin(ELEARN_BASE, href)))

                seen_folders: set[str] = set()
                for folder_title, folder_url in folder_links:
                    if folder_url in seen_folders:
                        continue
                    seen_folders.add(folder_url)
                    f_resp = await self.safe_get(client, folder_url)
                    if self.sso.is_auth_expired(f_resp):
                        return saved_materials, True
                    if f_resp.status_code >= 400:
                        continue
                    f_soup = BeautifulSoup(f_resp.text, "lxml")
                    f_main = f_soup.select_one("#region-main, [role='main']") or f_soup
                    for fa in f_main.select("a[href*='pluginfile.php']"):
                        f_href = fa.get("href") or ""
                        if not f_href or "/user/icon/" in f_href or "/theme/" in f_href:
                            continue
                        f_name = fa.get_text(" ", strip=True) or "Файл"
                        resource_links.append((f"{folder_title} — {f_name}", urljoin(str(f_resp.url), f_href)))

                seen_urls: set[str] = set()
                for res_title, res_url in resource_links:
                    if res_url in seen_urls:
                        continue
                    seen_urls.add(res_url)
                    if await self._download_and_store_resource(client, cid, course_name, res_title, res_url):
                        saved_materials += 1
            except ForbiddenMoodleURLError:
                logger.warning("Blocked forbidden URL while parsing elearn course %d", cid)
            except Exception:
                logger.warning("Failed to parse elearn course %d", cid, exc_info=True)

        return saved_materials, False

    async def _download_and_store_resource(
        self,
        client: httpx.AsyncClient,
        course_id: int,
        course_name: str,
        title: str,
        url: str,
    ) -> bool:
        resp = await self.safe_get(client, url)
        if self.sso.is_auth_expired(resp) or resp.status_code >= 400:
            return False

        content_type = resp.headers.get("content-type", "")
        content_disp = resp.headers.get("content-disposition", "")
        filename = self._extract_filename(str(resp.url), content_disp)

        if "text/html" in content_type.lower():
            soup = BeautifulSoup(resp.text, "lxml")
            file_link = soup.select_one("a[href*='pluginfile.php']")
            if not file_link or not file_link.get("href"):
                return False
            direct_url = urljoin(str(resp.url), file_link["href"])
            resp = await self.safe_get(client, direct_url)
            if resp.status_code >= 400:
                return False
            content_type = resp.headers.get("content-type", "")
            content_disp = resp.headers.get("content-disposition", "")
            filename = self._extract_filename(str(resp.url), content_disp)

        content_hash = sha256_text(f"{url}:{len(resp.content)}:{resp.content[:256].hex()}")
        if await self.db.is_hash_processed(content_hash):
            return False

        extracted = await extract_document_text(
            resp.content, filename=filename, content_type=content_type
        )
        if not extracted.strip():
            return False

        mat = MaterialRecord(
            external_id=f"elearn:{course_id}:{sha256_text(url)[:16]}",
            course_name=course_name,
            title=title,
            source_url=url,
            content_text=extracted,
            content_hash=content_hash,
        )
        updated = await self.db.upsert_material(mat)
        await self.db.mark_hash_processed(content_hash, source="elearn")
        return updated

    @staticmethod
    def _extract_filename(url: str, content_disposition: str) -> str | None:
        match = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)\"?", content_disposition, re.I)
        if match:
            return unquote(match.group(1).strip())
        path = urlparse(url).path
        return unquote(path.rsplit("/", 1)[-1]) if "/" in path else None

    async def _sync_exam_portal(
        self,
        client: httpx.AsyncClient,
        portal_name: str,
        base_url: str,
    ) -> tuple[int, bool]:
        """Parse exam schedules, proctoring slots, and quiz intro pages (`/mod/quiz/view.php`)."""
        courses, expired = await self._discover_courses(client, base_url)
        if expired:
            return 0, True

        logger.info("%s courses discovered: %d", portal_name, len(courses))
        events_saved = 0

        for cid, course_name, course_url in courses:
            try:
                resp = await self.safe_get(client, course_url)
                if self.sso.is_auth_expired(resp):
                    return events_saved, True

                soup = BeautifulSoup(resp.text, "lxml")
                main_region = soup.select_one("#region-main, [role='main']") or soup
                page_text_parts = [f"Портал: {portal_name} | Курс: {course_name}"]
                page_text_parts.append(main_region.get_text("\n", strip=True)[:12000])

                # Safely inspect `/mod/quiz/view.php` intro pages (strictly GET, never attempt links)
                quiz_links: set[str] = set()
                for a in main_region.select("a[href*='/mod/quiz/view.php']"):
                    href = a.get("href") or ""
                    if href:
                        quiz_links.add(urljoin(base_url, href))

                for quiz_url in list(quiz_links)[:10]:
                    try:
                        q_resp = await self.safe_get(client, quiz_url)
                        if q_resp.status_code == 200 and not self.sso.is_auth_expired(q_resp):
                            q_soup = BeautifulSoup(q_resp.text, "lxml")
                            q_main = q_soup.select_one("#region-main, [role='main']") or q_soup
                            q_text = q_main.get_text("\n", strip=True)[:4000]
                            page_text_parts.append(f"\n--- Вводная теста ({quiz_url}) ---\n{q_text}")
                    except ForbiddenMoodleURLError:
                        logger.warning("Blocked forbidden URL on %s: %s", portal_name, quiz_url)

                combined_text = "\n".join(page_text_parts)
                page_hash = sha256_text(combined_text)
                if await self.db.is_hash_processed(page_hash):
                    continue

                extracted = await self.llm.extract_events(
                    combined_text,
                    source_hint=f"{portal_name}:{course_name}",
                )
                for idx, item in enumerate(extracted):
                    ev = EventRecord(
                        external_id=f"{portal_name}:{cid}:{page_hash[:10]}:{idx}",
                        title=item.title,
                        category=item.category,
                        start_time=item.start_time,
                        end_time=item.end_time,
                        location=item.location or base_url,
                        source=portal_name,
                        details=item.details,
                    )
                    await self.db.upsert_event(ev)
                    events_saved += 1

                await self.db.mark_hash_processed(page_hash, source=portal_name)
            except ForbiddenMoodleURLError:
                logger.warning("Blocked forbidden URL on %s course %d", portal_name, cid)
            except Exception:
                logger.warning("Failed to parse %s course %d", portal_name, cid, exc_info=True)

        return events_saved, False