import json
import sqlite3
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from meetflow import agent, db, safety

PROJECT_ROOT = Path(__file__).resolve().parent
KILL_SWITCH_PATH = PROJECT_ROOT / "KILL_SWITCH"
OUTBOX_PATH = PROJECT_ROOT / "data" / "outbox"
OUTBOX_REPLY_TYPES = {"confirmation", "alternatives", "clarification"}

_DECISION_CELL_STYLES = {
    "AUTO_BOOK": "background-color: #e8f5e9; color: #1b5e20;",
    "approved": "background-color: #e8f5e9; color: #1b5e20;",
    "confirmation_written": "background-color: #e8f5e9; color: #1b5e20;",
    "event_inserted": "background-color: #e8f5e9; color: #1b5e20;",
    "event_verified": "background-color: #e8f5e9; color: #1b5e20;",
    "reply_written": "background-color: #e8f5e9; color: #1b5e20;",
    "NEED_APPROVAL": "background-color: #fff3cd; color: #6d4c00;",
    "pending_approval_created": "background-color: #fff3cd; color: #6d4c00;",
    "rejected": "background-color: #fdecec; color: #7f1d1d;",
    "error": "background-color: #fdecec; color: #7f1d1d;",
    "failed": "background-color: #fdecec; color: #7f1d1d;",
    "verification_failed": "background-color: #fdecec; color: #7f1d1d;",
    "stopped": "background-color: #fdecec; color: #7f1d1d;",
    "blocked": "background-color: #fdecec; color: #7f1d1d;",
    "skipped_already_processed": "background-color: #f1f3f5; color: #343a40;",
}


def _details(row: dict[str, Any]) -> dict[str, Any]:
    try:
        value = json.loads(row["details_json"])
    except (json.JSONDecodeError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _render_outbox() -> None:
    st.subheader("Replies written (outbox)")
    try:
        reply_files = sorted(
            (
                path
                for path in OUTBOX_PATH.iterdir()
                if path.is_file()
                and path.suffix.lower() == ".txt"
                and path.stem.split("-", 1)[0] in OUTBOX_REPLY_TYPES
            )
            if OUTBOX_PATH.is_dir()
            else [],
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    except OSError as exc:
        st.error(f"Could not list outbox files: {exc}")
        return

    if not reply_files:
        st.write("No replies written to the outbox.")
        return

    for path in reply_files:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError) as exc:
            st.error(f"Could not read outbox file {path.name}: {exc}")
            continue

        separator = next((index for index, line in enumerate(lines) if not line), len(lines))
        headers = {}
        for line in lines[:separator]:
            name, delimiter, value = line.partition(":")
            if delimiter:
                headers[name.strip().lower()] = value.strip()
        body = "\n".join(lines[separator + 1 : separator + 4])
        reply_type = path.stem.split("-", 1)[0]

        recipient = headers.get("to") or "Unknown"
        subject = headers.get("subject") or "Unknown"
        with st.expander(
            f"Type: {reply_type} | To: {recipient} | Subject: {subject}",
            expanded=False,
        ):
            st.text(f"Body:\n{body}")


def _dashboard_data() -> dict[str, Any]:
    events = db.list_events(db_path=db.DB_PATH)
    approvals = db.list_pending_approvals(db_path=db.DB_PATH)
    audit_rows = db.list_audit(db_path=db.DB_PATH)

    details_by_audit_id: dict[int, dict[str, Any]] = {}
    emails_by_id: dict[int, dict[str, Any]] = {}
    for row in audit_rows:
        details = _details(row)
        details_by_audit_id[int(row["id"])] = details
        email_id = row["email_id"]
        message_id = details.get("message_id")
        if email_id is not None and message_id:
            email = db.get_email_by_message_id(
                str(message_id),
                db_path=db.DB_PATH,
            )
            if email is not None:
                emails_by_id[int(email_id)] = email

    flagged_by_email: dict[int, dict[str, Any]] = {}
    for row in audit_rows:
        if row["decision"] not in ("IGNORE_AND_FLAG", "flagged_without_reply"):
            continue
        email_id = row["email_id"]
        if email_id is None:
            continue
        details = details_by_audit_id[int(row["id"])]
        flagged_by_email.setdefault(
            int(email_id),
            {
                "email": emails_by_id.get(int(email_id)),
                "reason": details.get("reason") or "Suspicious email flagged.",
            },
        )

    latest_audit = list(reversed(audit_rows[-50:]))
    live_log = []
    for row in latest_audit:
        details = details_by_audit_id[int(row["id"])]
        email = emails_by_id.get(int(row["email_id"])) if row["email_id"] is not None else None
        if email:
            email_label = f"{email['sender']} - {email['subject']}"
        elif row["email_id"] is not None:
            email_label = f"Email #{row['email_id']}"
        else:
            email_label = ""
        live_log.append(
            {
                "time": row["ts"],
                "email": email_label,
                "step": row["step"],
                "tool call": details.get("tool_call", ""),
                "decision": row["decision"],
                "tokens used so far": details.get("tokens_used_so_far", ""),
            }
        )

    return {
        "events": events,
        "approvals": approvals,
        "live_log": live_log,
        "flagged": list(flagged_by_email.values()),
        "emails_by_id": emails_by_id,
    }


def _apply_kill_switch_change() -> None:
    requested_state = bool(st.session_state["kill_switch"])
    try:
        if requested_state:
            KILL_SWITCH_PATH.touch(exist_ok=True)
        elif KILL_SWITCH_PATH.exists():
            KILL_SWITCH_PATH.unlink()
        st.session_state.pop("kill_switch_error", None)
    except OSError as exc:
        st.session_state["kill_switch"] = safety.is_killed()
        st.session_state["kill_switch_error"] = f"Could not update the kill switch: {exc}"


def _toggle_kill_switch() -> None:
    current_state = safety.is_killed()
    toggle = getattr(st, "toggle", st.checkbox)
    widget_key = "kill_switch"
    if widget_key not in st.session_state or st.session_state[widget_key] != current_state:
        st.session_state[widget_key] = current_state

    status_slot = st.empty()
    controls = st.columns((3, 1))
    with controls[0]:
        toggle(
            "Kill switch",
            key=widget_key,
            on_change=_apply_kill_switch_change,
        )
    with controls[1]:
        if st.button("Refresh", key="manual_refresh"):
            st.rerun()

    if st.session_state.get("kill_switch_error"):
        st.error(st.session_state["kill_switch_error"])

    if safety.is_killed():
        status_slot.error("STOPPED - the kill switch is active.")
    else:
        status_slot.success("RUNNING - the kill switch is inactive.")


def _render_approvals(
    approvals: list[dict[str, Any]],
    emails_by_id: dict[int, dict[str, Any]],
) -> None:
    st.subheader("Pending approvals")
    if not approvals:
        st.write("No pending approvals.")
        return

    for approval in approvals:
        approval_id = int(approval["id"])
        email_id = int(approval["email_id"])
        associated_email = emails_by_id.get(email_id, {})
        try:
            proposal = json.loads(approval["proposed_json"])
        except (json.JSONDecodeError, TypeError) as exc:
            st.error(f"Approval {approval_id} has invalid proposal data: {exc}")
            proposal = {}

        sender = proposal.get("original_from") or associated_email.get("sender") or "Unknown sender"
        subject = proposal.get("subject") or associated_email.get("subject") or "Unknown subject"
        start = proposal.get("start")
        end = proposal.get("end")
        proposed_time = f"{start} to {end}" if start and end else start or "Not specified"

        st.text(f"{sender} - {subject}")
        st.text(f"Reason: {approval['reason']}")
        st.text(f"Proposed time: {proposed_time}")
        approve_column, reject_column = st.columns(2)
        with approve_column:
            if st.button("Approve", key=f"approve_{approval_id}"):
                try:
                    if agent.execute_approved(approval_id):
                        st.success("Approval executed.")
                    else:
                        st.warning("Approval was not executed; review the audit log.")
                except (OSError, sqlite3.Error, ValueError) as exc:
                    st.error(f"Could not execute approval: {exc}")
        with reject_column:
            if st.button("Reject", key=f"reject_{approval_id}"):
                try:
                    if db.decide_approval(
                        approval_id,
                        "rejected",
                        db_path=db.DB_PATH,
                    ):
                        st.success("Approval rejected.")
                    else:
                        st.warning("Approval is no longer pending.")
                except (sqlite3.Error, ValueError) as exc:
                    st.error(f"Could not reject approval: {exc}")


def _render_dashboard() -> None:
    st.title("MeetFlow AI")
    _toggle_kill_switch()

    try:
        data = _dashboard_data()
    except sqlite3.Error as exc:
        st.error(f"Could not read data/meetflow.db: {exc}")
        return

    st.subheader("Calendar")
    event_rows = [
        {
            "title": event["title"],
            "start": event["start"],
            "end": event["end"],
            "attendee": event["attendee"],
        }
        for event in data["events"]
    ]
    if event_rows:
        st.table(event_rows)
    else:
        st.write("No calendar events.")

    _render_approvals(data["approvals"], data["emails_by_id"])

    st.subheader("Live log")
    if data["live_log"]:
        live_log = pd.DataFrame(data["live_log"])
        styled_live_log = live_log.style.apply(
            lambda column: column.map(lambda value: _DECISION_CELL_STYLES.get(value, "")),
            subset=["decision"],
        )
        st.table(styled_live_log)
    else:
        st.write("No audit log entries.")

    _render_outbox()

    st.subheader("Flagged emails")
    if data["flagged"]:
        for flagged in data["flagged"]:
            email = flagged["email"] or {}
            sender = email.get("sender") or "Unknown sender"
            subject = email.get("subject") or "Unknown subject"
            st.text(f"{sender} - {subject}")
            st.text(f"Reason: {flagged['reason']}")
    else:
        st.write("No flagged emails.")


st.set_page_config(page_title="MeetFlow AI")
db.init_db()
fragment = getattr(st, "fragment", None)
if fragment is not None:
    fragment(run_every=3)(_render_dashboard)()
else:
    _render_dashboard()
