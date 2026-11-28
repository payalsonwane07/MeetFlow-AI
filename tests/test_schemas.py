import pytest
from pydantic import ValidationError

from meetflow.schemas import Decision, ExtractedRequest


def test_extracted_request_fields_and_defaults() -> None:
    request = ExtractedRequest(
        intent="schedule",
        title="Planning",
        sender_email="person@example.com",
        source_timezone="Europe/London",
        duration_minutes=45,
        confidence=0.8,
    )

    assert request.requested_date is None
    assert request.attendees == []
    assert request.duration_minutes == 45


@pytest.mark.parametrize("confidence", [-0.1, 1.1])
def test_confidence_must_be_between_zero_and_one(confidence: float) -> None:
    with pytest.raises(ValidationError):
        ExtractedRequest(
            intent="schedule",
            title="Planning",
            sender_email="person@example.com",
            confidence=confidence,
        )


@pytest.mark.parametrize("duration", [4, 481])
def test_duration_must_be_between_five_and_480_minutes(duration: int) -> None:
    with pytest.raises(ValidationError):
        ExtractedRequest(
            intent="schedule",
            title="Planning",
            sender_email="person@example.com",
            duration_minutes=duration,
        )


def test_decision_payload_defaults_to_empty_dict() -> None:
    decision = Decision(action="ASK_CLARIFICATION", reason="Missing time")

    assert decision.payload == {}
