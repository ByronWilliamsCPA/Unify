"""Tests for the correlation id, response headers and last-resort error."""

from __future__ import annotations

import asyncio
import json
import threading
import uuid
from typing import TYPE_CHECKING

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.testclient import TestClient
from structlog.contextvars import get_contextvars
from structlog.testing import capture_logs

from foundry_unify.middleware.request_context import RequestContextMiddleware

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

    from starlette.types import ASGIApp, Message

pytestmark = pytest.mark.security


def build_app() -> FastAPI:
    app = FastAPI()

    @app.get("/context")
    def context() -> dict[str, str]:
        return dict(get_contextvars())

    @app.get("/page")
    def page() -> HTMLResponse:
        return HTMLResponse("<p>docs</p>")

    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError

    @app.get("/late-boom")
    def late_boom() -> StreamingResponse:
        def body() -> Iterator[bytes]:
            yield b"partial"
            raise RuntimeError

        return StreamingResponse(body())

    app.add_middleware(RequestContextMiddleware)
    return app


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(build_app()) as running:
        yield running


@pytest.mark.parametrize("header", ["X-Correlation-ID", "X-Request-ID"])
def test_callers_id_is_echoed_and_bound_for_the_handler(
    client: TestClient, header: str
) -> None:
    response = client.get("/context", headers={header: "run-7:step.2_a"})

    assert response.headers["X-Correlation-ID"] == "run-7:step.2_a"
    assert response.json() == {"correlation_id": "run-7:step.2_a"}


def test_correlation_header_wins_over_request_id(client: TestClient) -> None:
    response = client.get(
        "/context", headers={"X-Request-ID": "second", "X-Correlation-ID": "first"}
    )

    assert response.headers["X-Correlation-ID"] == "first"


@pytest.mark.parametrize(
    "value",
    ["", "a b", 'a","level":"crit', "<script>", "x" * 129, "\x1b[2J"],
    ids=["empty", "space", "json", "markup", "long", "escape"],
)
def test_unsafe_id_is_replaced_not_refused(client: TestClient, value: str) -> None:
    response = client.get("/context", headers={"X-Correlation-ID": value})

    assert response.status_code == 200
    given = response.headers["X-Correlation-ID"]
    assert given != value
    assert uuid.UUID(given)


def test_each_request_gets_its_own_id(client: TestClient) -> None:
    first = client.get("/context").headers["X-Correlation-ID"]

    assert client.get("/context").headers["X-Correlation-ID"] != first


@pytest.mark.parametrize("path", ["/context", "/missing", "/boom"])
def test_security_headers_are_on_every_response(client: TestClient, path: str) -> None:
    headers = client.get(path).headers

    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert headers["Cache-Control"] == "no-store"
    assert headers["Content-Security-Policy"].startswith("default-src 'none'")


def test_html_pages_are_left_able_to_load_their_scripts(client: TestClient) -> None:
    headers = client.get("/page").headers

    assert "Content-Security-Policy" not in headers
    assert headers["X-Content-Type-Options"] == "nosniff"


def test_unhandled_error_is_logged_and_answered(client: TestClient) -> None:
    with capture_logs() as logs:
        response = client.get("/boom", headers={"X-Correlation-ID": "abc"})

    assert response.status_code == 500
    assert response.json()["error_code"] == "INTERNAL_ERROR"
    assert response.json()["correlation_id"] == "abc"
    assert response.headers["X-Correlation-ID"] == "abc"
    assert [entry["event"] for entry in logs] == ["unhandled_error"]


def test_failure_after_the_response_began_is_raised_to_the_server(
    client: TestClient,
) -> None:
    with pytest.raises(RuntimeError):
        client.get("/late-boom")


async def cancel_request(app: ASGIApp, ready: threading.Event) -> list[Message]:
    """Run one GET and cancel its task once ``ready``, as uvicorn does at shutdown."""
    sent: list[Message] = []
    requested = False

    async def receive() -> Message:
        nonlocal requested
        if requested:
            await asyncio.Event().wait()
        requested = True
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/slow",
        "raw_path": b"/slow",
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 80),
    }
    task = asyncio.create_task(app(scope, receive, send))
    assert await asyncio.to_thread(ready.wait, 10)
    task.cancel()
    await task
    return sent


def test_request_cut_off_by_shutdown_is_answered_as_retryable() -> None:
    entered = threading.Event()
    release = threading.Event()
    app = FastAPI()

    # A plain function, so it runs in a worker thread as the /v1 routes do.
    @app.get("/slow")
    def slow(request: Request) -> None:
        request.state.trace_id = "t-1"
        entered.set()
        release.wait(10)

    app.add_middleware(RequestContextMiddleware)

    async def scenario() -> list[Message]:
        try:
            return await cancel_request(app, entered)
        finally:
            release.set()

    start, body = asyncio.run(scenario())

    assert start["status"] == 503
    assert (b"retry-after", b"30") in start["headers"]
    answer = json.loads(body["body"])
    assert answer["error_code"] == "SHUTTING_DOWN"
    assert answer["retryable"] is True
    assert answer["trace_id"] == "t-1"
    assert answer["correlation_id"]


def test_request_cancelled_after_the_response_began_stays_cancelled() -> None:
    begun = threading.Event()
    app = FastAPI()

    @app.get("/slow")
    async def slow() -> StreamingResponse:
        async def body() -> AsyncIterator[bytes]:
            yield b"partial"
            begun.set()
            await asyncio.sleep(10)

        return StreamingResponse(body())

    app.add_middleware(RequestContextMiddleware)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cancel_request(app, begun))
