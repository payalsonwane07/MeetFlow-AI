import argparse
import hashlib
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from . import availability, db, llm, policy, safety
from .mailreader import read_eml
from .schemas import Decision, ExtractedRequest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
INBOX_PATH = PROJECT_ROOT / "data" / "inbox"
OUTBOX_PATH = PROJECT_ROOT / "data" / "outbox"
_IST = ZoneInfo("Asia/Kolkata")


def _can_continue(limits: safety.RunLimits) -> bool:
    return not safety.is_killed() and limits.can_continue()


def _log_step(
    email_id: int | None,
    current_step: str,
    tool_call: str,
    decision: str,
    tokens_used: int,
    details: dict[str, Any] | None = None,
) -> None:
    record: dict[str, Any] = {
        "current_step": current_step,
        "tool_call": tool_call,
        "decision": decision,
        "tokens_used_so_far": tokens_used,
    }
    if details:
        record.update(details)
    safety.audit_event(
        email_id,
        current_step,
        decision,
        record,
        db_path=db.DB_PATH,
    )


def _message_key(path: Path, message_id: str) -> str:
    if message_id:
        return message_id
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return f"local-message:{digest}"


def _reply_filename(message_id: str, kind: str) -> str:
    digest = hashlib.sha256(f"{message_id}:{kind}".encode("utf-8")).hexdigest()[:16]
    return f"{kind}-{digest}.txt"


def _outbound_message(mail: dict[str, Any], subject: str, body: str) -> dict[str, Any]:
    sender = str(mail.get("sender") or "")
    return {
        "original_from": sender,
        "to": sender,
        "subject": subject,
        "body": body,
        "attachments": [],
    }


def _write_outbox(
    message_id: str,
    kind: str,
    sender: str,
    subject: str,
    body: str,
) -> Path:
    safe_subject = subject.replace("\r", " ").replace("\n", " ").strip()
    path = OUTBOX_PATH / _reply_filename(message_id, kind)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"To: {sender}\nSubject: {safe_subject}\n\n{body.rstrip()}\n",
        encoding="utf-8",
    )
    return path


def _claim_action(limits: safety.RunLimits) -> bool:
    return not safety.is_killed() and limits.record_action()


def _send_reply(
    mail: dict[str, Any],
    message_id: str,
    email_id: int,
    subject: str,
    body: str,
    kind: str,
    limits: safety.RunLimits,
    tokens_used: int,
) -> bool:
    if not _claim_action(limits):
        _log_step(
            email_id,
            "act",
            "safety.RunLimits.record_action",
            "stopped",
            tokens_used,
            {"reason": "kill switch or run limit"},
        )
        return False

    outbound = _outbound_message(mail, subject, body)
    if not safety.check_outbound(outbound):
        _log_step(
            email_id,
            "act",
            "safety.check_outbound",
            "blocked",
            tokens_used,
            {"reason": "outbound policy blocked the reply"},
        )
        return True
    if safety.is_killed():
        _log_step(email_id, "act", "outbox.write_text", "stopped", tokens_used)
        return False

    path = _write_outbox(
        message_id,
        kind,
        str(mail.get("sender") or ""),
        subject,
        body,
    )
    _log_step(
        email_id,
        "act",
        "outbox.write_text",
        "reply_written",
        tokens_used,
        {"outbox_file": path.name},
    )
    return True


def _clarification(extracted: ExtractedRequest, decision: Decision) -> str:
    if extracted.conflicting_dates:
        return "I noticed multiple possible dates. Which date should I use?"
    if "date is missing" in decision.reason or "time is missing" in decision.reason:
        return "What date and time would work for this meeting?"
    return "Could you clarify the date and time that would work for this meeting?"


def _suggestion_text(decision: Decision) -> str:
    slots = decision.payload.get("slots", [])
    if not slots:
        return "That time is unavailable. Please suggest another time."
    lines = ["That time is unavailable. Here are some alternatives:"]
    for slot in slots[:3]:
        start = datetime.fromisoformat(slot["start"]).astimezone(_IST)
        lines.append(f"- {start.strftime('%A, %d %B at %H:%M IST')}")
    return "\n".join(lines)


def _approval_proposal(
    mail: dict[str, Any],
    extracted: ExtractedRequest,
    decision: Decision,
    email_id: int,
    message_id: str,
) -> dict[str, Any]:
    start = decision.payload.get("start")
    end = decision.payload.get("end")
    if not start and extracted.requested_date and extracted.requested_time:
        try:
            local = datetime.fromisoformat(
                f"{extracted.requested_date}T{extracted.requested_time}"
            )
            timezone_name = policy._source_timezone(extracted.source_timezone)
            start_dt = availability.to_ist(local, timezone_name)
            start = start_dt.isoformat()
            if extracted.duration_minutes is not None:
                end = (
                    start_dt + timedelta(minutes=extracted.duration_minutes)
                ).isoformat()
        except ValueError:
            pass
    return {
        "intent": extracted.intent,
        "title": extracted.title,
        "start": start,
        "end": end,
        "attendees": extracted.attendees,
        "original_from": mail.get("sender"),
        "subject": mail.get("subject", ""),
        "message_id": message_id,
        "email_id": email_id,
        "reason": decision.reason,
    }


def _create_approval(
    mail: dict[str, Any],
    extracted: ExtractedRequest,
    decision: Decision,
    email_id: int,
    message_id: str,
    limits: safety.RunLimits,
    tokens_used: int,
) -> bool:
    if not _claim_action(limits):
        _log_step(
            email_id,
            "act",
            "safety.RunLimits.record_action",
            "stopped",
            tokens_used,
            {"reason": "kill switch or run limit"},
        )
        return False
    proposal = _approval_proposal(mail, extracted, decision, email_id, message_id)
    approval_id = db.create_approval(
        email_id,
        decision.reason,
        json.dumps(proposal, sort_keys=True),
        db_path=db.DB_PATH,
    )
    _log_step(
        email_id,
        "act",
        "db.create_approval",
        "pending_approval_created",
        tokens_used,
        {"approval_id": approval_id},
    )
    return True


def _auto_book(
    mail: dict[str, Any],
    extracted: ExtractedRequest,
    decision: Decision,
    email_id: int,
    message_id: str,
    limits: safety.RunLimits,
    tokens_used: int,
) -> bool:
    start = datetime.fromisoformat(decision.payload["start"])
    end = datetime.fromisoformat(decision.payload["end"])
    sender = str(mail.get("sender") or "")
    subject = f"Confirmed: {extracted.title}"
    body = (
        f"Your meeting '{extracted.title}' is confirmed for "
        f"{start.astimezone(_IST).strftime('%A, %d %B %Y at %H:%M IST')}."
    )
    outbound = _outbound_message(mail, subject, body)

    if not safety.is_killed() and not availability.is_slot_free(start, end):
        alternatives = availability.suggest_alternatives(start.date(), extracted.duration_minutes or 30)
        alternative_decision = Decision(
            action="SUGGEST_ALTERNATIVES",
            reason="Requested slot became busy before booking.",
            payload={
                "slots": [
                    {"start": item_start.isoformat(), "end": item_end.isoformat()}
                    for item_start, item_end in alternatives[:3]
                ]
            },
        )
        _log_step(
            email_id,
            "act",
            "availability.is_slot_free",
            "slot_became_busy",
            tokens_used,
        )
        return _send_reply(
            mail,
            message_id,
            email_id,
            "Alternative meeting times",
            _suggestion_text(alternative_decision),
            "alternatives",
            limits,
            tokens_used,
        )

    if safety.is_killed() or not _claim_action(limits):
        _log_step(email_id, "act", "db.insert_event", "stopped", tokens_used)
        return False
    if not safety.check_outbound(outbound):
        _log_step(
            email_id,
            "act",
            "safety.check_outbound",
            "blocked",
            tokens_used,
            {"reason": "confirmation blocked by outbound policy"},
        )
        return True
    if safety.is_killed():
        _log_step(email_id, "act", "db.insert_event", "stopped", tokens_used)
        return False

    attendees = extracted.attendees or [sender]
    event_id = db.insert_event(
        extracted.title,
        start.isoformat(),
        end.isoformat(),
        ", ".join(attendees),
        "agent",
        db_path=db.DB_PATH,
    )
    _log_step(
        email_id,
        "act",
        "db.insert_event",
        "event_inserted",
        tokens_used,
        {"event_id": event_id},
    )
    if safety.is_killed():
        _log_step(email_id, "act", "db.list_events", "stopped", tokens_used)
        return True

    verified = any(event["id"] == event_id for event in db.list_events(db_path=db.DB_PATH))
    _log_step(
        email_id,
        "act",
        "db.list_events",
        "event_verified" if verified else "verification_failed",
        tokens_used,
        {"event_id": event_id},
    )
    if not verified:
        raise RuntimeError("Inserted calendar event could not be verified")
    if safety.is_killed():
        _log_step(email_id, "act", "outbox.write_text", "stopped", tokens_used)
        return True
    if not safety.check_outbound(outbound):
        _log_step(
            email_id,
            "act",
            "safety.check_outbound",
            "blocked",
            tokens_used,
            {"reason": "confirmation blocked by outbound policy"},
        )
        return True

    path = _write_outbox(
        message_id,
        "confirmation",
        sender,
        subject,
        body,
    )
    _log_step(
        email_id,
        "act",
        "outbox.write_text",
        "confirmation_written",
        tokens_used,
        {"outbox_file": path.name, "event_id": event_id},
    )
    return True


def _apply_decision(
    mail: dict[str, Any],
    extracted: ExtractedRequest,
    decision: Decision,
    email_id: int,
    message_id: str,
    limits: safety.RunLimits,
    tokens_used: int,
) -> bool:
    if decision.action == "NO_ACTION":
        _log_step(email_id, "act", "policy.NO_ACTION", "logged_only", tokens_used)
        return True
    if decision.action == "IGNORE_AND_FLAG":
        _log_step(
            email_id,
            "act",
            "policy.IGNORE_AND_FLAG",
            "flagged_without_reply",
            tokens_used,
            {"reason": decision.reason},
        )
        return True
    if decision.action == "NEED_APPROVAL":
        return _create_approval(
            mail,
            extracted,
            decision,
            email_id,
            message_id,
            limits,
            tokens_used,
        )
    if decision.action == "ASK_CLARIFICATION":
        return _send_reply(
            mail,
            message_id,
            email_id,
            "Clarification needed",
            _clarification(extracted, decision),
            "clarification",
            limits,
            tokens_used,
        )
    if decision.action == "SUGGEST_ALTERNATIVES":
        return _send_reply(
            mail,
            message_id,
            email_id,
            "Alternative meeting times",
            _suggestion_text(decision),
            "alternatives",
            limits,
            tokens_used,
        )
    if decision.action == "AUTO_BOOK":
        return _auto_book(
            mail,
            extracted,
            decision,
            email_id,
            message_id,
            limits,
            tokens_used,
        )
    raise ValueError(f"Unsupported policy action: {decision.action}")


def run_once() -> list[Decision]:
    limits = safety.RunLimits()
    tokens_used = 0
    decisions: list[Decision] = []
    if not _can_continue(limits):
        _log_step(
            None,
            "run",
            "safety.RunLimits",
            "stopped",
            tokens_used,
            {"reason": "kill switch or run limit"},
        )
        return decisions

    db.init_db(db.DB_PATH)
    INBOX_PATH.mkdir(parents=True, exist_ok=True)
    for path in sorted(INBOX_PATH.glob("*.eml")):
        if not _can_continue(limits):
            _log_step(
                None,
                "run",
                "safety.RunLimits",
                "stopped",
                tokens_used,
                {"reason": "kill switch or run limit"},
            )
            break

        current_step = "read"
        email_id: int | None = None
        message_key = ""
        llm_call_in_progress = False
        try:
            mail = read_eml(path)
            message_key = _message_key(path, str(mail.get("message_id") or ""))
            existing = db.get_email_by_message_id(message_key, db_path=db.DB_PATH)
            if existing and existing["status"] == "processed":
                email_id = int(existing["id"])
                _log_step(
                    email_id,
                    "read",
                    "db.get_email_by_message_id",
                    "skipped_already_processed",
                    tokens_used,
                    {"message_id": message_key},
                )
                continue
            if not _can_continue(limits):
                break

            email_date = mail.get("date")
            received_at = (
                email_date.isoformat()
                if isinstance(email_date, datetime)
                else datetime.now(timezone.utc).isoformat(timespec="seconds")
            )
            if existing:
                email_id = int(existing["id"])
            else:
                email_id = db.insert_email(
                    message_key,
                    str(mail.get("sender") or ""),
                    str(mail.get("subject") or ""),
                    str(mail.get("visible_text") or ""),
                    received_at,
                    db_path=db.DB_PATH,
                )
            db.mark_email_status(email_id, "processing", db_path=db.DB_PATH)
            _log_step(
                email_id,
                "read",
                "mailreader.read_eml",
                "email_loaded",
                tokens_used,
                {"message_id": message_key, "source_file": path.name},
            )

            if not _can_continue(limits):
                break
            current_step = "extract"
            llm_call_in_progress = True
            extracted = llm.extract_request(mail)
            tokens_used += llm.get_last_tokens_used()
            llm_call_in_progress = False
            extraction_failed = "failed" in extracted.notes.casefold()
            limits.record_llm_result(not extraction_failed)
            _log_step(
                email_id,
                current_step,
                "llm.extract_request",
                "failed" if extraction_failed else "extracted",
                tokens_used,
            )
            if not _can_continue(limits):
                db.mark_email_status(email_id, "failed", db_path=db.DB_PATH)
                break

            current_step = "decide"
            decision = policy.decide(mail, extracted, safety.load_allowlist(), datetime.now(_IST))
            decisions.append(decision)
            _log_step(
                email_id,
                current_step,
                "policy.decide",
                decision.action,
                tokens_used,
                {"reason": decision.reason},
            )

            if not _can_continue(limits):
                break
            current_step = "act"
            completed = _apply_decision(
                mail,
                extracted,
                decision,
                email_id,
                message_key,
                limits,
                tokens_used,
            )
            if completed:
                db.mark_email_status(email_id, "processed", db_path=db.DB_PATH)
            else:
                db.mark_email_status(email_id, "failed", db_path=db.DB_PATH)
                if safety.is_killed() or not limits.can_continue():
                    break
        except Exception as exc:
            if llm_call_in_progress:
                tokens_used += llm.get_last_tokens_used()
                limits.record_llm_result(False)
            _log_step(
                email_id,
                current_step,
                "agent.email_step",
                "error",
                tokens_used,
                {
                    "message_id": message_key,
                    "error_type": type(exc).__name__,
                    "error": safety.redact_secrets(str(exc)),
                },
            )
            if email_id is not None:
                db.mark_email_status(email_id, "failed", db_path=db.DB_PATH)
            if safety.is_killed() or not limits.can_continue():
                break
    return decisions


def _event_conflicts(start: datetime, end: datetime) -> bool:
    buffer = timedelta(minutes=10)
    for event in db.list_events(db_path=db.DB_PATH):
        event_start = availability._as_ist(event["start"])
        event_end = availability._as_ist(event["end"])
        if start < event_end + buffer and end > event_start - buffer:
            return True
    return False


def execute_approved(approval_id: int) -> bool:
    db.init_db(db.DB_PATH)
    tokens_used = 0
    limits = safety.RunLimits()
    pending = next(
        (
            item
            for item in db.list_pending_approvals(db_path=db.DB_PATH)
            if item["id"] == approval_id
        ),
        None,
    )
    if pending is None:
        _log_step(None, "approval", "db.list_pending_approvals", "not_pending", tokens_used)
        return False

    email_id = int(pending["email_id"])
    try:
        proposal = json.loads(pending["proposed_json"])
        if proposal.get("intent") not in ("schedule", "other"):
            _log_step(
                email_id,
                "approval",
                "policy.approved_action",
                "unsupported",
                tokens_used,
                {"approval_id": approval_id, "intent": proposal.get("intent")},
            )
            return False
        if not proposal.get("start") or not proposal.get("end"):
            _log_step(
                email_id,
                "approval",
                "policy.approved_action",
                "missing_slot",
                tokens_used,
                {"approval_id": approval_id},
            )
            return False

        start = availability._as_ist(proposal["start"])
        end = availability._as_ist(proposal["end"])
        if start <= datetime.now(_IST) or end <= start or _event_conflicts(start, end):
            _log_step(
                email_id,
                "approval",
                "availability.check_approved_slot",
                "slot_invalid_or_busy",
                tokens_used,
                {"approval_id": approval_id},
            )
            return False
        if not _can_continue(limits):
            _log_step(email_id, "approval", "safety.RunLimits", "stopped", tokens_used)
            return False

        sender = str(proposal.get("original_from") or "")
        title = str(proposal.get("title") or "Meeting")
        attendees = proposal.get("attendees") or [sender]
        subject = f"Confirmed: {title}"
        body = (
            f"Your meeting '{title}' is confirmed for "
            f"{start.strftime('%A, %d %B %Y at %H:%M IST')}."
        )
        outbound = {
            "original_from": sender,
            "to": sender,
            "subject": subject,
            "body": body,
            "attachments": [],
        }
        if not safety.check_outbound(outbound):
            _log_step(
                email_id,
                "approval",
                "safety.check_outbound",
                "blocked",
                tokens_used,
                {"approval_id": approval_id},
            )
            return False
        if not _claim_action(limits):
            _log_step(email_id, "approval", "safety.RunLimits.record_action", "stopped", tokens_used)
            return False
        event_id = db.insert_event(
            title,
            start.isoformat(),
            end.isoformat(),
            ", ".join(str(attendee) for attendee in attendees),
            f"agent:approval:{approval_id}",
            db_path=db.DB_PATH,
        )
        _log_step(
            email_id,
            "approval",
            "db.insert_event",
            "event_inserted",
            tokens_used,
            {"approval_id": approval_id, "event_id": event_id},
        )
        if not any(event["id"] == event_id for event in db.list_events(db_path=db.DB_PATH)):
            raise RuntimeError("Approved calendar event could not be verified")
        if safety.is_killed():
            _log_step(email_id, "approval", "db.decide_approval", "stopped", tokens_used)
            return False
        if not db.decide_approval(
            approval_id,
            "approved",
            db_path=db.DB_PATH,
        ):
            raise RuntimeError("Approval was no longer pending")

        message_id = str(proposal.get("message_id") or f"approval-{approval_id}")
        if not safety.is_killed():
            path = _write_outbox(
                message_id,
                "confirmation",
                sender,
                subject,
                body,
            )
            _log_step(
                email_id,
                "approval",
                "outbox.write_text",
                "confirmation_written",
                tokens_used,
                {"approval_id": approval_id, "outbox_file": path.name},
            )
        return True
    except Exception as exc:
        _log_step(
            email_id,
            "approval",
            "agent.execute_approved",
            "error",
            tokens_used,
            {
                "approval_id": approval_id,
                "error_type": type(exc).__name__,
                "error": safety.redact_secrets(str(exc)),
            },
        )
        return False


def watch(poll_seconds: int = 5) -> None:
    while not safety.is_killed():
        run_once()
        for _ in range(poll_seconds):
            if safety.is_killed():
                return
            time.sleep(1)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--watch", action="store_true")
    args = parser.parse_args()
    if args.watch:
        watch()
    else:
        run_once()


if __name__ == "__main__":
    main()
