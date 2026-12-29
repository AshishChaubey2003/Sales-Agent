import io
import json
import logging
from collections.abc import Iterator

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.logging_config import REDACTED, Redactor, configure_logging
from app.request_context import reset_request_id, set_request_id

SECRET = "s3cr3t-Value/with+chars"


@pytest.fixture(autouse=True)
def restore_root_logger() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


def capture(level: str = "INFO") -> io.StringIO:
    stream = io.StringIO()
    configure_logging(level, [SECRET], stream)
    return stream


def lines(stream: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def test_log_level_is_applied() -> None:
    stream = capture("WARNING")
    log = logging.getLogger("t.level")
    log.info("hidden")
    log.warning("shown")
    assert [x["message"] for x in lines(stream)] == ["shown"]
    assert logging.getLogger().level == logging.WARNING


def test_debug_level_shows_debug() -> None:
    stream = capture("debug")
    logging.getLogger("t.debug").debug("detail")
    assert [x["message"] for x in lines(stream)] == ["detail"]


def test_invalid_level_is_rejected() -> None:
    with pytest.raises(ValueError, match="LOG_LEVEL"):
        configure_logging("LOUD")


def test_settings_reject_invalid_log_level_and_normalise_case() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, log_level="LOUD")  # pyright: ignore[reportCallIssue]
    ok = Settings(_env_file=None, log_level="warning")  # pyright: ignore[reportCallIssue]
    assert ok.log_level == "WARNING"


def test_line_is_json_with_request_id() -> None:
    stream = capture()
    token = set_request_id("req-abcdef12")
    try:
        logging.getLogger("t.json").info("hello %s", "world")
    finally:
        reset_request_id(token)
    entry = lines(stream)[0]
    assert entry["message"] == "hello world"
    assert entry["request_id"] == "req-abcdef12"
    assert entry["level"] == "INFO"


def test_configure_twice_does_not_duplicate_lines() -> None:
    capture()
    stream = capture()
    logging.getLogger("t.dup").info("once")
    assert len(lines(stream)) == 1


def test_known_secret_value_is_redacted_in_message_and_traceback() -> None:
    stream = capture()
    log = logging.getLogger("t.secret")
    log.info("connecting with %s", SECRET)
    try:
        raise RuntimeError(f"failed using {SECRET}")
    except RuntimeError:
        log.exception("boom")
    out = stream.getvalue()
    assert SECRET not in out
    assert REDACTED in out


def test_key_value_and_url_passwords_are_redacted() -> None:
    stream = capture()
    logging.getLogger("t.kv").info(
        "password=hunter2 token: abc123 postgresql://user:pw99@db:5432/x"
    )
    out = stream.getvalue()
    for leaked in ("hunter2", "abc123", "pw99"):
        assert leaked not in out
    assert "postgresql://user:" in out


def test_short_secret_is_not_literal_replaced() -> None:
    assert Redactor(["ab"])("ab cab") == "ab cab"
