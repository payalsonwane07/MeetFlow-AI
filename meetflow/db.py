import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "meetflow.db"
DatabasePath = str | Path


@contextmanager
def _connection(db_path: DatabasePath) -> Iterator[sqlite3.Connection]:
    database = str(db_path)
    if database != ":memory:":
        Path(database).parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _rows_as_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(row) for row in rows]


def init_db(db_path: DatabasePath = DB_PATH) -> None:
    with _connection(db_path) as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS emails (
                id INTEGER PRIMARY KEY,
                message_id TEXT NOT NULL UNIQUE,
                sender TEXT NOT NULL,
                subject TEXT NOT NULL,
                body TEXT NOT NULL,
                received_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'unprocessed'
            );

            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                "start" TEXT NOT NULL,
                "end" TEXT NOT NULL,
                attendee TEXT NOT NULL,
                created_by TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS approvals (
                id INTEGER PRIMARY KEY,
                email_id INTEGER NOT NULL,
                reason TEXT NOT NULL,
                proposed_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'approved', 'rejected')),
                created_at TEXT NOT NULL,
                decided_at TEXT,
                FOREIGN KEY (email_id) REFERENCES emails (id)
            );

            CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY,
                ts TEXT NOT NULL,
                email_id INTEGER,
                step TEXT NOT NULL,
                decision TEXT NOT NULL,
                details_json TEXT NOT NULL,
                FOREIGN KEY (email_id) REFERENCES emails (id)
            );
            """
        )


def insert_email(
    message_id: str,
    sender: str,
    subject: str,
    body: str,
    received_at: str,
    db_path: DatabasePath = DB_PATH,
) -> int:
    with _connection(db_path) as connection:
        cursor = connection.execute(
            """
            INSERT INTO emails (message_id, sender, subject, body, received_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (message_id, sender, subject, body, received_at),
        )
        return int(cursor.lastrowid)


def get_unprocessed_emails(
    db_path: DatabasePath = DB_PATH,
) -> list[dict[str, Any]]:
    with _connection(db_path) as connection:
        rows = connection.execute(
            "SELECT * FROM emails WHERE status = ? ORDER BY id",
            ("unprocessed",),
        ).fetchall()
        return _rows_as_dicts(rows)


def get_email_by_message_id(
    message_id: str,
    db_path: DatabasePath = DB_PATH,
) -> dict[str, Any] | None:
    with _connection(db_path) as connection:
        row = connection.execute(
            "SELECT * FROM emails WHERE message_id = ?",
            (message_id,),
        ).fetchone()
        return dict(row) if row is not None else None


def mark_email_status(
    email_id: int,
    status: str,
    db_path: DatabasePath = DB_PATH,
) -> bool:
    with _connection(db_path) as connection:
        cursor = connection.execute(
            "UPDATE emails SET status = ? WHERE id = ?",
            (status, email_id),
        )
        return cursor.rowcount > 0


def insert_event(
    title: str,
    start: str,
    end: str,
    attendee: str,
    created_by: str,
    created_at: str | None = None,
    db_path: DatabasePath = DB_PATH,
) -> int:
    with _connection(db_path) as connection:
        cursor = connection.execute(
            """
            INSERT INTO events (title, "start", "end", attendee, created_by, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                title,
                start,
                end,
                attendee,
                created_by,
                created_at if created_at is not None else _now_iso(),
            ),
        )
        return int(cursor.lastrowid)


def list_events(db_path: DatabasePath = DB_PATH) -> list[dict[str, Any]]:
    with _connection(db_path) as connection:
        rows = connection.execute("SELECT * FROM events ORDER BY id").fetchall()
        return _rows_as_dicts(rows)


def create_approval(
    email_id: int,
    reason: str,
    proposed_json: str,
    created_at: str | None = None,
    db_path: DatabasePath = DB_PATH,
) -> int:
    with _connection(db_path) as connection:
        cursor = connection.execute(
            """
            INSERT INTO approvals (email_id, reason, proposed_json, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                email_id,
                reason,
                proposed_json,
                created_at if created_at is not None else _now_iso(),
            ),
        )
        return int(cursor.lastrowid)


def list_pending_approvals(
    db_path: DatabasePath = DB_PATH,
) -> list[dict[str, Any]]:
    with _connection(db_path) as connection:
        rows = connection.execute(
            "SELECT * FROM approvals WHERE status = ? ORDER BY id",
            ("pending",),
        ).fetchall()
        return _rows_as_dicts(rows)


def decide_approval(
    approval_id: int,
    decision: str,
    decided_at: str | None = None,
    db_path: DatabasePath = DB_PATH,
) -> bool:
    if decision not in ("approved", "rejected"):
        raise ValueError("decision must be 'approved' or 'rejected'")

    with _connection(db_path) as connection:
        cursor = connection.execute(
            """
            UPDATE approvals
            SET status = ?, decided_at = ?
            WHERE id = ? AND status = ?
            """,
            (
                decision,
                decided_at if decided_at is not None else _now_iso(),
                approval_id,
                "pending",
            ),
        )
        return cursor.rowcount > 0


def log_audit(
    email_id: int | None,
    step: str,
    decision: str,
    details_json: str,
    ts: str | None = None,
    db_path: DatabasePath = DB_PATH,
) -> int:
    with _connection(db_path) as connection:
        cursor = connection.execute(
            """
            INSERT INTO audit_log (ts, email_id, step, decision, details_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (ts if ts is not None else _now_iso(), email_id, step, decision, details_json),
        )
        return int(cursor.lastrowid)


def list_audit(
    email_id: int | None = None,
    db_path: DatabasePath = DB_PATH,
) -> list[dict[str, Any]]:
    with _connection(db_path) as connection:
        if email_id is None:
            rows = connection.execute("SELECT * FROM audit_log ORDER BY id").fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM audit_log WHERE email_id = ? ORDER BY id",
                (email_id,),
            ).fetchall()
        return _rows_as_dicts(rows)
