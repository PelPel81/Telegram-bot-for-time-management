"""aiogram 3.x command and free-text Q&A handlers."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.enums import ChatAction, ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from urfu_assistant.db.repository import Database
from urfu_assistant.llm.llm_service import LLMService
from urfu_assistant.services.digest_service import DigestService
from urfu_assistant.services.sync_service import SyncService

logger = logging.getLogger(__name__)


def build_router(
    db: Database,
    llm: LLMService,
    sync_service: SyncService,
    digest_service: DigestService,
) -> Router:
    router = Router(name="urfu_owner_router")

    @router.message(CommandStart())
    async def cmd_start(message: Message) -> None:
        await message.answer(
            "👋 Привет! Я твой приватный учебный ассистент УрФУ.\n\n"
            "Доступные команды:\n"
            "• /today — сводка расписания и дедлайнов на 2 дня\n"
            "• /sync — принудительная синхронизация всех источников\n"
            "• Любой текстовый вопрос — поиск по расписанию, экзаменам и материалам elearn."
        )

    @router.message(Command("today"))
    async def cmd_today(message: Message) -> None:
        text = await digest_service.build_two_day_digest()
        await message.answer(text, parse_mode=ParseMode.HTML)

    @router.message(Command("sync"))
    async def cmd_sync(message: Message) -> None:
        status_msg = await message.answer("🔄 Запускаю синхронизацию всех источников...")
        report = await sync_service.sync_all()
        await status_msg.edit_text(report.format_text())

    @router.message(F.text)
    async def handle_question(message: Message) -> None:
        question = (message.text or "").strip()
        if not question:
            return

        if message.bot is not None:
            await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)

        events = await db.get_upcoming_events(days=45, limit=120)
        materials = await db.search_materials(question, limit=5, max_chars_per_doc=3500)
        answer = await llm.answer_question(question, events=events, materials=materials)

        # Telegram message size limit is 4096 chars
        for idx in range(0, len(answer), 4000):
            await message.answer(answer[idx : idx + 4000])

    return router
