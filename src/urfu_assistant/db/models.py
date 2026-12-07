"""Pydantic data models for database records and LLM Structured Outputs."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

EventCategory = Literal["exam", "proctoring", "homework", "lecture", "event"]

IMPORTANT_CATEGORIES: frozenset[str] = frozenset({"exam", "proctoring", "homework"})


class EventRecord(BaseModel):
    """Canonical study event stored in the `events` table."""

    external_id: str
    title: str
    category: EventCategory = "event"
    start_time: str | None = None
    end_time: str | None = None
    location: str = ""
    source: str
    details: str = ""


class MaterialRecord(BaseModel):
    """Extracted text from elearn documents/presentations stored in `materials`."""

    external_id: str
    course_name: str
    title: str
    source_url: str = ""
    content_text: str
    content_hash: str


class ExtractedEvent(BaseModel):
    """Single event returned by Gemini Structured Outputs."""

    title: str = Field(description="Краткое и понятное название события, пары, экзамена или ДЗ")
    category: EventCategory = Field(
        description="Строго одно из значений: exam, proctoring, homework, lecture, event"
    )
    start_time: str | None = Field(
        default=None,
        description="Дата и время начала в ISO-8601 с часовым поясом +05:00 (например, 2026-05-15T10:15:00+05:00) или null, если не указано",
    )
    end_time: str | None = Field(
        default=None,
        description="Дата и время окончания в ISO-8601 с часовым поясом +05:00 или null",
    )
    location: str = Field(
        default="",
        description="Аудитория, корпус, ссылка на встречу/портал или пустая строка",
    )
    details: str = Field(
        default="",
        description="Важные детали: преподаватель, формат сдачи, требования, перенос, ссылки",
    )
    source_message_id: str | None = Field(
        default=None,
        description="ID исходного сообщения из батча (если передан во входном тексте), иначе null",
    )


class ExtractedEventsResponse(BaseModel):
    """Root response schema for Gemini Structured Outputs."""

    events: list[ExtractedEvent] = Field(
        default_factory=list,
        description="Список значимых учебных событий. Пустой список, если в тексте только флуд.",
    )
