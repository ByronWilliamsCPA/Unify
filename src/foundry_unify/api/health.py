"""Liveness and readiness.

The design spec has ``GET /health`` report docling-serve and storage. It is split in
two here. ``/health`` and ``/health/live`` answer from the process alone: a liveness
probe that fails when docling-serve is down would restart this service, which cannot
help. ``/health/ready`` checks the two backends.

Only storage decides readiness. Audio needs no docling-serve, so an outage there is
reported as ``degraded`` with status 200: taking the single replica out of service
would stop the audio track too, and document requests already get a retryable error.
"""

from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from typing import TYPE_CHECKING, Final, Literal, cast

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel

from foundry_unify import __version__
from foundry_unify.core.exceptions import ProjectBaseError
from foundry_unify.utils.logging import get_logger

if TYPE_CHECKING:
    from collections.abc import Callable
    from concurrent.futures import Future

CHECK_TIMEOUT_SECONDS: Final = 3.0
"""Longest wait for the backends. The storage client's own limit is longer."""

CACHE_SECONDS: Final = 5.0
"""How long a result is reused, so an open endpoint cannot hammer the backends."""

CheckStatus = Literal["ok", "unavailable", "timeout"]

logger = get_logger(__name__)


class LivenessResponse(BaseModel):
    """The process is up."""

    status: Literal["ok"] = "ok"
    version: str = __version__


class ReadinessResponse(BaseModel):
    """Whether the backends can be used."""

    status: Literal["ok", "degraded", "unavailable"]
    checks: dict[str, CheckStatus]


class ReadinessProbe:
    """Runs the backend checks side by side and remembers the answer.

    Args:
        storage (Callable[[], None]): Raises if storage cannot be used.
        docling (Callable[[], None]): Raises if docling-serve cannot be used.
        timeout_seconds (float): Longest wait for both.
        cache_seconds (float): How long a result is reused.
    """

    def __init__(
        self,
        *,
        storage: Callable[[], None],
        docling: Callable[[], None],
        timeout_seconds: float = CHECK_TIMEOUT_SECONDS,
        cache_seconds: float = CACHE_SECONDS,
    ) -> None:
        self._checks = {"storage": storage, "docling": docling}
        self._timeout_seconds = timeout_seconds
        self._cache_seconds = cache_seconds
        # Its own threads, so that a hung backend cannot use up those that requests need.
        self._pool = ThreadPoolExecutor(
            max_workers=len(self._checks), thread_name_prefix="readiness"
        )
        self._running: dict[str, Future[CheckStatus]] = {}
        self._latest: tuple[float, ReadinessResponse] | None = None
        self._lock = asyncio.Lock()

    async def report(self) -> ReadinessResponse:
        """Check the backends, or return a recent result.

        Returns:
            ReadinessResponse: The state of each backend and the verdict.
        """
        async with self._lock:
            if (
                self._latest is None
                or time.monotonic() - self._latest[0] >= self._cache_seconds
            ):
                report = await self._check()
                self._latest = (time.monotonic(), report)
            return self._latest[1]

    def close(self) -> None:
        """Stop the threads without waiting for a check that hangs."""
        self._pool.shutdown(wait=False, cancel_futures=True)

    async def _check(self) -> ReadinessResponse:
        """Run whichever checks are idle and wait for all, up to the timeout."""
        for name, check in self._checks.items():
            previous = self._running.get(name)
            # A check that hung is still waited for: another would only be stuck too.
            if previous is None or previous.done():
                self._running[name] = self._pool.submit(
                    copy_context().run, _run_check, name, check
                )
        await asyncio.wait(
            [asyncio.wrap_future(future) for future in self._running.values()],
            timeout=self._timeout_seconds,
        )
        checks: dict[str, CheckStatus] = {
            name: future.result() if future.done() else "timeout"
            for name, future in self._running.items()
        }
        if checks["storage"] != "ok":
            return ReadinessResponse(status="unavailable", checks=checks)
        verdict = "ok" if checks["docling"] == "ok" else "degraded"
        return ReadinessResponse(status=verdict, checks=checks)


def _run_check(name: str, check: Callable[[], None]) -> CheckStatus:
    """Turn one check into a status. Why it failed goes to the log only.

    Args:
        name (str): Backend being checked.
        check (Callable[[], None]): The check.

    Returns:
        CheckStatus: ``ok`` or ``unavailable``.
    """
    try:
        check()
    except ProjectBaseError as exc:
        # An outage is expected from time to time, and probes repeat every few seconds,
        # so no traceback.
        logger.warning(
            "readiness_check_failed",
            check=name,
            error=exc.message,
            details=exc.details,
        )
        return "unavailable"
    except Exception:
        logger.exception("readiness_check_failed", check=name)
        return "unavailable"
    return "ok"


router = APIRouter(prefix="/health", tags=["health"])


@router.get("")
@router.get("/live")
async def live() -> LivenessResponse:
    """Answer as long as the process can serve requests.

    Returns:
        LivenessResponse: Always ``ok``.
    """
    return LivenessResponse()


@router.get("/ready", responses={503: {"model": ReadinessResponse}})
async def ready(request: Request, response: Response) -> ReadinessResponse:
    """Report whether storage and docling-serve can be used.

    Args:
        request (Request): The incoming request.
        response (Response): Carries the status code: 503 when storage cannot be used.

    Returns:
        ReadinessResponse: The state of each backend and the verdict.
    """
    probe = cast("ReadinessProbe", request.state.readiness)
    report = await probe.report()
    if report.status == "unavailable":
        response.status_code = 503
    return report
