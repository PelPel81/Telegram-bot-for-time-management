"""Async SQLite repository (aiosqlite) with automatic Asia/Yekaterinburg date normalization."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from pathlib import Path

import aiosqlite

from urfu_assistant.db.models import EventRecord, MaterialRecord
from urfu_assistant.utils.datetime_utils import normalize_iso_ekb, now_ekb

logger = logging.getLogger(__name__)

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    external_id TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    category TEXT NOT NULL CHECK(category IN ('exam', 'proctoring', 'homework', 'lecture', 'event')),
    start_time TEXT,
    end_time TEXT,
    location TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '',
    is_archived INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_start_time ON events(start_time);
CREATE INDEX IF NOT EXISTS idx_events_category ON events(category);
CREATE INDEX IF NOT EXISTS idx_events_source ON events(source);

CREATE TABLE IF NOT EXISTS materials (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    external_id TEXT NOT NULL UNIQUE,
    course_name TEXT NOT NULL,
    title TEXT NOT NULL,
    source_url TEXT NOT NULL DEFAULT '',
    content_text TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    is_archived INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_materials_course ON materials(course_name);

CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content TEXT NOT NULL,
    is_archived INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS processed_hashes (
    content_hash TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    processed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kv_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


class Database:
    """Async SQLite storage wrapper."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self._conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        if self.db_path.parent and str(self.db_path.parent) not in ("", "."):
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self.db_path))
        self._conn.row_factory = aiosqlite.Row
        await self._conn.executescript(SCHEMA_SQL)
        await self._migrate_schema()
        await self._conn.commit()
        logger.info("SQLite database initialized at %s", self.db_path)

    async def _migrate_schema(self) -> None:
        for table in ("events", "materials"):
            async with self.conn.execute(f"PRAGMA table_info({table})") as cursor:
                cols = {row["name"] for row in await cursor.fetchall()}
            if "is_archived" not in cols:
                await self.conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN is_archived INTEGER NOT NULL DEFAULT 0"
                )
                logger.info("Migrated table '%s': added is_archived column", table)

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected. Call await db.connect() first.")
        return self._conn

    # ------------------------------------------------------------------
    # Events
    # ------------------------------------------------------------------
    async def upsert_event(self, event: EventRecord) -> tuple[bool, bool]:
        """Insert or update an event by `external_id`.

        All timestamps are normalized to Asia/Yekaterinburg (+05:00) prior to saving.
        Returns `(is_new, changed)`.
        """
        norm_start = normalize_iso_ekb(event.start_time)
        norm_end = normalize_iso_ekb(event.end_time)
        now_iso = now_ekb().isoformat(timespec="seconds")

        async with self.conn.execute(
            """
            SELECT title, category, start_time, end_time, location, source, details
            FROM events
            WHERE external_id = ?
            """,
            (event.external_id,),
        ) as cursor:
            existing = await cursor.fetchone()

        if existing is None:
            await self.conn.execute(
                """
                INSERT INTO events (
                    external_id, title, category, start_time, end_time,
                    location, source, details, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.external_id,
                    event.title.strip(),
                    event.category,
                    norm_start,
                    norm_end,
                    event.location.strip(),
                    event.source.strip(),
                    event.details.strip(),
                    now_iso,
                ),
            )
            await self.conn.commit()
            return True, True

        changed = (
            existing["title"] != event.title.strip()
            or existing["category"] != event.category
            or existing["start_time"] != norm_start
            or existing["end_time"] != norm_end
            or existing["location"] != event.location.strip()
            or existing["source"] != event.source.strip()
            or existing["details"] != event.details.strip()
        )
        if changed:
            await self.conn.execute(
                """
                UPDATE events
                SET title = ?, category = ?, start_time = ?, end_time = ?,
                    location = ?, source = ?, details = ?, updated_at = ?
                WHERE external_id = ?
                """,
                (
                    event.title.strip(),
                    event.category,
                    norm_start,
                    norm_end,
                    event.location.strip(),
                    event.source.strip(),
                    event.details.strip(),
                    now_iso,
                    event.external_id,
                ),
            )
            await self.conn.commit()
        return False, changed

    async def delete_events_by_prefix(
        self,
        prefix: str,
        keep_external_ids: set[str] | None = None,
    ) -> int:
        """Remove stale sub-events (e.g. when a Telegram post is edited)."""
        keep = keep_external_ids or set()
        async with self.conn.execute(
            "SELECT external_id FROM events WHERE external_id LIKE ?",
            (f"{prefix}%",),
        ) as cursor:
            rows = await cursor.fetchall()

        to_delete = [r["external_id"] for r in rows if r["external_id"] not in keep]
        if not to_delete:
            return 0

        placeholders = ",".join("?" for _ in to_delete)
        await self.conn.execute(
            f"DELETE FROM events WHERE external_id IN ({placeholders})",
            to_delete,
        )
        await self.conn.commit()
        return len(to_delete)

    async def get_events_between(
        self,
        start_dt: datetime,
        end_dt: datetime,
        include_undated: bool = False,
    ) -> list[EventRecord]:
        """Return active events whose `start_time` falls within `[start_dt, end_dt]`."""
        start_iso = normalize_iso_ekb(start_dt)
        end_iso = normalize_iso_ekb(end_dt)

        if include_undated:
            sql = """
                SELECT external_id, title, category, start_time, end_time, location, source, details
                FROM events
                WHERE is_archived = 0
                  AND ((start_time >= ? AND start_time <= ?) OR start_time IS NULL)
                ORDER BY CASE WHEN start_time IS NULL THEN 1 ELSE 0 END, start_time ASC
            """
        else:
            sql = """
                SELECT external_id, title, category, start_time, end_time, location, source, details
                FROM events
                WHERE is_archived = 0
                  AND start_time >= ? AND start_time <= ?
                ORDER BY start_time ASC
            """
        async with self.conn.execute(sql, (start_iso, end_iso)) as cursor:
            rows = await cursor.fetchall()

        return [EventRecord(**dict(row)) for row in rows]

    async def get_upcoming_events(self, days: int = 30, limit: int = 120) -> list[EventRecord]:
        now = now_ekb()
        start_iso = normalize_iso_ekb(now - timedelta(hours=2))
        end_iso = normalize_iso_ekb(now + timedelta(days=days))
        sql = """
            SELECT external_id, title, category, start_time, end_time, location, source, details
            FROM events
            WHERE is_archived = 0
              AND ((start_time >= ? AND start_time <= ?) OR start_time IS NULL)
            ORDER BY CASE WHEN start_time IS NULL THEN 1 ELSE 0 END, start_time ASC
            LIMIT ?
        """
        async with self.conn.execute(sql, (start_iso, end_iso, limit)) as cursor:
            rows = await cursor.fetchall()
        return [EventRecord(**dict(row)) for row in rows]

    # ------------------------------------------------------------------
    # Materials & Semester Archiving
    # ------------------------------------------------------------------
    async def upsert_material(self, material: MaterialRecord) -> bool:
        """Upsert extracted document text by `external_id`. Returns True if inserted/updated."""
        now_iso = now_ekb().isoformat(timespec="seconds")
        async with self.conn.execute(
            "SELECT content_hash FROM materials WHERE external_id = ?",
            (material.external_id,),
        ) as cursor:
            existing = await cursor.fetchone()

        if existing is not None and existing["content_hash"] == material.content_hash:
            return False

        await self.conn.execute(
            """
            INSERT INTO materials (
                external_id, course_name, title, source_url, content_text, content_hash, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(external_id) DO UPDATE SET
                course_name = excluded.course_name,
                title = excluded.title,
                source_url = excluded.source_url,
                content_text = excluded.content_text,
                content_hash = excluded.content_hash,
                is_archived = 0,
                updated_at = excluded.updated_at
            """,
            (
                material.external_id,
                material.course_name.strip(),
                material.title.strip(),
                material.source_url.strip(),
                material.content_text,
                material.content_hash,
                now_iso,
            ),
        )
        await self.conn.commit()
        return True

    async def search_materials(
        self,
        query: str,
        limit: int = 6,
        max_chars_per_doc: int = 15000,
    ) -> list[MaterialRecord]:
        """Keyword and stem search over active (non-archived) materials."""
        tokens = [
            tok.lower()
            for tok in re.findall(r"[0-9A-Za-zА-Яа-яЁё]{3,}", query)
        ]

        async with self.conn.execute(
            """
            SELECT external_id, course_name, title, source_url, content_text, content_hash
            FROM materials
            WHERE is_archived = 0
            ORDER BY id DESC
            """
        ) as cursor:
            rows = await cursor.fetchall()

        if not rows:
            return []

        scored: list[tuple[int, aiosqlite.Row]] = []
        for row in rows:
            haystack = f"{row['course_name']} {row['title']} {row['content_text']}".lower()
            if not tokens:
                score = 1
            else:
                score = 0
                for tok in tokens:
                    exact = haystack.count(tok)
                    if exact:
                        score += exact * 3
                    elif len(tok) >= 5:
                        score += haystack.count(tok[:4])
            if score > 0:
                scored.append((score, row))

        if not scored:
            scored = [(0, row) for row in rows[:limit]]
        else:
            scored.sort(key=lambda item: item[0], reverse=True)

        results: list[MaterialRecord] = []
        for _, row in scored[:limit]:
            text = row["content_text"]
            if len(text) > max_chars_per_doc:
                text = text[:max_chars_per_doc] + "\n...[обрезано]"
            results.append(
                MaterialRecord(
                    external_id=row["external_id"],
                    course_name=row["course_name"],
                    title=row["title"],
                    source_url=row["source_url"],
                    content_text=text,
                    content_hash=row["content_hash"],
                )
            )
        return results

    async def list_materials(self) -> list[dict]:
        async with self.conn.execute(
            """
            SELECT id, course_name, title, length(content_text) AS chars, is_archived
            FROM materials
            ORDER BY is_archived ASC, course_name ASC, id ASC
            """
        ) as cursor:
            rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def set_archive_status(self, target: str, archived: bool) -> tuple[int, int]:
        """Archive or restore materials (by numeric ID or course/title substring) and matching events."""
        flag = 1 if archived else 0
        cleaned = target.strip()
        if not cleaned:
            return 0, 0

        if cleaned.isdigit():
            cur = await self.conn.execute(
                "UPDATE materials SET is_archived = ? WHERE id = ?",
                (flag, int(cleaned)),
            )
            await self.conn.commit()
            return cur.rowcount, 0

        pattern = f"%{cleaned}%"
        cur_mat = await self.conn.execute(
            """
            UPDATE materials
            SET is_archived = ?
            WHERE course_name LIKE ? COLLATE NOCASE OR title LIKE ? COLLATE NOCASE
            """,
            (flag, pattern, pattern),
        )
        cur_ev = await self.conn.execute(
            """
            UPDATE events
            SET is_archived = ?
            WHERE title LIKE ? COLLATE NOCASE OR details LIKE ? COLLATE NOCASE
            """,
            (flag, pattern, pattern),
        )
        await self.conn.commit()
        return cur_mat.rowcount, cur_ev.rowcount

    async def archive_undated_events(self) -> int:
        cur = await self.conn.execute(
            "UPDATE events SET is_archived = 1 WHERE start_time IS NULL AND is_archived = 0"
        )
        await self.conn.commit()
        return cur.rowcount

    # ------------------------------------------------------------------
    # Personal Notes
    # ------------------------------------------------------------------
    async def add_note(self, content: str) -> int:
        now_iso = now_ekb().isoformat(timespec="seconds")
        cur = await self.conn.execute(
            "INSERT INTO notes (content, is_archived, created_at) VALUES (?, 0, ?)",
            (content.strip(), now_iso),
        )
        await self.conn.commit()
        return int(cur.lastrowid or 0)

    async def get_active_notes(self, limit: int = 50) -> list[dict]:
        async with self.conn.execute(
            """
            SELECT id, content, created_at
            FROM notes
            WHERE is_archived = 0
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def delete_note(self, note_id: int) -> bool:
        cur = await self.conn.execute(
            "UPDATE notes SET is_archived = 1 WHERE id = ? AND is_archived = 0",
            (note_id,),
        )
        await self.conn.commit()
        return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Processed hashes & KV state
    # ------------------------------------------------------------------
    async def is_hash_processed(self, content_hash: str) -> bool:
        async with self.conn.execute(
            "SELECT 1 FROM processed_hashes WHERE content_hash = ?",
            (content_hash,),
        ) as cursor:
            return (await cursor.fetchone()) is not None

    async def mark_hash_processed(self, content_hash: str, source: str) -> None:
        now_iso = now_ekb().isoformat(timespec="seconds")
        await self.conn.execute(
            """
            INSERT OR IGNORE INTO processed_hashes (content_hash, source, processed_at)
            VALUES (?, ?, ?)
            """,
            (content_hash, source, now_iso),
        )
        await self.conn.commit()

    async def get_state(self, key: str, default: str | None = None) -> str | None:
        async with self.conn.execute(
            "SELECT value FROM kv_state WHERE key = ?",
            (key,),
        ) as cursor:
            row = await cursor.fetchone()
        return row["value"] if row is not None else default

    async def set_state(self, key: str, value: str) -> None:
        now_iso = now_ekb().isoformat(timespec="seconds")
        await self.conn.execute(
            """
            INSERT INTO kv_state (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, value, now_iso),
        )
        await self.conn.commit()