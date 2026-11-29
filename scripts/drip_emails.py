import argparse
import shutil
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEMO_EMAILS_PATH = PROJECT_ROOT / "data" / "demo_emails"
INBOX_PATH = PROJECT_ROOT / "data" / "inbox"


def _destination_for(source: Path, inbox: Path) -> Path:
    destination = inbox / source.name
    suffix = 1
    while destination.exists():
        destination = inbox / f"{source.stem}-{suffix}{source.suffix}"
        suffix += 1
    return destination


def drip_emails(
    source_dir: str | Path = DEMO_EMAILS_PATH,
    inbox_dir: str | Path = INBOX_PATH,
    interval_seconds: int = 20,
) -> list[Path]:
    source = Path(source_dir)
    inbox = Path(inbox_dir)
    if not source.is_dir():
        raise FileNotFoundError(f"Demo email source folder not found: {source}")
    if interval_seconds < 0:
        raise ValueError("interval_seconds must be non-negative")

    email_files = sorted(source.glob("*.eml"))
    if not email_files:
        raise FileNotFoundError(f"No .eml files found in demo folder: {source}")

    inbox.mkdir(parents=True, exist_ok=True)
    copied: list[Path] = []
    for index, email_file in enumerate(email_files):
        destination = _destination_for(email_file, inbox)
        shutil.copy2(email_file, destination)
        copied.append(destination)
        print(f"Copied {email_file.name} to {destination}")
        if index < len(email_files) - 1:
            time.sleep(interval_seconds)
    return copied


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Copy demo emails into the inbox.")
    parser.add_argument(
        "--interval",
        type=int,
        default=20,
        help="Seconds to wait between emails (default: 20).",
    )
    args = parser.parse_args()
    drip_emails(interval_seconds=args.interval)
