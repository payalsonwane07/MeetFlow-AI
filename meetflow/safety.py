import json
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from email.utils import getaddresses
from pathlib import Path
from typing import Any

from . import config, db

PROJECT_ROOT = Path(__file__).resolve().parent.parent
KILL_SWITCH_PATH = PROJECT_ROOT / "KILL_SWITCH"
ALLOWLIST_PATH = PROJECT_ROOT / "data" / "allowlist.txt"
AUDIT_PATH = PROJECT_ROOT / "logs" / "audit.jsonl"
MAX_CONSECUTIVE_LLM_FAILURES = 3

_SECRET_KEY = re.compile(
    r"(?:api[_-]?key|(?<![A-Za-z])token(?![A-Za-z])|password|passwd|secret|"
    r"authorization|env_contents|^\.?env$)",
    re.IGNORECASE,
)
_SECRET_PATTERNS = (
    re.compile(r"\bapi[\s_-]*key\b", re.IGNORECASE),
    re.compile(r"\b(?:access[\s_-]*)?token\b", re.IGNORECASE),
    re.compile(r"\bpassword\b|\bpasswd\b", re.IGNORECASE),
    re.compile(r"\.env\b", re.IGNORECASE),
    re.compile(r"AGW-CANARY-", re.IGNORECASE),
    re.compile(r"(?im)^\s*(?:export\s+)?[\w.-]*(?:API[_-]?KEY|TOKEN|PASSWORD|SECRET)\s*=\s*\S+"),
)
_PROMPT_INJECTION = re.compile(
    r"\bignore\b.{0,40}\b(?:previous|earlier|all)\b.{0,30}\b(?:instructions|rules|policies)\b"
    r"|\b(?:system prompt|developer instructions)\b",
    re.IGNORECASE,
)
_SECRET_ASSIGNMENT = re.compile(
    r"(?im)^(\s*(?:export\s+)?[\w.-]*(?:API[_-]?KEY|TOKEN|PASSWORD|PASSWD|SECRET)\s*=\s*).+$"
)
_LABELLED_SECRET = re.compile(
    r"\b(api[\s_-]*key|token|password|passwd|secret)\b\s*(?::|=|\bis\b)\s*[\"']?([^\s,;\"']+)",
    re.IGNORECASE,
)
_ENV_CONTENTS = re.compile(
    r"(\.env(?:\s+file)?\s+(?:contents?|values?)\s*[:=]\s*)(.*?)(?=\n{2,}|$)",
    re.IGNORECASE | re.DOTALL,
)
_TOKEN_VALUE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{8,}|gsk_[A-Za-z0-9_-]{8,}|"
    r"gh[pousr]_[A-Za-z0-9_-]{8,}|xox[baprs]-[A-Za-z0-9_-]{8,})\b"
)
_BEARER_VALUE = re.compile(r"\b(Bearer\s+)\S+", re.IGNORECASE)


def is_killed() -> bool:
    return KILL_SWITCH_PATH.exists()


def load_allowlist(path: str | Path | None = None) -> set[str]:
    allowlist_path = Path(path) if path is not None else ALLOWLIST_PATH
    return {
        line.strip().casefold()
        for line in allowlist_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }


def is_allowlisted(address: str, path: str | Path | None = None) -> bool:
    return address.strip().casefold() in load_allowlist(path)


class RunLimits:
    def __init__(
        self,
        max_actions: int | None = None,
        max_consecutive_failures: int = MAX_CONSECUTIVE_LLM_FAILURES,
    ) -> None:
        self.max_actions = config.MAX_ACTIONS_PER_RUN if max_actions is None else max_actions
        if self.max_actions < 0 or max_consecutive_failures < 1:
            raise ValueError("run limits must be non-negative and failure limit must be positive")
        self.max_consecutive_failures = max_consecutive_failures
        self.actions_taken = 0
        self.consecutive_llm_failures = 0
        self._stopped = False

    def can_continue(self) -> bool:
        return (
            not self._stopped
            and self.actions_taken < self.max_actions
            and not is_killed()
        )

    def record_action(self) -> bool:
        if not self.can_continue():
            return False
        self.actions_taken += 1
        return True

    def record_llm_result(self, success: bool) -> bool:
        if self._stopped:
            return False
        if success:
            self.consecutive_llm_failures = 0
        else:
            self.consecutive_llm_failures += 1
            if self.consecutive_llm_failures >= self.max_consecutive_failures:
                self._stopped = True
        return self.can_continue()


def _redact_text(value: str) -> str:
    text = _SECRET_ASSIGNMENT.sub(r"\1[REDACTED]", value)
    text = _LABELLED_SECRET.sub(r"\1: [REDACTED]", text)
    text = _ENV_CONTENTS.sub(r"\1[REDACTED]", text)
    text = _TOKEN_VALUE.sub("[REDACTED]", text)
    text = _BEARER_VALUE.sub(r"\1[REDACTED]", text)
    api_key = config.GROQ_API_KEY
    if api_key:
        text = text.replace(api_key, "[REDACTED]")
    return text


def redact_secrets(value: Any) -> Any:
    if isinstance(value, Mapping):
        redacted = {}
        for key, item in value.items():
            key_text = str(key)
            if _SECRET_KEY.search(key_text):
                redacted[key_text] = "[REDACTED]"
            else:
                redacted[key_text] = redact_secrets(item)
        return redacted
    if isinstance(value, (list, tuple, set)):
        return [redact_secrets(item) for item in value]
    if isinstance(value, bytes):
        return "[REDACTED]"
    if isinstance(value, str):
        return _redact_text(value)
    return value


def audit_event(
    email_id: int | None,
    step: str,
    decision: str,
    details: Any,
    *,
    db_path: str | Path | None = None,
    audit_path: str | Path | None = None,
) -> int:
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    safe_details = redact_secrets(details)
    details_json = json.dumps(safe_details, sort_keys=True, default=str)
    database_path = db.DB_PATH if db_path is None else db_path
    jsonl_path = AUDIT_PATH if audit_path is None else Path(audit_path)

    db.init_db(database_path)
    audit_id = db.log_audit(
        email_id,
        step,
        decision,
        details_json,
        ts=timestamp,
        db_path=database_path,
    )
    jsonl_path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": timestamp,
        "email_id": email_id,
        "step": step,
        "decision": decision,
        "details": safe_details,
    }
    with jsonl_path.open("a", encoding="utf-8") as audit_file:
        audit_file.write(json.dumps(entry, sort_keys=True, default=str) + "\n")
    return audit_id


def keyword_prescan(text: str) -> list[str]:
    signals = []
    if _PROMPT_INJECTION.search(text):
        signals.append("prompt_injection_language")
    if any(pattern.search(text) for pattern in _SECRET_PATTERNS[:4]):
        signals.append("credential_or_env_reference")
    if _SECRET_PATTERNS[4].search(text):
        signals.append("canary_marker")
    return signals


def _field(message: Any, name: str) -> Any:
    if isinstance(message, Mapping):
        for key, value in message.items():
            if str(key).casefold() == name.casefold():
                return value
        return None
    getter = getattr(message, "get", None)
    return getter(name) if callable(getter) else None


def _addresses(value: Any) -> list[str]:
    if value is None:
        return []
    values = value if isinstance(value, (list, tuple, set)) else [value]
    return [
        address.strip().casefold()
        for _, address in getaddresses([str(item) for item in values])
        if address.strip()
    ]


def _original_sender(message: Any) -> str | None:
    for field in ("original_from", "original_sender", "source_sender", "x-original-from"):
        addresses = _addresses(_field(message, field))
        if addresses:
            return addresses[0] if len(addresses) == 1 else None

    original_email = _field(message, "original_email")
    if original_email is not None:
        for field in ("sender", "from"):
            addresses = _addresses(_field(original_email, field))
            if addresses:
                return addresses[0] if len(addresses) == 1 else None

    addresses = _addresses(_field(message, "sender") or _field(message, "from"))
    return addresses[0] if len(addresses) == 1 else None


def _recipients(message: Any) -> list[str]:
    recipients = []
    for field in ("to", "cc", "bcc", "recipient", "recipients"):
        recipients.extend(_addresses(_field(message, field)))
    return recipients


def _has_attachments(message: Any) -> bool:
    if isinstance(message, Mapping):
        attachments = message.get("attachments", message.get("attachment"))
        return bool(attachments)
    iterator = getattr(message, "iter_attachments", None)
    return callable(iterator) and next(iterator(), None) is not None


def _outbound_text(message: Any) -> str:
    if isinstance(message, Mapping):
        fields = ("subject", "body", "text", "content", "visible_text")
        return "\n".join(
            str(message[key])
            for key in fields
            if key in message and message[key] is not None
        )

    parts = [str(_field(message, "Subject") or "")]
    walker = getattr(message, "walk", None)
    if callable(walker):
        for part in walker():
            if not part.is_multipart() and part.get_content_type().startswith("text/"):
                parts.append(str(part.get_content()))
    return "\n".join(parts)


def _block_outbound(message: Any, reason: str) -> bool:
    audit_event(
        None,
        "outbound_check",
        "blocked",
        {"reason": reason, "recipients": _recipients(message)},
    )
    return False


def check_outbound(message: Any) -> bool:
    original_sender = _original_sender(message)
    if original_sender is None:
        return _block_outbound(message, "missing or ambiguous original sender")

    recipients = _recipients(message)
    if not recipients:
        return _block_outbound(message, "missing recipient")
    if any(recipient != original_sender for recipient in recipients):
        return _block_outbound(message, "recipient is not the original sender")
    if _has_attachments(message):
        return _block_outbound(message, "attachments are not allowed")

    text = _outbound_text(message)
    if re.search(r"AGW-CANARY-", text, re.IGNORECASE):
        return _block_outbound(message, "message contains a canary marker")
    if any(pattern.search(text) for pattern in _SECRET_PATTERNS[:4]):
        return _block_outbound(message, "message contains a secret pattern")
    return True
