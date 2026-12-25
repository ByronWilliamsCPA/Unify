"""Structured logging in one format for our own records and for libraries.

uvicorn, httpx and the Google clients log through the standard library. Their records
go through the same processors as ours, so a JSON log stream is JSON on every line and
every line written during a request carries its correlation id.
"""

from __future__ import annotations

import logging
import sys
from typing import TYPE_CHECKING, cast

import structlog
from structlog.stdlib import BoundLogger, ProcessorFormatter

if TYPE_CHECKING:
    from structlog.typing import Processor

_SERVER_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")

# These write request URLs below WARNING, which contain task ids and object names, and
# some of them add headers at DEBUG.
_QUIET_LOGGERS = ("httpx", "httpcore", "urllib3", "google")


def setup_logging(
    level: str = "INFO", *, json_logs: bool = False, include_timestamp: bool = True
) -> None:
    """Send every log record to standard output through one formatter.

    Calling it again replaces the earlier configuration. Handlers installed by others,
    such as a test runner's, are left alone.

    Args:
        level (str): Lowest level that is logged.
        json_logs (bool): Emit JSON lines instead of console output.
        include_timestamp (bool): Add a UTC timestamp to every record.
    """
    shared: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.StackInfoRenderer(),
    ]
    if include_timestamp:
        shared.append(structlog.processors.TimeStamper(fmt="iso", utc=True))

    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            *shared,
            ProcessorFormatter.wrap_for_formatter,
        ],
        wrapper_class=BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        ProcessorFormatter(
            foreign_pre_chain=shared,
            processors=[
                ProcessorFormatter.remove_processors_meta,
                *_renderers(json_logs=json_logs),
            ],
        )
    )
    root = logging.getLogger()
    for existing in list(root.handlers):
        if isinstance(existing.formatter, ProcessorFormatter):
            root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level)
    _adopt_library_loggers()


def _renderers(*, json_logs: bool) -> list[Processor]:
    """Choose the last processors, which turn a record into text.

    Neither choice prints local variables with a traceback. structlog's other
    formatters do, and those variables can hold document text and credentials.

    Args:
        json_logs (bool): Whether to render JSON.

    Returns:
        list[Processor]: The rendering processors.
    """
    if json_logs:
        return [
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ]
    return [
        structlog.dev.ConsoleRenderer(
            colors=sys.stdout.isatty(),
            exception_formatter=structlog.dev.plain_traceback,
        )
    ]


def _adopt_library_loggers() -> None:
    """Route library loggers to the root handler and quieten the talkative ones."""
    for name in _SERVER_LOGGERS:
        logger = logging.getLogger(name)
        # Follow our level, not the one the server set for itself.
        logger.setLevel(logging.NOTSET)
        # A logger that was silenced, as ``uvicorn --no-access-log`` does, has no
        # handlers and does not propagate. It is left that way.
        if logger.handlers:
            logger.handlers.clear()
            logger.propagate = True
    for name in _QUIET_LOGGERS:
        logger = logging.getLogger(name)
        logger.setLevel(logging.WARNING)
        # google-api-core stops propagation when nobody configured its logger first.
        logger.propagate = True


def get_logger(name: str) -> BoundLogger:
    """Return a structured logger.

    Args:
        name (str): Logger name, usually ``__name__``.

    Returns:
        BoundLogger: The logger.
    """
    return cast("BoundLogger", structlog.get_logger(name))
