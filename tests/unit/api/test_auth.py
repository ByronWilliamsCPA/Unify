"""Tests for the optional API key."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.unit.api.conftest import VALID

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi.testclient import TestClient

    from tests.unit.api.conftest import StubService

pytestmark = pytest.mark.security

KEY = "correct-horse"


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-API-Key": ""},
        {"X-API-Key": "correct-hors"},
        {"X-API-Key": f"{KEY}x"},
        {"X-API-Key": "cl\u00e9".encode()},
    ],
    ids=["none", "empty", "short", "long", "non-ascii"],
)
def test_request_without_the_key_is_refused(
    make_client: Callable[..., TestClient],
    service: StubService,
    headers: dict[str, str | bytes],
) -> None:
    client = make_client(api_key=KEY)

    response = client.post("/v1/process", json=VALID, headers=headers)

    assert response.status_code == 401
    assert response.json()["error_code"] == "UNAUTHORIZED"
    assert response.headers["WWW-Authenticate"] == "API-Key"
    assert service.jobs == []


def test_status_is_guarded_too(
    make_client: Callable[..., TestClient], service: StubService
) -> None:
    client = make_client(api_key=KEY)

    assert client.get("/v1/status/t-1").status_code == 401
    assert service.lookups == []


@pytest.mark.parametrize("key", [KEY, "cl\u00e9-secr\u00e8te"])
def test_request_with_the_key_is_accepted(
    make_client: Callable[..., TestClient], key: str
) -> None:
    client = make_client(api_key=key)

    response = client.post(
        "/v1/process", json=VALID, headers={"X-API-Key": key.encode()}
    )

    assert response.status_code == 200


@pytest.mark.parametrize("path", ["/health", "/health/live", "/health/ready"])
def test_health_needs_no_key(make_client: Callable[..., TestClient], path: str) -> None:
    assert make_client(api_key=KEY).get(path).status_code == 200


def test_openapi_names_the_header(make_client: Callable[..., TestClient]) -> None:
    schema = make_client(api_key=KEY).get("/openapi.json").json()

    schemes = schema["components"]["securitySchemes"].values()
    assert [scheme["name"] for scheme in schemes] == ["X-API-Key"]
