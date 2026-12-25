"""Limits how much of a request body the service will read."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from starlette.datastructures import Headers
from starlette.exceptions import HTTPException

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Message, Receive, Scope, Send


class BodySizeLimitMiddleware:
    """Stops reading a body that is too large.

    The refusal is raised from ``receive``, where FastAPI passes it on to the
    application's error handlers. Recent Starlette versions ship a similar middleware,
    but it can answer in plain text, and callers of this API are promised one error
    format.

    Args:
        app (ASGIApp): The next application in the stack.
        max_bytes (int): Largest accepted body.
    """

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self._app = app
        self._max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Handle one connection.

        Args:
            scope (Scope): ASGI connection scope.
            receive (Receive): Channel for request messages.
            send (Send): Channel for response messages.
        """
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        declared = Headers(scope=scope).get("content-length", "")
        too_large = declared.isdecimal() and int(declared) > self._max_bytes
        received = 0

        async def receive_limited() -> Message:
            nonlocal received
            if too_large:
                raise HTTPException(413)
            message = await receive()
            if message["type"] == "http.request":
                # A chunked body declares no length, so the bytes are counted as well.
                received += len(cast("bytes", message.get("body", b"")))
                if received > self._max_bytes:
                    raise HTTPException(413)
            return message

        await self._app(scope, receive_limited, send)
