"""Unified async entrypoint: SQLite + APScheduler + Telethon + aiogram 3.x."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.enums import ParseMode
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from urfu_assistant.auth.sso_manager import SSOManager
from urfu_assistant.bot.handlers import build_router
from urfu_assistant.bot.middlewares import OwnerOnlyMiddleware
from urfu_assistant.config import get_settings
from urfu_assistant.db.models import EventRecord
from urfu_assistant.db.repository import Database
from urfu_assistant.llm.llm_service import LLMService
from urfu_assistant.logging_setup import setup_logging
from urfu_assistant.parsers.ics_parser import ICSParser
from urfu_assistant.parsers.moodle_parser import MoodleParser
from urfu_assistant.parsers.openedu_parser import OpenEduParser
from urfu_assistant.parsers.telethon_watcher import TelethonWatcher
from urfu_assistant.services.digest_service import DigestService
from urfu_assistant.services.sync_service import SyncService
from urfu_assistant.utils.datetime_utils import get_yekaterinburg_tz

logger = logging.getLogger(__name__)


async def async_main() -> None:
    settings = get_settings()
    setup_logging(
        level=settings.log_level,
        secrets=[
            settings.bot_token.get_secret_value(),
            settings.llm_api_key.get_secret_value(),
            settings.urfu_password.get_secret_value(),
            settings.tg_api_hash_value or "",
        ],
    )
    tz = get_yekaterinburg_tz(settings.timezone)

    db = Database(settings.db_path)
    await db.connect()

    llm = LLMService(
        api_key=settings.llm_api_key.get_secret_value(),
        model=settings.llm_model,
        base_url=settings.llm_base_url,
    )
    sso_manager = SSOManager(
        login=settings.urfu_login,
        password=settings.urfu_password.get_secret_value(),
        state_path=settings.urfu_auth_state_path,
    )

    ics_parser = ICSParser(
        db=db,
        ics_url=settings.ics_url,
        ics_file_path=settings.ics_file_path,
        horizon_days=settings.ics_horizon_days,
    )
    openedu_parser = OpenEduParser(db=db, sso_manager=sso_manager)
    moodle_parser = MoodleParser(
        db=db,
        sso_manager=sso_manager,
        llm=llm,
        elearn_course_ids=settings.elearn_course_ids,
    )

    sync_service = SyncService(
        ics_parser=ics_parser,
        openedu_parser=openedu_parser,
        moodle_parser=moodle_parser,
    )
    digest_service = DigestService(db=db)

    bot = Bot(token=settings.bot_token.get_secret_value())
    dp = Dispatcher()
    dp.update.outer_middleware(OwnerOnlyMiddleware(settings.allowed_user_id))
    dp.include_router(
        build_router(
            db=db,
            llm=llm,
            sync_service=sync_service,
            digest_service=digest_service,
        )
    )

    async def notify_owner_event(event: EventRecord, is_edit: bool) -> None:
        text = digest_service.format_instant_alert(event, is_edit=is_edit)
        try:
            await bot.send_message(
                chat_id=settings.allowed_user_id,
                text=text,
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            logger.exception("Failed to send instant push notification to owner")

    async def send_morning_digest() -> None:
        text = await digest_service.build_two_day_digest(header="☀️ Утренняя сводка на 2 дня (ЕКБ)")
        try:
            await bot.send_message(
                chat_id=settings.allowed_user_id,
                text=text,
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            logger.exception("Failed to send morning digest to owner")

    scheduler = AsyncIOScheduler(timezone=tz)
    scheduler.add_job(
        sync_service.sync_all,
        trigger=IntervalTrigger(hours=settings.sync_interval_hours, timezone=tz),
        id="periodic_portal_sync",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        send_morning_digest,
        trigger=CronTrigger(
            hour=settings.morning_digest_hour,
            minute=settings.morning_digest_minute,
            timezone=tz,
        ),
        id="morning_digest",
        max_instances=1,
        coalesce=True,
    )

    telethon_watcher: TelethonWatcher | None = None
    if settings.has_telethon_config and settings.tg_api_id and settings.tg_api_hash_value:
        telethon_watcher = TelethonWatcher(
            api_id=settings.tg_api_id,
            api_hash=settings.tg_api_hash_value,
            session_name=settings.tg_session_name,
            target_chats=settings.tg_target_chats,
            db=db,
            llm=llm,
            notify_callback=notify_owner_event,
            backfill_limit=settings.tg_backfill_limit,
        )

    scheduler.start()
    if telethon_watcher is not None:
        await telethon_watcher.start()

    try:
        logger.info("Starting aiogram long polling (owner_id=%d)...", settings.allowed_user_id)
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        logger.info("Shutting down UrFU Study Assistant...")
        scheduler.shutdown(wait=False)
        if telethon_watcher is not None:
            await telethon_watcher.stop()
        await llm.close()
        await bot.session.close()
        await db.close()


def run() -> None:
    asyncio.run(async_main())


if __name__ == "__main__":
    run()
