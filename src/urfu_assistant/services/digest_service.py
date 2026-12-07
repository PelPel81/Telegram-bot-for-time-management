"""Formats 2-day summaries (/today & 08:00 morning digest) and instant push alerts."""

from __future__ import annotations

from datetime import datetime, timedelta
from html import escape

from urfu_assistant.db.models import EventRecord
from urfu_assistant.db.repository import Database
from urfu_assistant.utils.datetime_utils import normalize_to_ekb, now_ekb

CATEGORY_EMOJI: dict[str, str] = {
    "exam": "🎓",
    "proctoring": "📹",
    "homework": "📝",
    "lecture": "📚",
    "event": "📌",
}


class DigestService:
    """Builds HTML-formatted Telegram messages for the owner."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def build_two_day_digest(self, header: str = "📅 Сводка на ближайшие 2 дня (ЕКБ)") -> str:
        now = now_ekb()
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = day_start + timedelta(days=2) - timedelta(seconds=1)

        events = await self.db.get_events_between(day_start, day_end, include_undated=False)
        if not events:
            return f"<b>{escape(header)}</b>\n\nНа сегодня и завтра событий не найдено."

        today_date = now.date()
        tomorrow_date = (now + timedelta(days=1)).date()

        grouped: dict[str, list[EventRecord]] = {"Сегодня": [], "Завтра": []}
        for ev in events:
            dt = normalize_to_ekb(ev.start_time)
            if dt is None:
                continue
            if dt.date() == today_date:
                grouped["Сегодня"].append(ev)
            elif dt.date() == tomorrow_date:
                grouped["Завтра"].append(ev)

        lines = [f"<b>{escape(header)}</b>"]
        for label in ("Сегодня", "Завтра"):
            day_events = grouped[label]
            date_obj = today_date if label == "Сегодня" else tomorrow_date
            lines.append(f"\n<b>— {label} ({date_obj.strftime('%d.%m.%Y')}) —</b>")
            if not day_events:
                lines.append("Нет запланированных событий.")
                continue
            for ev in day_events:
                lines.append(self._format_event_line(ev))

        return "\n".join(lines)

    @staticmethod
    def _format_event_line(ev: EventRecord) -> str:
        emoji = CATEGORY_EMOJI.get(ev.category, "📌")
        start_dt = normalize_to_ekb(ev.start_time)
        end_dt = normalize_to_ekb(ev.end_time)

        time_str = start_dt.strftime("%H:%M") if isinstance(start_dt, datetime) else "--:--"
        if isinstance(end_dt, datetime):
            time_str = f"{time_str}–{end_dt.strftime('%H:%M')}"

        parts = [f"{emoji} <b>{time_str}</b> {escape(ev.title)}"]
        if ev.location:
            parts.append(f"<i>({escape(ev.location)})</i>")
        if ev.details and ev.category in ("exam", "proctoring", "homework"):
            snippet = ev.details[:180] + ("…" if len(ev.details) > 180 else "")
            parts.append(f"\n   ↳ {escape(snippet)}")
        return " ".join(parts)

    @staticmethod
    def format_instant_alert(ev: EventRecord, is_edit: bool = False) -> str:
        emoji = CATEGORY_EMOJI.get(ev.category, "🔔")
        prefix = "✏️ Обновлено важное событие" if is_edit else "🔔 Новое важное событие"
        dt = normalize_to_ekb(ev.start_time)
        when = dt.strftime("%d.%m.%Y %H:%M (ЕКБ)") if dt else "дата не указана"

        lines = [
            f"<b>{prefix}</b>",
            f"{emoji} <b>{escape(ev.title)}</b>",
            f"🕒 {when}",
            f"📂 Категория: <code>{escape(ev.category)}</code>",
            f"📡 Источник: {escape(ev.source)}",
        ]
        if ev.location:
            lines.append(f"📍 {escape(ev.location)}")
        if ev.details:
            lines.append(f"📝 {escape(ev.details[:600])}")
        return "\n".join(lines)
