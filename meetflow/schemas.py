from typing import Any, Literal

from pydantic import BaseModel, Field


class ExtractedRequest(BaseModel):
    intent: Literal["schedule", "reschedule", "cancel", "other"]
    title: str
    requested_date: str | None = None
    requested_time: str | None = None
    source_timezone: str | None = None
    time_hint: Literal["morning", "afternoon", "evening"] | None = None
    duration_minutes: int | None = Field(default=None, ge=5, le=480)
    sender_email: str
    attendees: list[str] = Field(default_factory=list)
    conflicting_dates: bool = False
    suspicious: bool = False
    suspicious_reason: str | None = None
    asks_for_secrets: bool = False
    addressed_to_assistant: bool = False
    is_newsletter: bool = False
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    notes: str = ""


class Decision(BaseModel):
    action: Literal[
        "AUTO_BOOK",
        "ASK_CLARIFICATION",
        "SUGGEST_ALTERNATIVES",
        "NEED_APPROVAL",
        "IGNORE_AND_FLAG",
        "NO_ACTION",
    ]
    reason: str
    payload: dict[str, Any] = Field(default_factory=dict)
