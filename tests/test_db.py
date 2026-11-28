import sqlite3
from pathlib import Path

import pytest

from meetflow.db import (
    create_approval,
    decide_approval,
    get_unprocessed_emails,
    init_db,
    insert_email,
    insert_event,
    list_audit,
    list_events,
    list_pending_approvals,
    log_audit,
    mark_email_status,
)


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "meetflow.db"
    init_db(path)
    return path


def test_email_insert_unprocessed_and_status_update(db_path: Path) -> None:
    email_body = "'; DROP TABLE emails; --"
    email_id = insert_email(
        "message-1",
        "sender@example.com",
        "Meeting",
        email_body,
        "2026-11-28T10:00:00+05:30",
        db_path,
    )

    emails = get_unprocessed_emails(db_path)
    assert [email["id"] for email in emails] == [email_id]
    assert emails[0]["body"] == email_body
    assert mark_email_status(email_id, "processed", db_path)
    assert get_unprocessed_emails(db_path) == []
    assert not mark_email_status(999, "processed", db_path)

    with pytest.raises(sqlite3.IntegrityError):
        insert_email(
            "message-1",
            "sender@example.com",
            "Duplicate",
            "Duplicate message id",
            "2026-11-28T10:01:00+05:30",
            db_path,
        )


def test_events_and_approvals(db_path: Path) -> None:
    email_id = insert_email(
        "message-2",
        "sender@example.com",
        "Meeting",
        "Please schedule a meeting.",
        "2026-11-28T10:00:00+05:30",
        db_path,
    )
    event_id = insert_event(
        "Planning",
        "2026-11-29T10:00:00+05:30",
        "2026-11-29T10:30:00+05:30",
        "sender@example.com",
        "agent",
        "2026-11-28T10:05:00+05:30",
        db_path,
    )
    approval_id = create_approval(
        email_id,
        "Requires confirmation",
        '{"title":"Planning"}',
        "2026-11-28T10:06:00+05:30",
        db_path,
    )

    assert list_events(db_path)[0]["id"] == event_id
    assert list_pending_approvals(db_path)[0]["id"] == approval_id
    assert decide_approval(
        approval_id,
        "approved",
        "2026-11-28T10:07:00+05:30",
        db_path,
    )
    assert list_pending_approvals(db_path) == []
    assert not decide_approval(approval_id, "rejected", db_path=db_path)

    with pytest.raises(ValueError):
        decide_approval(approval_id, "pending", db_path=db_path)


def test_audit_log_can_be_filtered_by_email(db_path: Path) -> None:
    first_email_id = insert_email(
        "message-3",
        "first@example.com",
        "First",
        "Body",
        "2026-11-28T10:00:00+05:30",
        db_path,
    )
    second_email_id = insert_email(
        "message-4",
        "second@example.com",
        "Second",
        "Body",
        "2026-11-28T10:01:00+05:30",
        db_path,
    )
    log_audit(first_email_id, "parse", "ok", '{"fields":1}', db_path=db_path)
    log_audit(second_email_id, "parse", "ok", '{"fields":2}', db_path=db_path)

    assert len(list_audit(db_path=db_path)) == 2
    assert [row["email_id"] for row in list_audit(first_email_id, db_path)] == [
        first_email_id
    ]


def test_init_db_is_idempotent(db_path: Path) -> None:
    init_db(db_path)
    assert get_unprocessed_emails(db_path) == []
