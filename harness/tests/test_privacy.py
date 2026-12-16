"""Keys never reach what is shown to the user or written to the logs."""

from __future__ import annotations

import logging
import sys

import pytest

from opendive import privacy
from opendive.planner import PlannerError

FAKE_HELD = "zz-held-0123456789abcdef"  # a key OPENDIVE holds, in no known key shape


@pytest.fixture(autouse=True)
def _held_key(monkeypatch):
    monkeypatch.setattr(privacy, "_SECRETS", set())
    privacy.remember_secret(FAKE_HELD)


@pytest.mark.parametrize(
    "text",
    [
        "Incorrect API key provided: sk-proj-Ab3dEf6hIj9kLm2nOp5qRs8t",
        "Error code: 401 - {'error': {'message': 'invalid x-api-key: sk-ant-api03-Zx9Yw8Vu7Ts6Rq5Po4Nm'}}",
        "upstream said: Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0",
        "GET https://gateway.example/v1/models?key=AbCdEf123456&alt=json failed",
        '{"api_key": "plain-text-value-1234"}',
        "token rejected: Q7wErTy8UiOp9AsDfGh0JkLzXcVbNm12345",
        f"connection reset while sending {FAKE_HELD}",
    ],
)
def test_keys_are_hidden(text):
    shown = privacy.redact(text)
    assert privacy.REDACTED in shown
    for secret in ("sk-proj-Ab3d", "sk-ant-api03", "eyJhbGci", "AbCdEf123456", "plain-text-value", "Q7wErTy8", FAKE_HELD):
        assert secret not in shown


def test_keys_from_the_environment_are_hidden(monkeypatch):
    monkeypatch.setenv("SOMEPROVIDER_API_KEY", "lowercase-and-hex-0a1b2c3d")
    assert "0a1b2c3d" not in privacy.redact("refused lowercase-and-hex-0a1b2c3d")


@pytest.mark.parametrize(
    "text",
    [
        "Pressed key: Command+Shift+G in Finder",
        "model claude-haiku-5-5 not found",
        "commit 2b76087e4f1c9a3d5b6e7f8091a2b3c4d5e6f708 is pure hex",
        "task 3f2b8c1e-9d4a-4f6b-8e2c-1a7d5b9c0e3f finished",
        "cannot reach http://127.0.0.1:11434/v1",
        "Создай напоминание «записать видео» на пятницу",
        "",
    ],
)
def test_ordinary_text_is_untouched(text):
    assert privacy.redact(text) == text


def test_planner_errors_carry_no_key():
    error = PlannerError("bad request: invalid key sk-or-v1-Ab12Cd34Ef56Gh78Ij90")
    assert "sk-or-v1" not in str(error)
    assert privacy.REDACTED in str(error)


def test_log_lines_and_tracebacks_carry_no_key():
    formatter = privacy.RedactingFormatter("%(levelname)s %(message)s")
    try:
        raise ValueError("provider said: Bearer Ab12Cd34Ef56Gh78Ij90Kl")
    except ValueError:
        record = logging.LogRecord("t", logging.ERROR, __file__, 1, "failed with %s", (FAKE_HELD,), sys.exc_info())
    line = formatter.format(record)
    assert FAKE_HELD not in line and "Ab12Cd34" not in line
    assert "ValueError" in line
