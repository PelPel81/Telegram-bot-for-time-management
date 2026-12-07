"""Timezone normalization utilities (strictly Asia/Yekaterinburg, +05:00)."""

from __future__ import annotations

import hashlib
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TZ_NAME = "Asia/Yekaterinburg"


def get_yekaterinburg_tz(tz_name: str = DEFAULT_TZ_NAME) -> timezone | ZoneInfo:
    """Return ZoneInfo for Asia/Yekaterinburg, falling back to fixed +05:00 if tzdata is missing."""
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=5), name=tz_name)


YEKATERINBURG_TZ = get_yekaterinburg_tz()


def now_ekb() -> datetime:
    """Current timezone-aware datetime in Asia/Yekaterinburg (+05:00)."""
    return datetime.now(YEKATERINBURG_TZ)


def normalize_to_ekb(value: datetime | date | str | None) -> datetime | None:
    """Convert any datetime, date, or ISO-8601 string into Asia/Yekaterinburg (+05:00).

    - Timezone-aware datetimes are converted via `.astimezone(YEKATERINBURG_TZ)`.
    - Naive datetimes are assumed to already be in Asia/Yekaterinburg and tagged with `+05:00`.
    - `date` objects (non-datetime) are set to `00:00:00+05:00`.
    - Strings are parsed via `datetime.fromisoformat` (handling trailing `Z` and common formats).
    """
    if value is None:
        return None

    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=YEKATERINBURG_TZ)
        return value.astimezone(YEKATERINBURG_TZ)

    if isinstance(value, date):
        return datetime.combine(value, time.min, tzinfo=YEKATERINBURG_TZ)

    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(raw)
            return normalize_to_ekb(parsed)
        except ValueError:
            pass

        # Fallback common date-only or Russian date-time strings
        for fmt in (
            "%Y-%m-%d %H:%M",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d",
            "%d.%m.%Y %H:%M",
            "%d.%m.%Y",
        ):
            try:
                parsed = datetime.strptime(raw, fmt)
                return parsed.replace(tzinfo=YEKATERINBURG_TZ)
            except ValueError:
                continue
        return None

    return None


def normalize_iso_ekb(value: datetime | date | str | None) -> str | None:
    """Return canonical ISO-8601 string in Asia/Yekaterinburg (+05:00), or None."""
    dt = normalize_to_ekb(value)
    if dt is None:
        return None
    return dt.isoformat(timespec="seconds")


def sha256_text(text: str) -> str:
    """Return hex SHA-256 hash of normalized text."""
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()
