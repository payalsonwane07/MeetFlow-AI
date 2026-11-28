import runpy
from pathlib import Path

import pytest
import requests

from meetflow import config


def test_check_models_reads_api_key_from_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "GROQ_API_KEY", "configured-test-key")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    captured: dict[str, str] = {}

    class Response:
        status_code = 200

        @staticmethod
        def json() -> dict[str, list[object]]:
            return {"data": []}

    def fake_get(url: str, headers: dict[str, str], timeout: int) -> Response:
        captured["url"] = url
        captured["authorization"] = headers["Authorization"]
        captured["timeout"] = str(timeout)
        return Response()

    monkeypatch.setattr(requests, "get", fake_get)
    script = Path(__file__).parent.parent / "check_models.py"
    runpy.run_path(str(script), run_name="__main__")

    assert captured["authorization"] == "Bearer configured-test-key"
    assert captured["url"] == "https://api.groq.com/openai/v1/models"
    assert captured["timeout"] == "20"
