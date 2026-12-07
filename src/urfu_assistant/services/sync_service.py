"""Coordinates periodic and on-demand (/sync) parsing across all data sources."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

from urfu_assistant.parsers.ics_parser import ICSParser
from urfu_assistant.parsers.moodle_parser import MoodleParser
from urfu_assistant.parsers.openedu_parser import OpenEduParser

logger = logging.getLogger(__name__)


@dataclass
class SyncReport:
    ics_events: int = 0
    openedu_events: int = 0
    elearn_materials: int = 0
    exam_events: int = 0
    errors: list[str] = field(default_factory=list)

    def format_text(self) -> str:
        lines = [
            "✅ Синхронизация завершена:",
            f"• Расписание (.ics): {self.ics_events}",
            f"• OpenEdu дедлайны: {self.openedu_events}",
            f"• elearn материалы: {self.elearn_materials}",
            f"• exam1/exam2 события: {self.exam_events}",
        ]
        if self.errors:
            lines.append("\n⚠️ Ошибки:")
            for err in self.errors:
                lines.append(f"• {err}")
        return "\n".join(lines)


class SyncService:
    """Runs ICS, OpenEdu, and Moodle parsers with per-source error isolation."""

    def __init__(
        self,
        ics_parser: ICSParser,
        openedu_parser: OpenEduParser,
        moodle_parser: MoodleParser,
    ) -> None:
        self.ics_parser = ics_parser
        self.openedu_parser = openedu_parser
        self.moodle_parser = moodle_parser
        self._lock = asyncio.Lock()

    async def sync_all(self) -> SyncReport:
        if self._lock.locked():
            logger.info("Sync already in progress; waiting for current run to finish...")

        async with self._lock:
            report = SyncReport()
            logger.info("Starting full sync across ICS, OpenEdu, and Moodle...")

            try:
                report.ics_events = await self.ics_parser.sync()
            except Exception as exc:
                logger.exception("ICS sync failed")
                report.errors.append(f"ICS: {exc}")

            try:
                report.openedu_events = await self.openedu_parser.sync()
            except Exception as exc:
                logger.exception("OpenEdu sync failed")
                report.errors.append(f"OpenEdu: {exc}")

            try:
                moodle_stats = await self.moodle_parser.sync_all()
                report.elearn_materials = moodle_stats.get("elearn_materials", 0)
                report.exam_events = moodle_stats.get("exam_events", 0)
            except Exception as exc:
                logger.exception("Moodle sync failed")
                report.errors.append(f"Moodle: {exc}")

            logger.info("Full sync finished: %s", report)
            return report
