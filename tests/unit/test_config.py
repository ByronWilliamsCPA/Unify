"""Tests for reading the settings from the environment."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from foundry_unify.core.config import Settings, get_settings


def load(**values: Any) -> Settings:
    return Settings(_env_file=None, **values)


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.upper().startswith("FOUNDRY_UNIFY_"):
            monkeypatch.delenv(name)


def test_defaults_suit_a_deployment_with_gcs() -> None:
    settings = load()

    assert settings.storage_backend == "gcs"
    assert settings.allowed_environments == ("dev", "staging", "prod")
    assert settings.api_key is None
    assert settings.allow_unauthenticated is False
    assert settings.log_level == "INFO"


def test_variables_are_read_with_the_prefix_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FOUNDRY_UNIFY_MAX_CONCURRENT_DOCUMENTS", "7")
    monkeypatch.setenv("JSON_LOGS", "true")

    settings = load()

    assert settings.max_concurrent_documents == 7
    assert settings.json_logs is False


def test_empty_variable_counts_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FOUNDRY_UNIFY_API_KEY", "")
    monkeypatch.setenv("FOUNDRY_UNIFY_LOG_LEVEL", "")

    settings = load()

    assert settings.api_key is None
    assert settings.log_level == "INFO"


def test_env_file_is_read_and_the_environment_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "FOUNDRY_UNIFY_LOG_LEVEL=error\nFOUNDRY_UNIFY_JSON_LOGS=true\nOTHER=1\n"
    )
    monkeypatch.setenv("FOUNDRY_UNIFY_LOG_LEVEL", "debug")

    settings = Settings(_env_file=env_file)

    assert (settings.log_level, settings.json_logs) == ("DEBUG", True)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("prod", ("prod",)),
        ("dev,staging", ("dev", "staging")),
        (" dev , prod ,", ("dev", "prod")),
    ],
)
def test_environments_are_comma_separated(
    monkeypatch: pytest.MonkeyPatch, text: str, expected: tuple[str, ...]
) -> None:
    monkeypatch.setenv("FOUNDRY_UNIFY_ALLOWED_ENVIRONMENTS", text)

    assert load().allowed_environments == expected


@pytest.mark.parametrize(
    "value",
    [
        {"allowed_environments": "qa"},
        {"allowed_environments": ","},
        {"log_level": "verbose"},
        {"storage_backend": "s3"},
        {"max_concurrent_documents": 0},
        {"max_request_bytes": 10},
        {"docling_timeout_seconds": 0},
    ],
)
def test_unusable_value_is_refused(value: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        load(**value)


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("http://docling:5001/", "http://docling:5001"),
        ("https://docling.internal/base/", "https://docling.internal/base"),
    ],
)
def test_docling_url_loses_its_trailing_slash(given: str, expected: str) -> None:
    assert load(docling_serve_url=given).docling_serve_url == expected


@pytest.mark.security
@pytest.mark.parametrize(
    "url",
    [
        "docling:5001",
        "ftp://docling",
        "http://",
        "http://user:hunter2@docling",
        "http://hunter2@docling",
    ],
)
def test_docling_url_must_be_plain_http(url: str) -> None:
    with pytest.raises(ValidationError) as caught:
        load(docling_serve_url=url)

    assert "hunter2" not in str(caught.value)


@pytest.mark.security
def test_secrets_are_not_shown() -> None:
    settings = load(api_key="hunter2", docling_api_key="hunter3")

    shown = f"{settings!r} {settings} {settings.model_dump()} "
    shown += settings.model_dump_json()

    assert "hunter" not in shown
    assert settings.api_key is not None
    assert settings.api_key.get_secret_value() == "hunter2"


def test_one_bucket_needs_one_environment() -> None:
    with pytest.raises(ValidationError, match="needs \\{env\\}"):
        load(gcs_bucket_template="one-bucket")

    settings = load(gcs_bucket_template="one-bucket", allowed_environments=("dev",))

    assert settings.gcs_bucket_template == "one-bucket"


def test_page_ranges_are_off_by_default_and_cannot_be_negative() -> None:
    assert load().docling_page_range_size == 0
    with pytest.raises(ValidationError, match="docling_page_range_size"):
        load(docling_page_range_size=-1)


def test_env_example_lists_every_setting_with_its_default() -> None:
    example = Path(__file__).parents[2] / ".env.example"
    listed = dict(
        re.findall(
            r"^# FOUNDRY_UNIFY_(\w+)=(.*)$",
            example.read_text(encoding="utf-8"),
            re.MULTILINE,
        )
    )

    assert {name.lower() for name in listed} == set(Settings.model_fields)
    stated = {name.lower(): value for name, value in listed.items() if value}
    assert load(**stated) == load()


def test_default_limits_fit_the_production_container() -> None:
    """The formula of the configuration guide, against the compose file's limit."""
    settings = load()
    compose = Path(__file__).parents[2] / "docker-compose.prod.yml"
    gibibytes = re.search(r"mem_limit: (\d+)g", compose.read_text(encoding="utf-8"))
    assert gibibytes is not None

    # 22 was measured for a result of many short text items; tables need about half.
    per_document = settings.max_source_bytes + 22 * settings.max_docling_response_bytes
    peak = 150 * 1024**2 + settings.max_concurrent_documents * per_document

    assert peak <= int(gibibytes[1]) * 1024**3
    assert settings.max_metadata_bytes <= 16 * 1024**2


def test_settings_are_read_once() -> None:
    get_settings.cache_clear()
    try:
        assert get_settings() is get_settings()
    finally:
        get_settings.cache_clear()
