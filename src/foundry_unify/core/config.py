"""Configuration for Foundry Unify, read from ``FOUNDRY_UNIFY_*`` variables.

A ``.env`` file in the working directory is read as well; real environment variables
win over it. A variable that is set but empty counts as not set.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, ClassVar, Literal
from urllib.parse import urlsplit

from pydantic import AfterValidator, BeforeValidator, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

Environment = Literal["dev", "staging", "prod"]
"""Pipeline environment named in requests and in the bucket name."""


def _upper(value: object) -> object:
    """Accept a level written in any case, as most tools do."""
    return value.upper() if isinstance(value, str) else value


LogLevel = Annotated[
    Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"], BeforeValidator(_upper)
]


def _http_base_url(value: str) -> str:
    """Check the docling-serve address and drop any trailing slash.

    Args:
        value (str): Configured URL.

    Returns:
        str: The URL without a trailing slash.

    Raises:
        ValueError: If the URL is not absolute http or https, or carries credentials.
    """
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        msg = "must be an absolute http:// or https:// URL"
        raise ValueError(msg)
    if parts.username or parts.password:
        msg = "must not embed credentials; use docling_api_key"
        raise ValueError(msg)
    return value.rstrip("/")


def _split_commas(value: object) -> object:
    """Read a list from one variable; pydantic-settings would expect JSON."""
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


Environments = Annotated[
    tuple[Environment, ...], NoDecode, BeforeValidator(_split_commas)
]
HttpBaseUrl = Annotated[str, AfterValidator(_http_base_url)]


class Settings(BaseSettings):
    """Service settings.

    Attributes:
        model_config (ClassVar[SettingsConfigDict]): Pydantic settings configuration.
        log_level (LogLevel): Lowest level that is logged.
        json_logs (bool): Emit JSON lines instead of console output.
        include_timestamp (bool): Add a timestamp to every record.
        api_key (SecretStr | None): When set, ``/v1`` requires it in ``X-API-Key``.
        allow_unauthenticated (bool): Start on the ``gcs`` backend without an API key.
        allowed_environments (Environments): Pipeline environments this deployment
            will read and write. Comma separated in the environment.
        docs_enabled (bool): Serve the interactive API docs and OpenAPI schema.
        metrics_enabled (bool): Serve ``GET /metrics``, without authentication.
        max_request_bytes (int): Largest accepted request body.
        max_concurrent_documents (int): Documents processed at once per process.
        max_parallel_pages (int): Page images converted at once per document.
        storage_backend (Literal["gcs", "local"]): Where artifacts live.
        gcs_bucket_template (str): Bucket name, with ``{env}`` filled per request.
        local_storage_root (Path): Root directory of the ``local`` backend.
        storage_timeout_seconds (float): Time limit for one storage call.
        max_metadata_bytes (int): Largest upstream metadata file.
        max_source_bytes (int): Largest source file or page image.
        docling_serve_url (HttpBaseUrl): Base URL of docling-serve.
        docling_api_key (SecretStr | None): Sent to docling-serve as ``X-Api-Key``.
        docling_timeout_seconds (float): Time limit for one conversion, end to end.
        docling_request_timeout_seconds (float): Time limit for one HTTP exchange.
        docling_poll_interval_seconds (float): Pause between status polls.
        docling_max_attempts (int): Tries per HTTP exchange on transient failures.
            Status and result requests also wait out a short outage.
        max_docling_response_bytes (int): Largest accepted conversion result.
        docling_page_range_size (int): Convert a PDF with more pages than this in
            ranges of this many pages, each with its own time limit; 0 converts every
            file whole. Verified with docling-serve's local engine only. On a Ray
            engine with PDF page slicing on, a range that starts past the last page is
            an internal task error, so a document whose page count is too high by that
            much would fail as retryable on every attempt.
        vlm_enabled (bool): Run the VLM pipeline for documents that ask for a VLM
            tier. docling-serve needs the VLM models installed.
        vlm_preset (str | None): VLM model preset; docling-serve's default if unset.
        audio_snr_warning_db (float): Below this, audio gets a quality warning.
    """

    model_config: ClassVar[SettingsConfigDict] = SettingsConfigDict(
        env_prefix="foundry_unify_",
        env_file=".env",
        env_file_encoding="utf-8",
        # Compose and CI pass unset variables on as empty strings.
        env_ignore_empty=True,
        case_sensitive=False,
        extra="ignore",
        # A validation error would otherwise print its input, secrets included.
        hide_input_in_errors=True,
    )

    log_level: LogLevel = "INFO"
    json_logs: bool = False
    include_timestamp: bool = True

    api_key: SecretStr | None = None
    allow_unauthenticated: bool = False
    allowed_environments: Environments = Field(
        default=("dev", "staging", "prod"), min_length=1
    )
    docs_enabled: bool = True
    metrics_enabled: bool = False
    max_request_bytes: int = Field(default=64 * 1024, ge=1024)
    max_concurrent_documents: int = Field(default=2, ge=1)
    max_parallel_pages: int = Field(default=4, ge=1)

    storage_backend: Literal["gcs", "local"] = "gcs"
    gcs_bucket_template: str = "rag-pipeline-{env}"
    local_storage_root: Path = Path("var/storage")
    storage_timeout_seconds: float = Field(default=60.0, gt=0)
    # #CRITICAL: resources: these limits and max_concurrent_documents decide peak
    # memory. A parsed result takes up to about 22 times its size on the wire.
    # #VERIFY: the defaults must fit mem_limit in docker-compose.prod.yml; see the
    # configuration guide before raising one.
    max_metadata_bytes: int = Field(default=16 * 1024 * 1024, ge=1)
    max_source_bytes: int = Field(default=128 * 1024 * 1024, ge=1)

    docling_serve_url: HttpBaseUrl = "http://localhost:5001"
    docling_api_key: SecretStr | None = None
    docling_timeout_seconds: float = Field(default=300.0, gt=0)
    docling_request_timeout_seconds: float = Field(default=60.0, gt=0)
    docling_poll_interval_seconds: float = Field(default=2.0, gt=0)
    docling_max_attempts: int = Field(default=3, ge=1)
    max_docling_response_bytes: int = Field(default=64 * 1024 * 1024, ge=1)
    # #ASSUME: external resources: docling-serve runs its local engine, which answers a
    # range past the last page with a failed result that names the page count. The Ray
    # behaviour above is read from docling-jobkit 3.11.0, not run; RQ is not tried.
    # #VERIFY: try ranges on the engine in use before setting this above 0.
    docling_page_range_size: int = Field(default=0, ge=0)
    vlm_enabled: bool = False
    vlm_preset: str | None = None

    audio_snr_warning_db: float = 10.0

    @model_validator(mode="after")
    def _check_bucket_template(self) -> Settings:
        """Reject a template that would send every environment to one bucket.

        Returns:
            Settings: The validated settings.

        Raises:
            ValueError: If ``{env}`` is missing while several environments are allowed.
        """
        if len(self.allowed_environments) > 1 and (
            "{env}" not in self.gcs_bucket_template
        ):
            msg = (
                "gcs_bucket_template needs {env} when several environments are allowed"
            )
            raise ValueError(msg)
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings, reading the environment once.

    Returns:
        Settings: The cached settings.
    """
    return Settings()
