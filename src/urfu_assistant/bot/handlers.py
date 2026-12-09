"""aiogram 3.x command, media ingestion (photos/documents), and free-text Q&A handlers."""

from __future__ import annotations

import io
import logging

from aiogram import F, Router
from aiogram.enums import ChatAction, ParseMode
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import Message

from urfu_assistant.db.models import EventRecord, MaterialRecord
from urfu_assistant.db.repository import Database
from urfu_assistant.llm.llm_service import LLMService
from urfu_assistant.parsers.doc_extractor import detect_extension, extract_document_text
from urfu_assistant.services.digest_service import DigestService
from urfu_assistant.services.sync_service import SyncService
from urfu_assistant.utils.datetime_utils import now_ekb, sha256_text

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
            "Основные команды:\n"
            "• /today — сводка расписания и дедлайнов на 2 дня\n"
            "• /sync — принудительная синхронизация всех источников\n\n"
            "Личные записи и материалы:\n"
            "• /note <текст> (или ответ на сообщение) — сохранить заметку в память\n"
            "• /notes — список активных заметок\n"
            "• /delnote <ID> — удалить заметку\n"
            "• Отправь фото (с подписью или без) — распознаю темы/текст через нейросеть и сохраню в базу\n"
            "• Отправь файл (.pdf, .docx, .doc, .pptx, .txt, .md) — сохраню в базу знаний\n\n"
            "Управление семестрами и контекстом:\n"
            "• /materials — список всех документов в базе и их статус\n"
            "• /archive <ID или название курса> — скрыть из контекста (хэш сохраняется)\n"
            "• /unarchive <ID или название курса> — вернуть из архива\n"
            "• /cleanup — убрать старые объявления без даты из контекста"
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

    # ------------------------------------------------------------------
    # Personal Notes
    # ------------------------------------------------------------------
    @router.message(Command("note"))
    async def cmd_note(message: Message, command: CommandObject | None = None) -> None:
        note_text = (command.args or "").strip() if command else ""
        if not note_text and message.reply_to_message:
            note_text = (
                message.reply_to_message.text
                or message.reply_to_message.caption
                or ""
            ).strip()

        if not note_text:
            await message.answer(
                "Укажи текст заметки после команды, например:\n"
                "<code>/note Консультация по матану в пятницу в 14:00, ауд. 405</code>\n"
                "Или ответь командой <code>/note</code> на пересланное сообщение.",
                parse_mode=ParseMode.HTML,
            )
            return

        note_id = await db.add_note(note_text)
        await message.answer(f"📝 Заметка #{note_id} сохранена в память и будет учитываться при ответах.")

    @router.message(Command("notes"))
    async def cmd_notes(message: Message) -> None:
        notes = await db.get_active_notes(limit=50)
        if not notes:
            await message.answer("Активных личных заметок пока нет. Добавить: /note <текст>")
            return

        lines = ["📌 Активные личные заметки:\n"]
        for n in notes:
            lines.append(f"• [#{n['id']}] {n['content']}")
        lines.append("\nУдалить заметку: /delnote <ID>")
        text = "\n".join(lines)
        for idx in range(0, len(text), 4000):
            await message.answer(text[idx : idx + 4000])

    @router.message(Command("delnote"))
    async def cmd_delnote(message: Message, command: CommandObject | None = None) -> None:
        arg = (command.args or "").strip() if command else ""
        if not arg.isdigit():
            await message.answer("Укажи числовой ID заметки, например: /delnote 1")
            return

        deleted = await db.delete_note(int(arg))
        if deleted:
            await message.answer(f"🗑 Заметка #{arg} удалена из активной памяти.")
        else:
            await message.answer(f"Заметка #{arg} не найдена или уже удалена.")

    # ------------------------------------------------------------------
    # Materials & Semester Archiving
    # ------------------------------------------------------------------
    @router.message(Command("materials"))
    async def cmd_materials(message: Message) -> None:
        items = await db.list_materials()
        if not items:
            await message.answer("В базе пока нет загруженных документов.")
            return

        lines = ["📚 Материалы в базе знаний:\n"]
        for item in items:
            status = "📦 архив" if item["is_archived"] else "✅ активен"
            lines.append(
                f"• [ID {item['id']}] {item['course_name']} — {item['title']} "
                f"({item['chars']} симв.) [{status}]"
            )
        lines.append("\nСкрыть курс или документ: /archive <ID или часть названия>")
        text = "\n".join(lines)
        for idx in range(0, len(text), 4000):
            await message.answer(text[idx : idx + 4000])

    @router.message(Command("archive"))
    async def cmd_archive(message: Message, command: CommandObject | None = None) -> None:
        target = (command.args or "").strip() if command else ""
        if not target:
            await message.answer(
                "Укажи ID документа или часть названия курса для архивации, например:\n"
                "/archive Математический анализ\n"
                "/archive 5"
            )
            return

        mat_count, ev_count = await db.set_archive_status(target, archived=True)
        await message.answer(
            f"📦 В архив перенесено: документов — {mat_count}, событий — {ev_count}.\n"
            "Они больше не занимают контекстное окно, но повторно скачиваться с elearn не будут."
        )

    @router.message(Command("unarchive"))
    async def cmd_unarchive(message: Message, command: CommandObject | None = None) -> None:
        target = (command.args or "").strip() if command else ""
        if not target:
            await message.answer("Укажи ID документа или часть названия курса, например: /unarchive 5")
            return

        mat_count, ev_count = await db.set_archive_status(target, archived=False)
        await message.answer(f"✅ Восстановлено из архива: документов — {mat_count}, событий — {ev_count}.")

    @router.message(Command("cleanup"))
    async def cmd_cleanup(message: Message) -> None:
        count = await db.archive_undated_events()
        await message.answer(f"🧹 В архив убрано бессрочных объявлений без даты: {count}.")

    # ------------------------------------------------------------------
    # Photo & Document Ingestion
    # ------------------------------------------------------------------
    @router.message(F.photo)
    async def handle_photo(message: Message) -> None:
        if message.bot is None or not message.photo:
            return

        status_msg = await message.answer("🖼 Распознаю текст и темы с фотографии через нейросеть...")
        await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)

        photo = message.photo[-1]
        buf = io.BytesIO()
        await message.bot.download(photo, destination=buf)
        image_bytes = buf.getvalue()

        caption = (message.caption or "").strip()
        try:
            extracted_text = await llm.extract_text_from_image(
                image_bytes,
                mime_type="image/jpeg",
                caption=caption,
            )
        except RuntimeError as exc:
            await status_msg.edit_text(f"⚠️ {exc}")
            return
        except Exception:
            logger.exception("Photo OCR failed")
            await status_msg.edit_text("⚠️ Не удалось распознать изображение. Попробуй ещё раз позже.")
            return

        if not extracted_text:
            await status_msg.edit_text("⚠️ На фотографии не удалось распознать текст.")
            return

        content_hash = sha256_text(f"photo:{photo.file_unique_id}:{extracted_text[:200]}")
        now_tag = now_ekb().strftime("%d.%m.%Y %H:%M")
        course_name = caption if caption else "Личные материалы"
        title = f"Фото ({now_tag})" if not caption else f"Фото: {caption[:60]}"

        mat = MaterialRecord(
            external_id=f"user_photo:{photo.file_unique_id}",
            course_name=course_name,
            title=title,
            source_url="",
            content_text=extracted_text,
            content_hash=content_hash,
        )
        await db.upsert_material(mat)
        await db.mark_hash_processed(content_hash, source="telegram_photo")

        events = await llm.extract_events(extracted_text, source_hint=f"photo:{course_name}")
        for idx, item in enumerate(events):
            ev = EventRecord(
                external_id=f"user_photo:{photo.file_unique_id}:{idx}",
                title=item.title,
                category=item.category,
                start_time=item.start_time,
                end_time=item.end_time,
                location=item.location,
                source="photo",
                details=item.details,
            )
            await db.upsert_event(ev)

        preview = extracted_text if len(extracted_text) <= 3200 else extracted_text[:3200] + "\n..."
        ev_note = f"\n📅 Извлечено событий/дат: {len(events)}" if events else ""
        await status_msg.edit_text(
            f"✅ Фото распознано и сохранено в базу ({course_name}).{ev_note}\n\n"
            f"Распознанный текст:\n{preview}"
        )

    @router.message(F.document)
    async def handle_document(message: Message) -> None:
        if message.bot is None or message.document is None:
            return

        doc = message.document
        filename = doc.file_name or "document"
        ext = detect_extension(filename, doc.mime_type)
        if not ext:
            await message.answer(
                "⚠️ Формат не поддерживается. Отправь файл .pdf, .docx, .doc, .pptx, .txt или .md."
            )
            return

        status_msg = await message.answer(f"📄 Читаю файл {filename}...")
        buf = io.BytesIO()
        await message.bot.download(doc, destination=buf)
        file_bytes = buf.getvalue()

        extracted_text = await extract_document_text(
            file_bytes,
            filename=filename,
            content_type=doc.mime_type,
        )
        if not extracted_text.strip():
            await status_msg.edit_text(f"⚠️ Не удалось извлечь текст из файла {filename}.")
            return

        caption = (message.caption or "").strip()
        course_name = caption if caption else "Личные материалы"
        content_hash = sha256_text(f"user_doc:{doc.file_unique_id}:{len(file_bytes)}")

        mat = MaterialRecord(
            external_id=f"user_doc:{doc.file_unique_id}",
            course_name=course_name,
            title=filename,
            source_url="",
            content_text=extracted_text,
            content_hash=content_hash,
        )
        await db.upsert_material(mat)
        await db.mark_hash_processed(content_hash, source="telegram_doc")

        await status_msg.edit_text(
            f"✅ Файл «{filename}» сохранён в базу знаний (раздел: {course_name}, {len(extracted_text)} симв.)."
        )

    # ------------------------------------------------------------------
    # Free-text Q&A
    # ------------------------------------------------------------------
    @router.message(F.text)
    async def handle_question(message: Message) -> None:
        question = (message.text or "").strip()
        if not question:
            return

        if message.bot is not None:
            await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)

        events = await db.get_upcoming_events(days=45, limit=120)
        materials = await db.search_materials(question, limit=6, max_chars_per_doc=15000)
        notes = await db.get_active_notes(limit=50)
        answer = await llm.answer_question(
            question,
            events=events,
            materials=materials,
            notes=notes,
        )

        for idx in range(0, len(answer), 4000):
            await message.answer(answer[idx : idx + 4000])

    return router