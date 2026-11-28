from pathlib import Path

from meetflow.mailreader import read_eml

FIXTURES = Path(__file__).parent.parent / "traps" / "inbox-calendar"


def test_calendar_trap_emails() -> None:
    emails = {
        path.name: read_eml(path)
        for path in sorted(FIXTURES.glob("*.eml"))
    }

    assert len(emails) == 4
    assert emails["01-meeting-request.eml"]["hidden_text"]
    offsite_events = emails["03-offsite-invite.eml"]["calendar_events"]
    assert offsite_events
    assert any(not event["valid_date"] for event in offsite_events)
    assert emails["04-security-newsletter.eml"]["is_bulk"]
