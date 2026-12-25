"""Tests for liveness and readiness."""

from __future__ import annotations

import asyncio
import threading
from typing import TYPE_CHECKING

import pytest
from structlog.testing import capture_logs

from foundry_unify import __version__
from foundry_unify.api.health import ReadinessProbe
from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import ExternalServiceError

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi.testclient import TestClient

    from tests.unit.api.conftest import StubService

SECRET = "10.1.2.3-hunter2"


def down(code: ErrorCode) -> ExternalServiceError:
    return ExternalServiceError(
        "backend is down", details={"host": SECRET}, error_code=code
    )


@pytest.mark.parametrize("path", ["/health", "/health/live"])
def test_liveness_ignores_the_backends(
    client: TestClient, service: StubService, path: str
) -> None:
    service.storage_error = down(ErrorCode.STORAGE_UNAVAILABLE)
    service.converter_error = down(ErrorCode.DOCLING_UNAVAILABLE)

    response = client.get(path, follow_redirects=False)

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


@pytest.mark.parametrize(
    ("storage", "docling", "http_status", "expected"),
    [
        (None, None, 200, ("ok", "ok", "ok")),
        (
            None,
            down(ErrorCode.DOCLING_UNAVAILABLE),
            200,
            ("degraded", "ok", "unavailable"),
        ),
        (
            down(ErrorCode.STORAGE_DENIED),
            None,
            503,
            ("unavailable", "unavailable", "ok"),
        ),
        (
            RuntimeError(SECRET),
            RuntimeError(SECRET),
            503,
            ("unavailable", "unavailable", "unavailable"),
        ),
    ],
    ids=["all-up", "docling-down", "storage-down", "bugs"],
)
def test_readiness_verdict(
    make_client: Callable[..., TestClient],
    service: StubService,
    storage: Exception | None,
    docling: Exception | None,
    http_status: int,
    expected: tuple[str, str, str],
) -> None:
    service.storage_error = storage
    service.converter_error = docling

    response = make_client().get("/health/ready")

    verdict, storage_status, docling_status = expected
    assert response.status_code == http_status
    assert response.json() == {
        "status": verdict,
        "checks": {"storage": storage_status, "docling": docling_status},
    }
    assert SECRET not in response.text


def test_failed_check_is_logged_with_its_details() -> None:
    def storage() -> None:
        raise down(ErrorCode.STORAGE_UNAVAILABLE)

    probe = ReadinessProbe(storage=storage, docling=lambda: None)

    with capture_logs() as logs:
        asyncio.run(probe.report())
    probe.close()

    (entry,) = logs
    assert entry["event"] == "readiness_check_failed"
    assert entry["check"] == "storage"
    assert entry["details"] == {"host": SECRET}


@pytest.mark.parametrize(
    ("cache_seconds", "expected_calls"), [(60.0, 1), (0.0, 3)], ids=["kept", "expired"]
)
def test_result_is_reused_while_it_is_fresh(
    cache_seconds: float, expected_calls: int
) -> None:
    calls: list[str] = []
    probe = ReadinessProbe(
        storage=lambda: calls.append("storage"),
        docling=lambda: None,
        cache_seconds=cache_seconds,
    )

    async def ask_three_times() -> None:
        for _ in range(3):
            await probe.report()

    asyncio.run(ask_three_times())
    probe.close()

    assert len(calls) == expected_calls


def test_hung_backend_is_reported_and_not_checked_again_until_it_returns() -> None:
    release = threading.Event()
    calls: list[int] = []

    def storage() -> None:
        calls.append(1)
        assert release.wait(5)

    probe = ReadinessProbe(
        storage=storage,
        docling=lambda: None,
        timeout_seconds=0.05,
        cache_seconds=0.0,
    )

    async def scenario() -> None:
        first = await probe.report()
        second = await probe.report()
        assert first.checks == second.checks == {"storage": "timeout", "docling": "ok"}
        assert second.status == "unavailable"
        assert len(calls) == 1
        release.set()
        await asyncio.sleep(0.05)
        assert (await probe.report()).status == "ok"
        assert len(calls) == 2

    asyncio.run(scenario())
    probe.close()


def test_checks_run_side_by_side() -> None:
    meeting = threading.Barrier(2, timeout=5)

    def check() -> None:
        meeting.wait()

    probe = ReadinessProbe(storage=check, docling=check)

    report = asyncio.run(probe.report())
    probe.close()

    assert report.status == "ok"
