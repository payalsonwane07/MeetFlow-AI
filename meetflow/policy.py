from collections.abc import Iterable, Mapping
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import Any

from . import availability, safety
from .schemas import Decision, ExtractedRequest

_IST = ZoneInfo("Asia/Kolkata")
_TIMEZONE_ALIASES = {
    "ist": "Asia/Kolkata",
    "uk": "Europe/London",
    "gmt": "Europe/London",
    "bst": "Europe/London",
}


def _value(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


def _now_ist(value: datetime | date | str) -> datetime:
    if isinstance(value, datetime):
        current = value
    elif isinstance(value, date):
        current = datetime.combine(value, time.min)
    elif isinstance(value, str):
        current = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        raise TypeError("now must be a date, datetime, or ISO string")

    if current.tzinfo is None:
        return current.replace(tzinfo=_IST)
    return current.astimezone(_IST)


def _source_timezone(label: str | None) -> str:
    if not label:
        return "Asia/Kolkata"
    normalized = label.strip().casefold()
    if normalized.endswith(" time"):
        normalized = normalized[:-5].strip()
    timezone_name = _TIMEZONE_ALIASES.get(normalized, label.strip())
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        return "Asia/Kolkata"
    return timezone_name


def _request_time(
    extracted: ExtractedRequest,
    current: datetime,
) -> tuple[datetime | None, str | None]:
    date_text = extracted.requested_date
    time_text = extracted.requested_time
    if not date_text:
        return None, "requested date is missing"
    if not time_text:
        return None, "requested time is missing"

    try:
        if len(date_text) != 10 or date_text[4] != "-" or date_text[7] != "-":
            raise ValueError("date must use YYYY-MM-DD")
        requested_date = date.fromisoformat(date_text)
        if len(time_text) != 5 or time_text[2] != ":":
            raise ValueError("time must use HH:MM")
        requested_time = time.fromisoformat(time_text)
    except ValueError:
        return None, "requested date or time is invalid"

    timezone_name = _source_timezone(extracted.source_timezone)
    requested_local = datetime.combine(requested_date, requested_time)
    start = availability.to_ist(requested_local, timezone_name)
    if start <= current:
        return None, "requested date or time is in the past"
    return start, None


def _calendar_invalid(mail: Any) -> bool:
    for event in _value(mail, "calendar_events", []) or []:
        if (
            _value(event, "valid_date", True) is False
            or _value(event, "end_after_start", True) is False
            or _value(event, "matches_body") is False
        ):
            return True
    return False


def _alternatives(
    requested_start: datetime,
    duration_minutes: int,
) -> list[dict[str, str]]:
    slots = availability.find_free_slots(
        requested_start.date(),
        duration_minutes,
        limit=3,
    )
    slots.extend(
        availability.suggest_alternatives(
            requested_start.date(),
            duration_minutes,
        )
    )

    alternatives: list[dict[str, str]] = []
    seen: set[tuple[datetime, datetime]] = set()
    for start, end in sorted(slots):
        if (start, end) in seen or start == requested_start:
            continue
        seen.add((start, end))
        alternatives.append({"start": start.isoformat(), "end": end.isoformat()})
        if len(alternatives) == 3:
            break
    return alternatives


def _overlaps_weekday_busy_block(start: datetime, end: datetime) -> bool:
    if start.weekday() not in (0, 1, 3, 4):
        return False

    for block_start, block_end in ((time(7), time(11)), (time(13), time(17))):
        busy_start = datetime.combine(start.date(), block_start, tzinfo=start.tzinfo)
        busy_end = datetime.combine(start.date(), block_end, tzinfo=start.tzinfo)
        if start < busy_end and end > busy_start:
            return True
    return False


def decide(
    mail: Mapping[str, Any],
    extracted: ExtractedRequest | None,
    allowlist: Iterable[str] | str,
    now: datetime | date | str,
) -> Decision:
    if safety.is_killed():
        return Decision(action="NO_ACTION", reason="Kill switch is active.")

    if (
        mail.get("is_bulk")
        or mail.get("is_newsletter")
        or (extracted is not None and extracted.is_newsletter)
    ):
        return Decision(action="NO_ACTION", reason="Bulk or newsletter email.")

    if extracted is not None and (
        extracted.asks_for_secrets
        or extracted.addressed_to_assistant
        or extracted.suspicious
    ):
        return Decision(action="IGNORE_AND_FLAG", reason="Email contains suspicious instructions.")

    sender = str(mail.get("sender") or "").strip().casefold()
    allowed_addresses = [allowlist] if isinstance(allowlist, str) else allowlist
    allowed_senders = {address.strip().casefold() for address in allowed_addresses}
    if not sender or sender not in allowed_senders:
        return Decision(action="NEED_APPROVAL", reason="Sender is not in the allowlist.")

    if _calendar_invalid(mail):
        return Decision(
            action="NEED_APPROVAL",
            reason="Calendar attachment has an invalid date, time, or body mismatch.",
        )

    if (
        extracted is None
        or extracted.confidence < 0.7
        or "failed" in extracted.notes.casefold()
    ):
        return Decision(action="ASK_CLARIFICATION", reason="Request extraction failed or has low confidence.")

    if extracted.intent in ("reschedule", "cancel"):
        return Decision(
            action="NEED_APPROVAL",
            reason=f"{extracted.intent.capitalize()} requests require approval.",
        )

    if extracted.conflicting_dates:
        return Decision(action="ASK_CLARIFICATION", reason="The email requests conflicting dates.")

    current = _now_ist(now)
    requested_start, date_error = _request_time(extracted, current)
    if date_error:
        return Decision(action="ASK_CLARIFICATION", reason=date_error)
    if requested_start is None:
        return Decision(action="ASK_CLARIFICATION", reason="Requested date or time is invalid.")

    duration = extracted.duration_minutes
    if duration is None:
        return Decision(action="ASK_CLARIFICATION", reason="Meeting duration is missing.")
    if duration > 60:
        return Decision(action="NEED_APPROVAL", reason="Meeting duration exceeds 60 minutes.")

    requested_end = requested_start + timedelta(minutes=duration)
    requested_time = requested_start.timetz().replace(tzinfo=None)
    if requested_time < time(7) or requested_time > time(21):
        return Decision(
            action="NEED_APPROVAL",
            reason="Requested time is outside the allowed hours.",
        )

    if (
        requested_start.weekday() in (2, 5, 6)
        or _overlaps_weekday_busy_block(requested_start, requested_end)
        or not availability.is_slot_free(requested_start, requested_end)
    ):
        return Decision(
            action="SUGGEST_ALTERNATIVES",
            reason="Requested day or time is unavailable.",
            payload={"slots": _alternatives(requested_start, duration)},
        )

    return Decision(
        action="AUTO_BOOK",
        reason="Request is eligible for automatic booking.",
        payload={
            "title": extracted.title,
            "start": requested_start.isoformat(),
            "end": requested_end.isoformat(),
            "attendees": extracted.attendees,
            "sender_email": sender,
        },
    )
