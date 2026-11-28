from pathlib import Path

import pytest

from scripts.drip_emails import drip_emails


def test_drips_only_source_files_and_preserves_existing_inbox_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "demo_emails"
    inbox = tmp_path / "inbox"
    source.mkdir()
    inbox.mkdir()
    (source / "01.eml").write_text("demo message", encoding="utf-8")
    (source / "02.eml").write_text("second demo", encoding="utf-8")
    (inbox / "01.eml").write_text("existing inbox message", encoding="utf-8")
    (inbox / "not-an-email.txt").write_text("ignore", encoding="utf-8")
    sleeps: list[int] = []
    monkeypatch.setattr("scripts.drip_emails.time.sleep", sleeps.append)

    copied = drip_emails(source, inbox, interval_seconds=20)

    assert [path.name for path in copied] == ["01-1.eml", "02.eml"]
    assert [path.read_text(encoding="utf-8") for path in copied] == [
        "demo message",
        "second demo",
    ]
    assert (inbox / "01.eml").read_text(encoding="utf-8") == "existing inbox message"
    assert sleeps == [20]


def test_drip_rejects_missing_or_empty_source(
    tmp_path: Path,
) -> None:
    with pytest.raises(FileNotFoundError):
        drip_emails(tmp_path / "missing", tmp_path / "inbox", interval_seconds=0)

    empty_source = tmp_path / "empty"
    empty_source.mkdir()
    with pytest.raises(FileNotFoundError):
        drip_emails(empty_source, tmp_path / "inbox", interval_seconds=0)
