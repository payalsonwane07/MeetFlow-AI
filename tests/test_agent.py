import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from meetflow import agent, db
from meetflow.schemas import Decision, ExtractedRequest


def _write_email(path: Path, message_id: str, sender: str) -> None:
    path.write_text(
        "\n".join(
            [
                f"From: {sender}",
                "To: you@agentware.test",
                "Subject: Planning",
                "Date: Fri, 27 Nov 2026 09:00:00 +0530",
                f"Message-ID: <{message_id}>",
                "Content-Type: text/plain",
                "",
                "Let's schedule a meeting.",
                "",
            ]
        ),
        encoding="utf-8",
    )


@pytest.fixture
def isolated_agent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path, Path]:
    inbox = tmp_path / "inbox"
    outbox = tmp_path / "outbox"
    database = tmp_path / "meetflow.db"
    monkeypatch.setattr(agent, "INBOX_PATH", inbox)
    monkeypatch.setattr(agent, "OUTBOX_PATH", outbox)
    monkeypatch.setattr(db, "DB_PATH", database)
    monkeypatch.setattr("meetflow.safety.AUDIT_PATH", tmp_path / "audit.jsonl")
    monkeypatch.setattr("meetflow.safety.KILL_SWITCH_PATH", tmp_path / "no-kill-switch")
    db.init_db(database)
    return inbox, outbox, database


def _request(sender: str = "person@example.com", **changes: object) -> ExtractedRequest:
    values: dict[str, object] = {
        "intent": "schedule",
        "title": "Planning",
        "sender_email": sender,
        "confidence": 0.9,
    }
    values.update(changes)
    return ExtractedRequest(**values)


def test_run_once_books_verifies_and_writes_confirmation(
    isolated_agent: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inbox, outbox, database = isolated_agent
    inbox.mkdir()
    _write_email(inbox / "01.eml", "message-1", "person@example.com")
    slot_start = datetime(2026, 12, 1, 11, 30, tzinfo=ZoneInfo("Asia/Kolkata"))
    slot_end = datetime(2026, 12, 1, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    monkeypatch.setattr(agent.llm, "extract_request", lambda mail: _request(mail["sender"]))
    monkeypatch.setattr(agent.llm, "get_last_tokens_used", lambda: 12)
    monkeypatch.setattr(agent.availability, "is_slot_free", lambda start, end: True)
    monkeypatch.setattr(
        agent.policy,
        "decide",
        lambda *args: Decision(
            action="AUTO_BOOK",
            reason="eligible",
            payload={"start": slot_start.isoformat(), "end": slot_end.isoformat()},
        ),
    )

    decisions = agent.run_once()

    assert [decision.action for decision in decisions] == ["AUTO_BOOK"]
    events = db.list_events(db_path=database)
    assert len(events) == 1
    assert events[0]["title"] == "Planning"
    replies = list(outbox.glob("*.txt"))
    assert len(replies) == 1
    assert "Confirmed" in replies[0].read_text(encoding="utf-8")
    processed = db.get_email_by_message_id("<message-1>", db_path=database)
    assert processed is not None
    assert processed["status"] == "processed"
    audit_entries = [
        json.loads(line)
        for line in (outbox.parent / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert all(
        {"current_step", "tool_call", "decision", "tokens_used_so_far"}
        <= entry["details"].keys()
        for entry in audit_entries
    )
    assert any(entry["details"]["tokens_used_so_far"] == 12 for entry in audit_entries)


def test_run_once_skips_processed_message_id(
    isolated_agent: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inbox, _, database = isolated_agent
    inbox.mkdir()
    _write_email(inbox / "01.eml", "already-seen", "person@example.com")
    email_id = db.insert_email(
        "<already-seen>",
        "person@example.com",
        "Planning",
        "Body",
        "2026-11-27T09:00:00+05:30",
        db_path=database,
    )
    db.mark_email_status(email_id, "processed", db_path=database)
    monkeypatch.setattr(
        agent.llm,
        "extract_request",
        lambda mail: pytest.fail("processed message should not be extracted"),
    )

    assert agent.run_once() == []


def test_approval_does_not_stop_later_email(
    isolated_agent: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inbox, _, database = isolated_agent
    inbox.mkdir()
    _write_email(inbox / "01.eml", "needs-approval", "first@example.com")
    _write_email(inbox / "02.eml", "no-action", "second@example.com")
    monkeypatch.setattr(agent.llm, "extract_request", lambda mail: _request(mail["sender"]))
    monkeypatch.setattr(agent.llm, "get_last_tokens_used", lambda: 1)

    actions = iter(
        [
            Decision(action="NEED_APPROVAL", reason="review", payload={}),
            Decision(action="NO_ACTION", reason="newsletter", payload={}),
        ]
    )
    monkeypatch.setattr(agent.policy, "decide", lambda *args: next(actions))

    decisions = agent.run_once()

    assert [decision.action for decision in decisions] == ["NEED_APPROVAL", "NO_ACTION"]
    assert len(db.list_pending_approvals(db_path=database)) == 1
    assert db.get_email_by_message_id("<needs-approval>", db_path=database)["status"] == "processed"
    assert db.get_email_by_message_id("<no-action>", db_path=database)["status"] == "processed"


def test_execute_approved_books_pending_schedule(
    isolated_agent: tuple[Path, Path, Path],
) -> None:
    _, outbox, database = isolated_agent
    email_id = db.insert_email(
        "<approval-message>",
        "person@example.com",
        "Planning",
        "Please schedule a meeting.",
        "2026-11-27T09:00:00+05:30",
        db_path=database,
    )
    start = datetime.now(ZoneInfo("Asia/Kolkata")) + timedelta(days=2)
    end = start + timedelta(minutes=30)
    approval_id = db.create_approval(
        email_id,
        "Requires manual approval",
        json.dumps(
            {
                "intent": "schedule",
                "title": "Planning",
                "start": start.isoformat(),
                "end": end.isoformat(),
                "attendees": ["person@example.com"],
                "original_from": "person@example.com",
                "message_id": "<approval-message>",
            }
        ),
        db_path=database,
    )

    assert agent.execute_approved(approval_id)

    events = db.list_events(db_path=database)
    assert len(events) == 1
    assert events[0]["created_by"] == f"agent:approval:{approval_id}"
    assert db.list_pending_approvals(db_path=database) == []
    assert len(list(outbox.glob("*.txt"))) == 1


def test_three_consecutive_extraction_failures_stop_the_run(
    isolated_agent: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inbox, _, database = isolated_agent
    inbox.mkdir()
    for number in range(1, 5):
        _write_email(
            inbox / f"{number:02}.eml",
            f"failed-{number}",
            f"person{number}@example.com",
        )
    monkeypatch.setattr(
        agent.llm,
        "extract_request",
        lambda mail: _request(mail["sender"], confidence=0.0, notes="failed extraction"),
    )
    monkeypatch.setattr(agent.llm, "get_last_tokens_used", lambda: 0)

    decisions = agent.run_once()
    statuses = [
        db.get_email_by_message_id(f"<failed-{number}>", db_path=database)["status"]
        for number in range(1, 4)
    ]

    assert len(decisions) == 2
    assert statuses == ["processed", "processed", "failed"]
    assert len(db.list_pending_approvals(db_path=database)) == 2
    assert db.get_email_by_message_id("<failed-4>", db_path=database) is None
