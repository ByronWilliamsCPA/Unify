"""``GET /metrics``, served only when enabled.

It needs no API key, because scrapers usually have none. Keep it off any network that
outsiders can reach.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from fastapi import APIRouter, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST

if TYPE_CHECKING:
    from foundry_unify.service import DocumentService

router = APIRouter(tags=["metrics"])


@router.get("/metrics")
async def metrics(request: Request) -> Response:
    """Report the counts and timings of this process.

    Args:
        request (Request): The incoming request.

    Returns:
        Response: Prometheus text format.
    """
    service = cast("DocumentService", request.state.service)
    return Response(service.metrics.render(), media_type=CONTENT_TYPE_LATEST)
