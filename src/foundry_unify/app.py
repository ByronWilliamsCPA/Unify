"""Builds the HTTP application.

Importing this module does nothing. :func:`create_app` reads the settings and
configures logging; storage and docling-serve are opened when the server starts.
"""

from __future__ import annotations

from contextlib import asynccontextmanager, closing, contextmanager
from typing import TYPE_CHECKING

from fastapi import Depends, FastAPI

from foundry_unify import __version__
from foundry_unify.adapters.docling_client import open_docling_client
from foundry_unify.adapters.factory import open_store
from foundry_unify.api import documents, health, metrics
from foundry_unify.api.errors import ERROR_HANDLERS
from foundry_unify.api.security import require_api_key
from foundry_unify.core.config import get_settings
from foundry_unify.core.exceptions import ConfigurationError
from foundry_unify.middleware.body_limit import BodySizeLimitMiddleware
from foundry_unify.middleware.request_context import RequestContextMiddleware
from foundry_unify.service import DocumentService
from foundry_unify.utils.logging import get_logger, setup_logging

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable, Generator, Mapping
    from contextlib import AbstractAsyncContextManager

    from foundry_unify.core.config import Settings

logger = get_logger(__name__)


def create_app(
    settings: Settings | None = None, *, service: DocumentService | None = None
) -> FastAPI:
    """Build the application and configure logging for the process.

    Settings that would serve cloud storage without an API key are refused.

    Args:
        settings (Settings | None): Service settings; read from the environment when
            omitted.
        service (DocumentService | None): Used instead of one built from the settings.
            Its owner closes what it holds.

    Returns:
        FastAPI: The application.
    """
    if settings is None:
        settings = get_settings()
    setup_logging(
        settings.log_level,
        json_logs=settings.json_logs,
        include_timestamp=settings.include_timestamp,
    )
    _require_access_control(settings)

    docs = settings.docs_enabled
    app = FastAPI(
        title="Foundry Unify",
        summary="Turns prepared documents and transcripts into one DoclingDOM.json.",
        version=__version__,
        lifespan=_lifespan(settings, service),
        exception_handlers=ERROR_HANDLERS,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    key = settings.api_key
    app.include_router(health.router)
    if settings.metrics_enabled:
        app.include_router(metrics.router)
    app.include_router(
        documents.router,
        dependencies=None if key is None else [Depends(require_api_key(key))],
    )

    # The last middleware added is the outermost. The request context has to be, so
    # that refusals from the others carry the correlation id and the headers.
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_request_bytes)
    app.add_middleware(RequestContextMiddleware)
    return app


def _require_access_control(settings: Settings) -> None:
    """Refuse to serve cloud storage to anyone who reaches the port by accident.

    Args:
        settings (Settings): Service settings.

    Raises:
        ConfigurationError: If storage is ``gcs``, no API key is set and
            unauthenticated access was not asked for.
    """
    # #CRITICAL: security: without a key, whoever reaches the service can overwrite
    # results in the shared buckets, prod included. A secret that resolved to an
    # empty string counts as no key.
    # #VERIFY: such a deployment does not start unless it says that it means it.
    if (
        settings.api_key is None
        and settings.storage_backend == "gcs"
        and not settings.allow_unauthenticated
    ):
        msg = (
            "FOUNDRY_UNIFY_API_KEY is not set. Set it, or set "
            "FOUNDRY_UNIFY_ALLOW_UNAUTHENTICATED=true to serve /v1 without a key."
        )
        raise ConfigurationError(msg)


def _lifespan(
    settings: Settings, service: DocumentService | None
) -> Callable[[FastAPI], AbstractAsyncContextManager[Mapping[str, object]]]:
    """Open what requests need at startup, so that a bad setup fails there."""

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[Mapping[str, object]]:
        if settings.api_key is None:
            logger.warning(
                "api_key_not_configured", effect="/v1 accepts requests from anyone"
            )
        with _open_service(settings, service) as active:
            probe = health.ReadinessProbe(
                storage=active.check_storage, docling=active.check_converter
            )
            try:
                # Each request finds these on ``request.state``.
                yield {"service": active, "readiness": probe}
            finally:
                probe.close()

    return lifespan


@contextmanager
def _open_service(
    settings: Settings, service: DocumentService | None
) -> Generator[DocumentService]:
    """Provide the given service, or build one and close its client afterwards."""
    if service is not None:
        yield service
        return
    store = open_store(settings)
    with closing(open_docling_client(settings)) as converter:
        yield DocumentService(store, converter, settings)
