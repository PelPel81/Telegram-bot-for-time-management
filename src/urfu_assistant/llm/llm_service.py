"""Nano-GPT (OpenAI-compatible) LLM service for Structured Output event extraction and Q&A."""

from __future__ import annotations

import logging
import re

from openai import AsyncOpenAI, BadRequestError

from urfu_assistant.db.models import (
    EventRecord,
    ExtractedEvent,
    ExtractedEventsResponse,
    MaterialRecord,
)
from urfu_assistant.utils.datetime_utils import normalize_iso_ekb, now_ekb

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.nano-gpt.com/api/v1"
DEFAULT_MODEL = "z-ai/glm-5.3-flash"

EXTRACTION_SYSTEM_PROMPT = """Ты — ассистент студента УрФУ.
Извлекай ТОЛЬКО значимые учебные события из переданного текста (экзамены, зачеты, прокторинг, дедлайны ДЗ/лаб, переносы пар, смены аудиторий, важные объявления).
Полностью игнорируй флуд, болтовню, мемы и нерелевантные сообщения.
Если значимых событий нет — верни пустой массив events.

Правила:
- Все даты и время строго в часовом поясе Asia/Yekaterinburg (+05:00), ISO-8601 (например: 2026-05-15T10:15:00+05:00).
- Используй текущую дату из контекста для относительных дат ("завтра", "в пятницу").
- Категория строго одна из: exam, proctoring, homework, lecture, event.
- Если во входном тексте есть метки [MSG_ID=...], укажи соответствующий source_message_id.
- Верни строго валидный JSON-объект вида {"events": [...]}.
"""

QA_SYSTEM_PROMPT = """Ты — персональный учебный ассистент студента УрФУ.
Отвечай кратко, точно и по делу на русском языке, опираясь ТОЛЬКО на предоставленный контекст из базы данных (расписание, экзамены, дедлайны, тексты лекций и экзаменационных материалов elearn).
Если нужной информации нет в контексте — честно скажи об этом, не выдумывай даты и билеты.
Всегда указывай время в часовом поясе Екатеринбурга (ЕКБ, UTC+5) и источник данных.
"""


def _strip_json_fences(raw: str) -> str:
    text = raw.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, flags=re.DOTALL | re.IGNORECASE)
    return match.group(1).strip() if match else text


class LLMService:
    """Async OpenAI-compatible client configured for Nano-GPT (`z-ai/glm-5.3-flash`)."""

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_BASE_URL,
    ) -> None:
        self.base_url = base_url
        self.model = model
        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=60.0,
        )

    async def close(self) -> None:
        await self._client.close()

    async def extract_events(self, raw_text: str, source_hint: str) -> list[ExtractedEvent]:
        """Extract structured events via Structured Outputs with json_object fallback."""
        cleaned = raw_text.strip()
        if not cleaned:
            return []

        now_str = now_ekb().isoformat(timespec="seconds")
        prompt = (
            f"Текущая дата и время (Asia/Yekaterinburg): {now_str}\n"
            f"Источник: {source_hint}\n\n"
            f"Текст для анализа:\n{cleaned[:40000]}"
        )

        parsed = await self._call_structured_extraction(prompt, source_hint)
        if parsed is None:
            return []

        return [
            item.model_copy(
                update={
                    "start_time": normalize_iso_ekb(item.start_time),
                    "end_time": normalize_iso_ekb(item.end_time),
                }
            )
            for item in parsed.events
        ]


    async def _call_structured_extraction(
        self,
        prompt: str,
        source_hint: str,
    ) -> ExtractedEventsResponse | None:
        messages = [
            {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ]

        try:
            completion = await self._client.beta.chat.completions.parse(
                model=self.model,
                messages=messages,
                response_format=ExtractedEventsResponse,
                temperature=0.1,
            )
            parsed = completion.choices[0].message.parsed
            if parsed is not None:
                return parsed
        except BadRequestError:
            logger.info("Model %s rejected strict json_schema; falling back to json_object.", self.model)
        except Exception:
            logger.warning("Structured parse failed for %s; trying json_object fallback.", source_hint, exc_info=True)

        try:
            completion = await self._client.chat.completions.create(
                model=self.model,
                messages=messages,
                response_format={"type": "json_object"},
                temperature=0.1,
            )
            content = completion.choices[0].message.content or ""
            if not content.strip():
                return ExtractedEventsResponse()
            return ExtractedEventsResponse.model_validate_json(_strip_json_fences(content))
        except Exception:
            logger.exception("LLM extract_events failed for source=%s", source_hint)
            return None

    async def answer_question(
        self,
        question: str,
        events: list[EventRecord],
        materials: list[MaterialRecord],
    ) -> str:
        """Answer a free-text user question grounded in SQLite events and elearn materials."""
        now_str = now_ekb().isoformat(timespec="seconds")
        events_block = "\n".join(
            f"- [{ev.category}] {ev.title} ({ev.start_time or 'дата не указана'}"
            f"{f' — {ev.end_time}' if ev.end_time else ''})"
            f"{f' | Место: {ev.location}' if ev.location else ''}"
            f"{f' | Детали: {ev.details}' if ev.details else ''} [источник: {ev.source}]"
            for ev in events
        ) or "Нет актуальных событий."

        materials_block = "\n\n".join(
            f"### Курс: {m.course_name} | Документ: {m.title}\n{m.content_text}"
            for m in materials
        ) or "Нет загруженных учебных материалов."

        prompt = (
            f"Текущее время (ЕКБ, +05:00): {now_str}\n\n"
            f"=== КАЛЕНДАРЬ И СОБЫТИЯ ===\n{events_block}\n\n"
            f"=== УЧЕБНЫЕ МАТЕРИАЛЫ (ELEARN) ===\n{materials_block}\n\n"
            f"=== ВОПРОС СТУДЕНТА ===\n{question}"
        )

        try:
            completion = await self._client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": QA_SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.2,
            )
            answer = (completion.choices[0].message.content or "").strip()
            return answer or "Не удалось сформировать ответ. Попробуй переформулировать вопрос."
        except Exception:
            logger.exception("LLM answer_question failed")
            return "Произошла ошибка при обращении к Nano-GPT API. Попробуй чуть позже."
