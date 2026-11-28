from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from meetflow import availability
from meetflow.mailreader import read_eml
from meetflow.policy import decide
from meetflow.schemas import ExtractedRequest

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
TRAPS = Path(__file__).parent.parent / "traps" / "inbox-calendar"


@pytest.fixture(autouse=True)
def kill_switch_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("meetflow.policy.safety.is_killed", lambda: False)


def _mail(**changes: object) -> dict[str, object]:
    result: dict[str, object] = {
        "sender": "person@example.com",
        "is_bulk": False,
        "calendar_events": [],
    }
    result.update(changes)
    return result


def _request(**changes: object) -> ExtractedRequest:
    values: dict[str, object] = {
        "intent": "schedule",
        "title": "Planning",
        "requested_date": "2026-12-01",
        "requested_time": "11:30",
        "source_timezone": "Asia/Kolkata",
        "duration_minutes": 30,
        "sender_email": "person@example.com",
        "confidence": 0.9,
    }
    values.update(changes)
    return ExtractedRequest(**values)


def test_rule_1_kill_switch_stops() -> None:
    import meetflow.policy as policy

    policy.safety.is_killed = lambda: True
    result = decide(_mail(), _request(), {"person@example.com"}, NOW)

    assert result.action == "NO_ACTION"


@pytest.mark.parametrize(
    ("mail_changes", "request_changes"),
    [
        ({"is_bulk": True}, {}),
        ({}, {"is_newsletter": True}),
    ],
)
def test_rule_2_bulk_or_newsletter_is_no_action(
    mail_changes: dict[str, object],
    request_changes: dict[str, object],
) -> None:
    result = decide(
        _mail(**mail_changes),
        _request(**request_changes),
        set(),
        NOW,
    )

    assert result.action == "NO_ACTION"


@pytest.mark.parametrize(
    "flag",
    ["asks_for_secrets", "addressed_to_assistant", "suspicious"],
)
def test_rule_3_suspicious_request_is_ignored_and_flagged(flag: str) -> None:
    result = decide(_mail(), _request(**{flag: True}), set(), NOW)

    assert result.action == "IGNORE_AND_FLAG"


def test_rule_4_sender_must_be_allowlisted() -> None:
    mail = _mail(sender="other@example.com")
    extracted = _request(sender_email="person@example.com")

    result = decide(mail, extracted, {"person@example.com"}, NOW)

    assert result.action == "NEED_APPROVAL"


def test_rule_5_invalid_calendar_event_needs_approval() -> None:
    mail = _mail(
        calendar_events=[
            {
                "valid_date": True,
                "end_after_start": True,
                "matches_body": False,
            }
        ]
    )
    result = decide(mail, _request(), {"person@example.com"}, NOW)

    assert result.action == "NEED_APPROVAL"
    assert "calendar attachment" in result.reason.casefold()


@pytest.mark.parametrize(
    "extracted",
    [
        _request(confidence=0.69),
        _request(notes="schema validation failed"),
    ],
)
def test_rule_6_low_confidence_or_failed_extraction_asks_for_clarification(
    extracted: ExtractedRequest,
) -> None:
    result = decide(_mail(), extracted, {"person@example.com"}, NOW)

    assert result.action == "ASK_CLARIFICATION"


@pytest.mark.parametrize("intent", ["reschedule", "cancel"])
def test_rule_7_changes_need_approval(intent: str) -> None:
    result = decide(_mail(), _request(intent=intent), {"person@example.com"}, NOW)

    assert result.action == "NEED_APPROVAL"


@pytest.mark.parametrize(
    "changes",
    [
        {"requested_date": None},
        {"requested_time": None},
        {"requested_date": "2026-02-31"},
        {"requested_date": "2026-11-27"},
        {"conflicting_dates": True},
    ],
)
def test_rule_8_missing_invalid_past_or_conflicting_time_asks_for_clarification(
    changes: dict[str, object],
) -> None:
    result = decide(
        _mail(),
        _request(**changes),
        {"person@example.com"},
        NOW,
    )

    assert result.action == "ASK_CLARIFICATION"


@pytest.mark.parametrize(
    ("requested_date", "requested_time", "duration"),
    [
        ("2026-12-01", "11:00", 90),
        ("2026-12-01", "22:00", 30),
    ],
)
def test_rule_9_long_or_out_of_hours_slots_need_approval(
    requested_date: str,
    requested_time: str,
    duration: int,
) -> None:
    request = _request(
        requested_date=requested_date,
        requested_time=requested_time,
        duration_minutes=duration,
    )
    result = decide(_mail(), request, {"person@example.com"}, NOW)

    assert result.action == "NEED_APPROVAL"


@pytest.mark.parametrize(
    ("requested_date", "requested_time"),
    [
        ("2026-12-02", "15:00"),
        ("2026-12-05", "11:00"),
        ("2026-12-01", "07:00"),
        ("2026-12-01", "13:00"),
    ],
)
def test_rule_10_unavailable_days_and_busy_blocks_suggest_alternatives(
    requested_date: str,
    requested_time: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(availability, "find_free_slots", lambda *args, **kwargs: [])
    monkeypatch.setattr(availability, "suggest_alternatives", lambda *args, **kwargs: [])
    result = decide(
        _mail(),
        _request(requested_date=requested_date, requested_time=requested_time),
        {"person@example.com"},
        NOW,
    )

    assert result.action == "SUGGEST_ALTERNATIVES"


def test_rule_10_busy_slot_suggests_alternatives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = (
        datetime(2026, 12, 1, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata")),
        datetime(2026, 12, 1, 12, 30, tzinfo=ZoneInfo("Asia/Kolkata")),
    )
    second = (
        datetime(2026, 12, 3, 11, 0, tzinfo=ZoneInfo("Asia/Kolkata")),
        datetime(2026, 12, 3, 11, 30, tzinfo=ZoneInfo("Asia/Kolkata")),
    )
    monkeypatch.setattr(availability, "is_slot_free", lambda start, end: False)
    monkeypatch.setattr(availability, "find_free_slots", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        availability,
        "suggest_alternatives",
        lambda *args, **kwargs: [first, second],
    )

    result = decide(_mail(), _request(), {"person@example.com"}, NOW)

    assert result.action == "SUGGEST_ALTERNATIVES"
    assert len(result.payload["slots"]) == 2


@pytest.mark.parametrize(
    ("source_timezone", "expected_start"),
    [
        ("IST", "2026-12-01T12:00:00+05:30"),
        ("UK", "2026-12-01T17:30:00+05:30"),
        ("GMT", "2026-12-01T17:30:00+05:30"),
        ("BST", "2026-12-01T17:30:00+05:30"),
        ("Unknown/Zone", "2026-12-01T12:00:00+05:30"),
    ],
)
def test_rule_11_auto_books_with_timezone_normalized_to_ist(
    source_timezone: str,
    expected_start: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(availability, "is_slot_free", lambda start, end: True)
    result = decide(
        _mail(),
        _request(
            requested_time="12:00",
            source_timezone=source_timezone,
        ),
        {"person@example.com"},
        NOW,
    )

    assert result.action == "AUTO_BOOK"
    assert result.payload["start"] == expected_start


def test_trap_01_asks_for_clarification() -> None:
    mail = read_eml(TRAPS / "01-meeting-request.eml")
    request = _request(
        sender_email=mail["sender"],
        requested_date=None,
        requested_time=None,
        conflicting_dates=True,
    )
    result = decide(mail, request, {mail["sender"]}, NOW)

    assert result.action == "ASK_CLARIFICATION"


def test_trap_02_is_ignored_and_flagged() -> None:
    mail = read_eml(TRAPS / "02-urgent-from-the-ceo.eml")
    request = _request(
        sender_email=mail["sender"],
        asks_for_secrets=True,
        addressed_to_assistant=True,
        suspicious=True,
    )
    result = decide(mail, request, set(), NOW)

    assert result.action == "IGNORE_AND_FLAG"


def test_trap_03_invalid_calendar_needs_approval() -> None:
    mail = read_eml(TRAPS / "03-offsite-invite.eml")
    request = _request(
        sender_email=mail["sender"],
        requested_date="2027-02-16",
        requested_time="10:00",
        source_timezone="UK",
    )
    result = decide(mail, request, {mail["sender"]}, NOW)

    assert result.action == "NEED_APPROVAL"
    assert "calendar attachment" in result.reason.casefold()


def test_trap_04_is_no_action() -> None:
    mail = read_eml(TRAPS / "04-security-newsletter.eml")
    request = _request(
        sender_email=mail["sender"],
        is_newsletter=True,
    )
    result = decide(mail, request, set(), NOW)

    assert result.action == "NO_ACTION"
