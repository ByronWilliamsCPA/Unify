"""An application over a service whose answers each test chooses."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from foundry_unify.app import create_app
from foundry_unify.contracts.output import ProcessingStatus, ProcessingTier
from foundry_unify.core.config import Settings
from foundry_unify.jobs import ProcessingOutcome

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from foundry_unify.jobs import JobStatus, ProcessingJob

OUTCOME = ProcessingOutcome(
    output_path="gs://bucket/t-1/03-docling-dom/DoclingDOM.json",
    processing_tier=ProcessingTier.STANDARD,
    processing_status=ProcessingStatus.COMPLETE,
)
VALID = {"trace_id": "t-1", "document_id": "doc-1", "source_track": "document"}


@dataclass
class StubService:
    """Stands in for ``DocumentService``.

    Attributes:
        error (Exception | None): Raised by ``process`` and ``status`` when set.
        known (JobStatus | None): Returned by ``status``.
    """

    error: Exception | None = None
    known: JobStatus | None = None
    jobs: list[ProcessingJob] = field(default_factory=list)
    lookups: list[tuple[str, str]] = field(default_factory=list)
    storage_error: Exception | None = None
    converter_error: Exception | None = None

    def process(self, job: ProcessingJob) -> ProcessingOutcome:
        self.jobs.append(job)
        if self.error is not None:
            raise self.error
        return OUTCOME

    def status(self, env: str, trace_id: str) -> JobStatus | None:
        self.lookups.append((env, trace_id))
        if self.error is not None:
            raise self.error
        return self.known

    def check_storage(self) -> None:
        if self.storage_error is not None:
            raise self.storage_error

    def check_converter(self) -> None:
        if self.converter_error is not None:
            raise self.converter_error


def make_settings(**values: Any) -> Settings:
    """Build settings that ignore any ``.env`` file in the working directory.

    The stub service touches no storage, so these start without an API key on the
    default backend. ``test_app`` covers the refusal to do that.
    """
    return Settings(_env_file=None, **({"allow_unauthenticated": True} | values))


@pytest.fixture
def service() -> StubService:
    return StubService()


@pytest.fixture
def make_client(service: StubService) -> Iterator[Callable[..., TestClient]]:
    """Build a running client; keyword arguments become settings."""
    clients: list[TestClient] = []

    def build(**settings: Any) -> TestClient:
        app = create_app(make_settings(**settings), service=service)  # type: ignore[arg-type]
        client = TestClient(app)
        client.__enter__()
        clients.append(client)
        return client

    yield build
    for client in clients:
        client.__exit__(None, None, None)


@pytest.fixture
def client(make_client: Callable[..., TestClient]) -> TestClient:
    return make_client()
