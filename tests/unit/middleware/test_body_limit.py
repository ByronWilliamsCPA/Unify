"""Tests for the request body limit."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from foundry_unify.middleware.body_limit import BodySizeLimitMiddleware

if TYPE_CHECKING:
    from collections.abc import Iterator

    from starlette.types import Message, Receive, Scope, Send

pytestmark = pytest.mark.security

LIMIT = 100


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = FastAPI()

    @app.post("/length")
    async def length(request: Request) -> int:
        return len(await request.body())

    app.add_middleware(BodySizeLimitMiddleware, max_bytes=LIMIT)
    with TestClient(app) as running:
        yield running


def chunks(total: int) -> Iterator[bytes]:
    """Send a body without declaring its length."""
    for start in range(0, total, 30):
        yield b"x" * min(30, total - start)


@pytest.mark.parametrize("size", [0, LIMIT])
def test_body_up_to_the_limit_is_read(client: TestClient, size: int) -> None:
    assert client.post("/length", content=b"x" * size).json() == size


def test_declared_length_above_the_limit_is_refused(client: TestClient) -> None:
    assert client.post("/length", content=b"x" * (LIMIT + 1)).status_code == 413


@pytest.mark.parametrize(("size", "status"), [(LIMIT, 200), (LIMIT + 1, 413)])
def test_streamed_body_is_counted(client: TestClient, size: int, status: int) -> None:
    assert client.post("/length", content=chunks(size)).status_code == status


def test_other_messages_pass_through_uncounted() -> None:
    delivered: list[str] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        delivered.append((await receive())["type"])

    async def receive() -> Message:
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        raise AssertionError(message)

    scope: Scope = {"type": "http", "headers": []}
    asyncio.run(BodySizeLimitMiddleware(app, LIMIT)(scope, receive, send))

    assert delivered == ["http.disconnect"]
