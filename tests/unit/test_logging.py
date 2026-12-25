"""Tests for the one log format shared by this service and its libraries."""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

import pytest
from structlog.contextvars import bound_contextvars

from foundry_unify.utils.logging import get_logger, setup_logging

if TYPE_CHECKING:
    from collections.abc import Iterator

SERVER_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")


@pytest.fixture(autouse=True)
def _restore_server_loggers() -> Iterator[None]:
    loggers = [logging.getLogger(name) for name in SERVER_LOGGERS]
    saved = [(item, item.handlers[:], item.propagate, item.level) for item in loggers]
    yield
    for item, handlers, propagate, level in saved:
        item.handlers[:] = handlers
        item.propagate = propagate
        item.setLevel(level)


def json_lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def test_our_records_and_library_records_are_the_same_json(
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup_logging("INFO", json_logs=True)

    with bound_contextvars(correlation_id="abc"):
        get_logger("unify.test").info("ours", trace_id="t-1")
        logging.getLogger("some.library").warning("theirs %d", 7)

    ours, theirs = json_lines(capsys)
    assert ours["event"] == "ours"
    assert ours["trace_id"] == "t-1"
    assert theirs["event"] == "theirs 7"
    for line in (ours, theirs):
        assert line["correlation_id"] == "abc"
        assert line["logger"] in {"unify.test", "some.library"}
        assert line["level"] in {"info", "warning"}
        assert line["timestamp"].endswith("Z")


def test_timestamp_can_be_left_out(capsys: pytest.CaptureFixture[str]) -> None:
    setup_logging("INFO", json_logs=True, include_timestamp=False)

    get_logger("unify.test").info("event")

    assert "timestamp" not in json_lines(capsys)[0]


def test_level_applies_to_both_kinds(capsys: pytest.CaptureFixture[str]) -> None:
    setup_logging("WARNING", json_logs=True)

    get_logger("unify.test").info("quiet")
    logging.getLogger("some.library").info("quiet")
    get_logger("unify.test").warning("loud")

    assert [line["event"] for line in json_lines(capsys)] == ["loud"]


def test_calling_again_replaces_the_configuration(
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup_logging("INFO", json_logs=True)
    setup_logging("INFO", json_logs=True)

    get_logger("unify.test").info("once")

    assert len(json_lines(capsys)) == 1


@pytest.mark.security
@pytest.mark.parametrize("name", ["httpx", "httpcore", "urllib3", "google.auth"])
def test_libraries_that_log_urls_are_quiet_below_warning(
    capsys: pytest.CaptureFixture[str], name: str
) -> None:
    logging.getLogger("google").propagate = False
    setup_logging("DEBUG", json_logs=True)

    logging.getLogger(name).info("GET http://host/v1/result/task-id")
    logging.getLogger(name).warning("kept")

    assert [line["event"] for line in json_lines(capsys)] == ["kept"]


def test_server_loggers_are_taken_over(capsys: pytest.CaptureFixture[str]) -> None:
    access = logging.getLogger("uvicorn.access")
    access.addHandler(logging.NullHandler())
    access.propagate = False
    access.setLevel(logging.INFO)

    setup_logging("INFO", json_logs=True)
    access.info("GET /health")

    assert access.handlers == []
    assert json_lines(capsys)[0]["logger"] == "uvicorn.access"


def test_silenced_access_log_stays_silent(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # What ``uvicorn --no-access-log`` leaves behind.
    access = logging.getLogger("uvicorn.access")
    access.handlers.clear()
    access.propagate = False

    setup_logging("INFO", json_logs=True)
    access.info("GET /health")

    assert not access.hasHandlers()
    assert capsys.readouterr().out == ""


@pytest.mark.security
@pytest.mark.parametrize("json_logs", [True, False])
def test_tracebacks_do_not_show_local_variables(
    capsys: pytest.CaptureFixture[str], *, json_logs: bool
) -> None:
    setup_logging("INFO", json_logs=json_logs)

    def fail() -> None:
        document_text = "confidential " * 2
        msg = f"length {len(document_text)}"
        raise ValueError(msg)

    try:
        fail()
    except ValueError:
        get_logger("unify.test").exception("failed")

    output = capsys.readouterr().out
    assert "ValueError" in output
    assert "confidential confidential" not in output
