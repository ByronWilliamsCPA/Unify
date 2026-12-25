"""Tests for the application factory and what it opens."""

from __future__ import annotations

import subprocess
import sys
from typing import TYPE_CHECKING

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from foundry_unify import app as app_module
from foundry_unify.core.config import get_settings
from foundry_unify.core.exceptions import ConfigurationError
from tests.support.fakes import FakeConverter
from tests.unit.api.conftest import make_settings

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from tests.unit.api.conftest import StubService


class ClosableConverter(FakeConverter):
    closed = False

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def converter(monkeypatch: pytest.MonkeyPatch) -> ClosableConverter:
    fake = ClosableConverter()
    monkeypatch.setattr(app_module, "open_docling_client", lambda _: fake)
    return fake


def test_lifespan_opens_the_backends_and_closes_the_client(
    tmp_path: Path, converter: ClosableConverter
) -> None:
    settings = make_settings(storage_backend="local", local_storage_root=tmp_path)

    with TestClient(app_module.create_app(settings)) as client:
        assert client.get("/health/ready").json()["status"] == "ok"
        assert client.get("/v1/status/t-1").status_code == 404
        assert not converter.closed

    assert converter.closed


@pytest.mark.parametrize(("key", "warned"), [(None, True), ("k", False)])
def test_missing_api_key_is_warned_about_at_startup(
    service: StubService, key: str | None, warned: bool
) -> None:
    app = app_module.create_app(make_settings(api_key=key), service=service)  # type: ignore[arg-type]

    # Entered after create_app, which would otherwise replace the capture.
    with capture_logs() as logs, TestClient(app):
        pass

    events = [entry["event"] for entry in logs]
    assert ("api_key_not_configured" in events) is warned


@pytest.mark.security
@pytest.mark.parametrize("key", [None, ""])
def test_cloud_storage_is_not_served_without_a_key(
    service: StubService, key: str | None
) -> None:
    settings = make_settings(api_key=key or None, allow_unauthenticated=False)

    with pytest.raises(ConfigurationError, match="FOUNDRY_UNIFY_API_KEY is not set"):
        app_module.create_app(settings, service=service)  # type: ignore[arg-type]


@pytest.mark.security
@pytest.mark.parametrize(
    "values",
    [{"api_key": "k"}, {"storage_backend": "local"}, {"allow_unauthenticated": True}],
    ids=["key", "local-storage", "asked-for"],
)
def test_service_starts_with_a_key_or_where_one_is_not_needed(
    service: StubService, values: dict[str, object]
) -> None:
    settings = make_settings(**({"allow_unauthenticated": False} | values))

    assert app_module.create_app(settings, service=service)  # type: ignore[arg-type]


@pytest.mark.parametrize(("enabled", "status"), [(True, 200), (False, 404)])
@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_docs_are_served_only_when_enabled(
    make_client: Callable[..., TestClient], path: str, enabled: bool, status: int
) -> None:
    assert make_client(docs_enabled=enabled).get(path).status_code == status


def test_openapi_documents_the_error_body(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()

    responses = schema["paths"]["/v1/process"]["post"]["responses"]
    for status in ("401", "403", "409", "413", "422", "500", "502", "503", "504"):
        ref = responses[status]["content"]["application/json"]["schema"]["$ref"]
        assert ref.endswith("/ProcessingError"), status
    assert "MISSING_SOURCE_TRACK" in responses["422"]["description"]


def test_openapi_says_what_a_completed_status_does_not_promise(
    client: TestClient,
) -> None:
    schema = client.get("/openapi.json").json()

    description = schema["paths"]["/v1/status/{trace_id}"]["get"]["description"]
    assert "processing_status" in description


def test_settings_come_from_the_environment_when_not_given(
    monkeypatch: pytest.MonkeyPatch, service: StubService
) -> None:
    monkeypatch.setenv("FOUNDRY_UNIFY_DOCS_ENABLED", "false")
    monkeypatch.setenv("FOUNDRY_UNIFY_API_KEY", "k")
    get_settings.cache_clear()
    try:
        app = app_module.create_app(service=service)  # type: ignore[arg-type]
    finally:
        get_settings.cache_clear()

    assert app.docs_url is None


def test_entry_point_module_exposes_an_application(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FOUNDRY_UNIFY_API_KEY", "k")
    monkeypatch.delitem(sys.modules, "foundry_unify.main", raising=False)
    get_settings.cache_clear()
    try:
        from foundry_unify.main import app
    finally:
        get_settings.cache_clear()

    assert isinstance(app, FastAPI)


def test_importing_the_package_has_no_side_effects() -> None:
    code = (
        "import logging, structlog, foundry_unify, foundry_unify.app\n"
        "from foundry_unify.core.config import get_settings\n"
        "assert not logging.getLogger().handlers\n"
        "assert not structlog.is_configured()\n"
        "assert get_settings.cache_info().currsize == 0\n"
    )

    # Fixed arguments: nothing from outside reaches the command.
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)  # noqa: S603
