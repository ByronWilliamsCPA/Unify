"""Outermost middleware: correlation id, response headers and the last-resort errors.

It is written against ASGI directly, because it has to cover responses that Starlette's
own error handling produces, and because ``BaseHTTPMiddleware`` would run the endpoint
in a separate task.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from typing import TYPE_CHECKING, Final

from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from structlog.contextvars import bound_contextvars

from foundry_unify.api.errors import error_response
from foundry_unify.core.errors import ErrorCode
from foundry_unify.utils.logging import get_logger

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

CORRELATION_ID_HEADER: Final = "X-Correlation-ID"

_ACCEPTED_ID_HEADERS = (CORRELATION_ID_HEADER, "X-Request-ID")
_SAFE_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}")

_SECURITY_HEADERS: Final = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}
_CONTENT_SECURITY_POLICY = "default-src 'none'; frame-ancestors 'none'"

logger = get_logger(__name__)


class RequestContextMiddleware:
    """Gives every request a correlation id and every response its headers.

    Args:
        app (ASGIApp): The next application in the stack.
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Handle one connection.

        Args:
            scope (Scope): ASGI connection scope.
            receive (Receive): Channel for request messages.
            send (Send): Channel for response messages.

        Raises:
            asyncio.CancelledError: Again, if the request was cancelled after the
                response had begun.
            Exception: Again, if the application failed after the response had begun, so
                that the server drops the connection.
        """
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        correlation_id = _correlation_id(Headers(scope=scope))
        request = Request(scope)
        request.state.correlation_id = correlation_id
        response_started = False

        async def send_with_headers(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                _set_headers(MutableHeaders(scope=message), correlation_id)
            await send(message)

        with bound_contextvars(correlation_id=correlation_id):
            try:
                await self._app(scope, receive, send_with_headers)
            except asyncio.CancelledError:
                # #ASSUME: concurrency: uvicorn cancels the requests that are still
                # running when its shutdown grace ends, and nothing else does.
                # #VERIFY: answer with a retryable error. It is not raised again:
                # this is the task's last act, and uvicorn would log it as a crash.
                if response_started:
                    raise
                logger.warning("request_cut_off_by_shutdown", method=request.method)
                response = error_response(request, ErrorCode.SHUTTING_DOWN)
                await response(scope, receive, send_with_headers)
            except Exception:
                logger.exception("unhandled_error", method=request.method)
                if response_started:
                    raise
                response = error_response(request, ErrorCode.INTERNAL_ERROR)
                await response(scope, receive, send_with_headers)


def _correlation_id(headers: Headers) -> str:
    """Take over the caller's id, or make one up.

    The id is echoed and written to every log line, so only short values of harmless
    characters are accepted. Anything else is replaced, not refused: a bad id must not
    fail a request.

    Args:
        headers (Headers): Request headers.

    Returns:
        str: The id for this request.
    """
    for name in _ACCEPTED_ID_HEADERS:
        value = headers.get(name)
        if value is not None and _SAFE_ID.fullmatch(value):
            return value
    return str(uuid.uuid4())


def _set_headers(headers: MutableHeaders, correlation_id: str) -> None:
    """Add the correlation id and the security headers to a response."""
    headers[CORRELATION_ID_HEADER] = correlation_id
    for name, value in _SECURITY_HEADERS.items():
        headers[name] = value
    # The interactive docs are the only HTML served. They load scripts from a CDN, which
    # this policy would block, and show nothing that a request can influence.
    if not headers.get("content-type", "").startswith("text/html"):
        headers["Content-Security-Policy"] = _CONTENT_SECURITY_POLICY
