import json
import logging
import re
import sys
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import IO, Any
from urllib.parse import quote, quote_plus

from app.request_context import get_request_id

VALID_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
REDACTED = "[REDACTED]"
# Itne chhote secret ko literal replace karne se normal text bigad jata hai.
MIN_SECRET_LENGTH = 4
# LogRecord ke extra fields jo JSON me jaate hain (aur kuch nahi).
EXTRA_FIELDS = (
    "method",
    "path",
    "status",
    "duration_ms",
    "run_id",
    "tenant_id",
    "deleted",
    "job",
    "outcome",
    "examined",
    "processed",
    "skipped",
    "failed",
    "duration_s",
)

_KEY_VALUE = re.compile(
    r"(?i)\b(password|passwd|secret|token|api[_-]?key|authorization|x-admin-token)"
    r"(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)"
)
_URL_PASSWORD = re.compile(r"(://[^:/@\s]+:)[^@\s]+(@)")


class Redactor:
    """Log text se secrets hataata hai: known values aur password-jaise pattern."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        values: set[str] = set()
        for secret in secrets:
            if len(secret) >= MIN_SECRET_LENGTH:
                values.update({secret, quote(secret, safe=""), quote_plus(secret)})
        # Lambe secret pehle, taaki chhota hissa lambe ko tod na de.
        self._values = sorted(values, key=len, reverse=True)

    def __call__(self, text: str) -> str:
        for value in self._values:
            text = text.replace(value, REDACTED)
        text = _URL_PASSWORD.sub(rf"\1{REDACTED}\2", text)
        return _KEY_VALUE.sub(rf"\1\2{REDACTED}", text)


class JsonFormatter(logging.Formatter):
    """Har log line ek JSON object: time, level, logger, message, request_id."""

    def __init__(self, redact: Redactor) -> None:
        super().__init__()
        self._redact = redact

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": get_request_id(),
        }
        for field in EXTRA_FIELDS:
            if hasattr(record, field):
                payload[field] = getattr(record, field)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        cleaned = {
            key: self._redact(value) if isinstance(value, str) else value
            for key, value in payload.items()
        }
        return json.dumps(cleaned, default=str)


def configure_logging(
    level: str,
    secrets: Iterable[str] = (),
    stream: IO[str] | None = None,
) -> None:
    """Root logger ko JSON, redaction aur LOG_LEVEL ke saath set karta hai.

    Dobara chalane par pehle wala handler badal jata hai (duplicate lines nahi).
    """
    if level.upper() not in VALID_LEVELS:
        raise ValueError(f"LOG_LEVEL must be one of {', '.join(VALID_LEVELS)}")
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(JsonFormatter(Redactor(secrets)))
    handler.set_name("app-json")
    root = logging.getLogger()
    for existing in list(root.handlers):
        if existing.get_name() == "app-json":
            root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level.upper())
    # uvicorn ke logs bhi isi handler se jayein. Access log hamara middleware likhta
    # hai (bina query string ke), isliye uvicorn ka apna band.
    for name in ("uvicorn", "uvicorn.error"):
        uv = logging.getLogger(name)
        uv.handlers.clear()
        uv.propagate = True
    access = logging.getLogger("uvicorn.access")
    access.handlers.clear()
    access.disabled = True
