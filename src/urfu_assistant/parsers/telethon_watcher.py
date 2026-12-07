"""Telethon MTProto watcher for private study chats and channels.

Stage 1 (one-time backfill):
  Fetches the last 40-50 messages per target chat, concatenates them into one batch per chat,
  runs them through Gemini Structured Outputs, upserts events, and sets `tg_backfill_done = 1`.

Stage 2 (passive mode):
  Listens only to incoming `events.NewMessage` and `events.MessageEdited` updates without
  polling Telegram API. Sends an instant push notification to ALLOWED_USER_ID whenever an
  exam, proctoring, or homework event is detected or updated.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from telethon import TelegramClient, events

from urfu_assistant.db.models import IMPORTANT_CATEGORIES, EventRecord
from urfu_assistant.db.repository import Database
from urfu_assistant.llm.llm_service import LLMService
from urfu_assistant.utils.datetime_utils import normalize_iso_ekb, sha256_text

logger = logging.getLogger(__name__)

NotifyCallback = Callable[[EventRecord, bool], Awaitable[None]]


class TelethonWatcher:
    """Manages Telethon lifecycle, one-time backfill, and passive event listeners."""

    def __init__(
        self,
        api_id: int,
        api_hash: str,
        session_name: str,
        target_chats: list[int | str],
        db: Database,
        llm: LLMService,
        notify_callback: NotifyCallback,
        backfill_limit: int = 45,
    ) -> None:
        self.client = TelegramClient(session_name, api_id, api_hash)
        self.target_chats = target_chats
        self.db = db
        self.llm = llm
        self.notify_callback = notify_callback
        self.backfill_limit = backfill_limit
        self._started = False

    async def start(self) -> None:
        """Connect Telethon (requires pre-authorized .session file), run backfill if needed."""
        await self.client.connect()
        if not await self.client.is_user_authorized():
            logger.error(
                "Telethon session is not authorized! Run `python scripts/auth_telethon.py` over SSH first."
            )
            await self.client.disconnect()
            return

        self._started = True
        logger.info("Telethon userbot connected; monitoring %d chats.", len(self.target_chats))

        backfill_done = await self.db.get_state("tg_backfill_done", "0")
        if backfill_done != "1":
            await self._run_one_time_backfill()

        self._register_handlers()

    async def stop(self) -> None:
        if self._started:
            await self.client.disconnect()
            self._started = False
            logger.info("Telethon userbot disconnected.")

    async def _run_one_time_backfill(self) -> None:
        logger.info("Running one-time Telethon backfill (limit=%d msgs/chat)...", self.backfill_limit)
        total_events = 0

        for chat in self.target_chats:
            try:
                entity = await self.client.get_entity(chat)
                chat_id = getattr(entity, "id", chat)
                chat_title = getattr(entity, "title", None) or getattr(entity, "username", None) or str(chat)

                lines: list[str] = []
                async for msg in self.client.iter_messages(entity, limit=self.backfill_limit):
                    text = (msg.raw_text or "").strip()
                    if not text:
                        continue
                    dt_iso = normalize_iso_ekb(msg.date) or ""
                    lines.append(f"[MSG_ID={msg.id}] ({dt_iso}): {text}")

                if not lines:
                    continue

                lines.reverse()  # Chronological order
                batch_text = "\n\n".join(lines)
                batch_hash = sha256_text(f"backfill:{chat_id}:{batch_text}")
                if await self.db.is_hash_processed(batch_hash):
                    continue

                extracted = await self.llm.extract_events(
                    batch_text,
                    source_hint=f"telegram:{chat_title}",
                )
                for idx, item in enumerate(extracted):
                    msg_ref = item.source_message_id or f"batch{idx}"
                    ev = EventRecord(
                        external_id=f"tg:{chat_id}:{msg_ref}:{idx}",
                        title=item.title,
                        category=item.category,
                        start_time=item.start_time,
                        end_time=item.end_time,
                        location=item.location,
                        source=f"tg:{chat_title}",
                        details=item.details,
                    )
                    await self.db.upsert_event(ev)
                    total_events += 1

                await self.db.mark_hash_processed(batch_hash, source=f"tg_backfill:{chat_id}")
            except Exception:
                logger.exception("Telethon backfill failed for chat %s", chat)

        await self.db.set_state("tg_backfill_done", "1")
        logger.info("One-time Telethon backfill completed; saved %d events.", total_events)

    def _register_handlers(self) -> None:
        @self.client.on(events.NewMessage(chats=self.target_chats))
        async def _on_new_message(event: events.NewMessage.Event) -> None:
            await self._handle_message(event, is_edit=False)

        @self.client.on(events.MessageEdited(chats=self.target_chats))
        async def _on_message_edited(event: events.MessageEdited.Event) -> None:
            await self._handle_message(event, is_edit=True)

        logger.info("Telethon passive listeners (NewMessage & MessageEdited) registered.")

    async def _handle_message(self, event: events.NewMessage.Event, is_edit: bool) -> None:
        text = (event.raw_text or "").strip()
        if not text:
            return

        chat_id = event.chat_id
        msg_id = event.id
        msg_hash = sha256_text(f"tg:{chat_id}:{msg_id}:{text}")
        if await self.db.is_hash_processed(msg_hash):
            return

        chat = await event.get_chat()
        chat_title = getattr(chat, "title", None) or getattr(chat, "username", None) or str(chat_id)
        dt_iso = normalize_iso_ekb(event.date) or ""
        formatted = f"[MSG_ID={msg_id}] ({dt_iso}): {text}"

        extracted = await self.llm.extract_events(
            formatted,
            source_hint=f"telegram:{chat_title}",
        )
        prefix = f"tg:{chat_id}:{msg_id}:"
        kept_ids: set[str] = set()

        for idx, item in enumerate(extracted):
            ext_id = f"{prefix}{idx}"
            kept_ids.add(ext_id)
            record = EventRecord(
                external_id=ext_id,
                title=item.title,
                category=item.category,
                start_time=item.start_time,
                end_time=item.end_time,
                location=item.location,
                source=f"tg:{chat_title}",
                details=item.details,
            )
            _, changed = await self.db.upsert_event(record)
            if changed and record.category in IMPORTANT_CATEGORIES:
                await self.notify_callback(record, is_edit)

        if is_edit:
            await self.db.delete_events_by_prefix(prefix, keep_external_ids=kept_ids)

        await self.db.mark_hash_processed(msg_hash, source=f"tg:{chat_id}")
