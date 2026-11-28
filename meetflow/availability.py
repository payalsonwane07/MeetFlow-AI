import re
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from . import config, db

_IST = ZoneInfo("Asia/Kolkata")
_MAX_DURATION_MIN = 60
_EVENT_BUFFER = timedelta(minutes=10)
_SLOT_STEP = timedelta(minutes=30)
_MONTHS = {
    name.casefold(): month
    for month, names in enumerate(
        (
            ("January", "Jan"),
            ("February", "Feb"),
            ("March", "Mar"),
            ("April", "Apr"),
            ("May",),
            ("June", "Jun"),
            ("July", "Jul"),
            ("August", "Aug"),
            ("September", "Sep", "Sept"),
            ("October", "Oct"),
            ("November", "Nov"),
            ("December", "Dec"),
        ),
        start=1,
    )
    for name in names
}
_MONTH_PATTERN = "|".join(sorted(_MONTHS, key=len, reverse=True))


def _now_ist() -> datetime:
    if config.AGENT_NOW is None:
        return datetime.now(_IST)

    try:
        value = datetime.fromisoformat(config.AGENT_NOW.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("AGENT_NOW must be a valid ISO date or datetime") from exc
    if value.tzinfo is None:
        value = value.replace(tzinfo=_IST)
    return value.astimezone(_IST)


def _make_date(day: int, month: int, year: int | None, today: date) -> date | None:
    years = (year,) if year is not None else range(today.year, today.year + 9)
    for candidate_year in years:
        try:
            result = date(candidate_year, month, day)
        except ValueError:
            continue
        if result >= today:
            return result
        if year is not None:
            return None
    return None


def parse_date_safely(text: str) -> date | None:
    """Parse common numeric or English dates, rejecting invalid and past dates."""
    today = _now_ist().date()

    match = re.search(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)", text)
    if match:
        return _make_date(int(match[3]), int(match[2]), int(match[1]), today)

    match = re.search(
        r"(?<!\d)(\d{1,2})[/-](\d{1,2})(?:[/-](\d{4}))?(?!\d)", text
    )
    if match:
        year = int(match[3]) if match[3] else None
        return _make_date(int(match[1]), int(match[2]), year, today)

    day_first = re.search(
        rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_PATTERN})"
        r"(?:\s*,?\s*(\d{4}))?\b",
        text,
        re.IGNORECASE,
    )
    if day_first:
        year = int(day_first[3]) if day_first[3] else None
        return _make_date(
            int(day_first[1]),
            _MONTHS[day_first[2].casefold()],
            year,
            today,
        )

    month_first = re.search(
        rf"\b({_MONTH_PATTERN})\s+(\d{{1,2}})(?:st|nd|rd|th)?"
        r"(?:\s*,?\s*(\d{4}))?\b",
        text,
        re.IGNORECASE,
    )
    if month_first:
        year = int(month_first[3]) if month_first[3] else None
        return _make_date(
            int(month_first[2]),
            _MONTHS[month_first[1].casefold()],
            year,
            today,
        )
    return None


def to_ist(value: datetime, tz_name: str) -> datetime:
    """Convert a datetime from its named timezone to Asia/Kolkata."""
    source_timezone = ZoneInfo(tz_name)
    if value.tzinfo is None:
        value = value.replace(tzinfo=source_timezone)
    else:
        value = value.astimezone(source_timezone)
    return value.astimezone(_IST)


def _as_ist(value: datetime | str) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        return value.replace(tzinfo=_IST)
    return value.astimezone(_IST)


def _date_in_ist(value: date | datetime) -> date:
    if isinstance(value, datetime):
        return _as_ist(value).date()
    return value


def _inside_bookable_window(start: datetime, end: datetime) -> bool:
    windows = {
        0: ((time(11), time(13)), (time(17), time(21))),
        1: ((time(11), time(13)), (time(17), time(21))),
        3: ((time(11), time(13)), (time(17), time(21))),
        4: ((time(11), time(13)), (time(17), time(21))),
    }
    if start.date() != end.date():
        return False
    for window_start, window_end in windows.get(start.weekday(), ()):
        if (
            start.time().replace(tzinfo=None) >= window_start
            and end.time().replace(tzinfo=None) <= window_end
        ):
            return True
    return False


def is_slot_free(start: datetime, end: datetime) -> bool:
    start_ist = _as_ist(start)
    end_ist = _as_ist(end)
    duration = end_ist - start_ist
    if (
        duration <= timedelta(0)
        or duration > timedelta(minutes=_MAX_DURATION_MIN)
        or not _inside_bookable_window(start_ist, end_ist)
    ):
        return False

    for event in db.list_events():
        event_start = _as_ist(event["start"])
        event_end = _as_ist(event["end"])
        if start_ist < event_end + _EVENT_BUFFER and end_ist > event_start - _EVENT_BUFFER:
            return False
    return True


def find_free_slots(
    day: date | datetime,
    duration_min: int,
    limit: int = 3,
) -> list[tuple[datetime, datetime]]:
    if duration_min <= 0 or duration_min > _MAX_DURATION_MIN or limit <= 0:
        return []

    slot_date = _date_in_ist(day)
    now = _now_ist()
    if slot_date < now.date():
        return []

    windows = ()
    if slot_date.weekday() in (0, 1, 3, 4):
        windows = ((time(11), time(13)), (time(17), time(21)))

    slots: list[tuple[datetime, datetime]] = []
    duration = timedelta(minutes=duration_min)
    for window_start, window_end in windows:
        candidate = datetime.combine(slot_date, window_start, _IST)
        window_end_dt = datetime.combine(slot_date, window_end, _IST)
        while candidate + duration <= window_end_dt:
            slot_end = candidate + duration
            if candidate >= now and is_slot_free(candidate, slot_end):
                slots.append((candidate, slot_end))
                if len(slots) >= limit:
                    return slots
            candidate += _SLOT_STEP
    return slots


def suggest_alternatives(
    day: date | datetime,
    duration_min: int,
) -> list[tuple[datetime, datetime]]:
    start_date = _date_in_ist(day)
    alternatives: list[tuple[datetime, datetime]] = []
    for offset in range(1, 8):
        alternatives.extend(
            find_free_slots(start_date + timedelta(days=offset), duration_min)
        )
        if len(alternatives) >= 3:
            return alternatives[:3]
    return alternatives
