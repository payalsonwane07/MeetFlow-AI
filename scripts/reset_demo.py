import shutil
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = PROJECT_ROOT / "data"
DEMO_EMAILS_PATH = DATA_PATH / "demo_emails"
INBOX_PATH = DATA_PATH / "inbox"
OUTBOX_PATH = DATA_PATH / "outbox"
DATABASE_PATH = DATA_PATH / "meetflow.db"
AUDIT_PATH = PROJECT_ROOT / "logs" / "audit.jsonl"
KILL_SWITCH_PATH = PROJECT_ROOT / "KILL_SWITCH"


def _remove_file(path: Path, label: str) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
        print(f"Removed {label}: {path.relative_to(PROJECT_ROOT)}")
    elif path.exists():
        raise IsADirectoryError(f"Expected a file, found a directory: {path}")
    else:
        print(f"No {label} found.")


def _clear_directory(path: Path, label: str) -> int:
    if path.is_symlink():
        raise RuntimeError(f"Refusing to clear a symlinked directory: {path}")
    if not path.exists():
        if label == "inbox":
            path.mkdir(parents=True)
        else:
            print(f"No {label} directory found.")
            return 0
    elif not path.is_dir():
        raise NotADirectoryError(f"Expected a directory: {path}")

    removed = 0
    for entry in path.iterdir():
        if entry.is_symlink() or entry.is_file():
            entry.unlink()
        elif entry.is_dir():
            shutil.rmtree(entry)
        else:
            entry.unlink()
        removed += 1
    print(f"Cleared {label}: removed {removed} item(s).")
    return removed


def reset_demo() -> None:
    for directory in (DATA_PATH, DEMO_EMAILS_PATH, INBOX_PATH, OUTBOX_PATH, PROJECT_ROOT / "logs"):
        if directory.is_symlink():
            raise RuntimeError(f"Refusing to use a symlinked directory: {directory}")
    if not DEMO_EMAILS_PATH.is_dir():
        raise FileNotFoundError(f"Demo email source folder not found: {DEMO_EMAILS_PATH}")
    demo_emails = sorted(DEMO_EMAILS_PATH.glob("*.eml"))
    if len(demo_emails) != 7 or any(not item.is_file() or item.is_symlink() for item in demo_emails):
        raise ValueError(f"Expected exactly 7 regular .eml files in {DEMO_EMAILS_PATH}")

    _remove_file(DATABASE_PATH, "database")
    _clear_directory(OUTBOX_PATH, "outbox")
    _remove_file(AUDIT_PATH, "audit log")
    _remove_file(KILL_SWITCH_PATH, "kill switch")

    _clear_directory(INBOX_PATH, "inbox")
    for email in demo_emails:
        destination = INBOX_PATH / email.name
        shutil.copy2(email, destination)
        print(f"Copied {email.name} to {destination.relative_to(PROJECT_ROOT)}")


if __name__ == "__main__":
    reset_demo()
