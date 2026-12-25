"""GcsArtifactStore, driven through the real client library against a fake server."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
import requests
from google.api_core.exceptions import RetryError
from google.auth.credentials import AnonymousCredentials
from google.auth.exceptions import DefaultCredentialsError, RefreshError, TransportError
from google.cloud import storage

from foundry_unify.adapters.gcs import GcsArtifactStore
from foundry_unify.adapters.storage import ArtifactPath, Stage
from foundry_unify.core.config import Settings
from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import (
    ExternalServiceError,
    ResourceNotFoundError,
    ValidationError,
)
from tests.support.fake_gcs import FakeGcs, crc32c

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

pytestmark = pytest.mark.unit

TEMPLATE = "rag-pipeline-{env}"
BUCKET = "rag-pipeline-dev"
KEY = "t1/03-docling-dom/DoclingDOM.json"
DOM = ArtifactPath("dev", "t1", Stage.DOCLING_DOM, "DoclingDOM.json")
DIRECTORY = ArtifactPath("dev", "t1", Stage.PREPROCESSED)


@pytest.fixture
def gcs() -> Iterator[FakeGcs]:
    with FakeGcs(BUCKET, "rag-pipeline-prod") as fake:
        yield fake


@pytest.fixture
def store(gcs: FakeGcs) -> GcsArtifactStore:
    return GcsArtifactStore(gcs.client(), TEMPLATE, 5.0, ("dev", "prod"))


@pytest.fixture
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retry without waiting between attempts."""
    monkeypatch.setattr("time.sleep", lambda _: None)


class _RaisingSession(requests.Session):
    """A transport whose every request fails the given way."""

    is_mtls = False

    def __init__(self, error: Exception) -> None:
        super().__init__()
        self._error = error

    def request(self, *_args: Any, **_kwargs: Any) -> requests.Response:
        raise self._error


def _store_raising(error: Exception) -> GcsArtifactStore:
    client = storage.Client(
        project="test",
        credentials=AnonymousCredentials(),
        _http=_RaisingSession(error),
    )
    return GcsArtifactStore(client, TEMPLATE, 0.05, ("dev",))


OPERATIONS: dict[str, Callable[[GcsArtifactStore], object]] = {
    "read": lambda store: store.read(DOM, max_bytes=100),
    "list": lambda store: store.list_names(DIRECTORY),
    "exists": lambda store: store.exists(DOM),
    "write": lambda store: store.write_json(DOM, b"{}"),
    "check": lambda store: store.check(),
}


def _service_error(
    operation: str, store: GcsArtifactStore
) -> tuple[ExternalServiceError, str | None]:
    with pytest.raises(ExternalServiceError) as caught:
        OPERATIONS[operation](store)
    return caught.value, caught.value.error_code


# Reading


@pytest.mark.parametrize("content", [b'{"pages": []}', b""], ids=["json", "empty"])
def test_read_returns_the_whole_object(
    gcs: FakeGcs, store: GcsArtifactStore, content: bytes
) -> None:
    gcs.put(BUCKET, KEY, content)

    assert store.read(DOM, max_bytes=100) == content


def test_read_accepts_an_object_of_exactly_the_limit(
    gcs: FakeGcs, store: GcsArtifactStore
) -> None:
    gcs.put(BUCKET, KEY, b"12345")

    assert store.read(DOM, max_bytes=5) == b"12345"


def test_read_of_a_missing_object_is_not_found(store: GcsArtifactStore) -> None:
    with pytest.raises(ResourceNotFoundError) as caught:
        store.read(DOM, max_bytes=100)

    assert caught.value.error_code == ErrorCode.ARTIFACT_NOT_FOUND
    assert caught.value.details["resource_id"] == f"gs://{BUCKET}/{KEY}"
    assert BUCKET not in caught.value.message


def test_read_refuses_a_large_object_without_downloading_it(
    gcs: FakeGcs, store: GcsArtifactStore
) -> None:
    gcs.put(BUCKET, KEY, b"123456")

    with pytest.raises(ValidationError) as caught:
        store.read(DOM, max_bytes=5)

    assert caught.value.error_code == ErrorCode.ARTIFACT_TOO_LARGE
    assert [request.kind for request in gcs.requests] == ["stat"]


def test_read_stops_an_object_that_grew_after_its_size_was_checked(
    gcs: FakeGcs, store: GcsArtifactStore
) -> None:
    gcs.put(BUCKET, KEY, b"small")
    gcs.after_stat = lambda: gcs.put(BUCKET, KEY, b"x" * 100_000)

    with pytest.raises(ValidationError) as caught:
        store.read(DOM, max_bytes=10)

    assert caught.value.error_code == ErrorCode.ARTIFACT_TOO_LARGE


def test_read_limits_what_a_compressed_object_expands_to(
    gcs: FakeGcs, store: GcsArtifactStore
) -> None:
    gcs.put(BUCKET, KEY, b"0" * 100_000, gzip_encoded=True)

    with pytest.raises(ValidationError) as caught:
        store.read(DOM, max_bytes=1000)

    assert caught.value.error_code == ErrorCode.ARTIFACT_TOO_LARGE
    assert [request.kind for request in gcs.requests] == ["stat", "download"]


def test_read_expands_a_compressed_object_within_the_limit(
    gcs: FakeGcs, store: GcsArtifactStore
) -> None:
    gcs.put(BUCKET, KEY, b"0" * 1000, gzip_encoded=True)

    assert store.read(DOM, max_bytes=1000) == b"0" * 1000


def test_read_survives_the_object_being_replaced_midway(
    gcs: FakeGcs, store: GcsArtifactStore
) -> None:
    gcs.put(BUCKET, KEY, b"old")
    gcs.after_stat = lambda: gcs.put(BUCKET, KEY, b"new")

    assert store.read(DOM, max_bytes=10) == b"new"
    assert "generation" not in gcs.requests[-1].query


def test_read_rejects_content_that_fails_its_checksum(
    gcs: FakeGcs, store: GcsArtifactStore
) -> None:
    gcs.put(BUCKET, KEY, b"{}")
    gcs.corrupt_downloads = True

    error, code = _service_error("read", store)

    assert code == ErrorCode.STORAGE_UNAVAILABLE
    assert error.details["error_type"] == "DataCorruption"


# Listing and existence


def test_list_names_are_relative_sorted_and_follow_pages(
    gcs: FakeGcs, store: GcsArtifactStore
) -> None:
    gcs.page_size = 2
    prefix = "t1/01-preprocessed/"
    for name in ["pages/p2.png", "DocumentMetadata.json", "", "pages/", "pages/p1.png"]:
        gcs.put(BUCKET, prefix + name, b"x")
    gcs.put(BUCKET, "t1/02-transcribed/other.json", b"x")
    gcs.put(BUCKET, "t10/01-preprocessed/other.json", b"x")

    names = store.list_names(DIRECTORY)

    assert names == ["DocumentMetadata.json", "pages/p1.png", "pages/p2.png"]
    assert [request.kind for request in gcs.requests] == ["list"] * 3


def test_list_names_of_an_empty_directory_is_empty(store: GcsArtifactStore) -> None:
    assert store.list_names(DIRECTORY) == []


@pytest.mark.parametrize("present", [True, False])
def test_exists_reports_whether_the_object_is_there(
    gcs: FakeGcs, store: GcsArtifactStore, present: bool
) -> None:
    if present:
        gcs.put(BUCKET, KEY, b"{}")

    assert store.exists(DOM) is present


# Writing


def test_write_json_stores_the_bytes_as_json_with_a_crc32c(
    gcs: FakeGcs, store: GcsArtifactStore
) -> None:
    uri = store.write_json(DOM, b'{"a": 1}')

    assert uri == f"gs://{BUCKET}/{KEY}"
    assert gcs.data(BUCKET, KEY) == b'{"a": 1}'
    assert gcs.content_type(BUCKET, KEY) == "application/json"
    [upload] = gcs.requests
    checksum = crc32c(b'{"a": 1}')
    assert f'"crc32c": "{checksum}"'.encode() in upload.body
    assert b"md5Hash" not in upload.body


def test_write_json_replaces_an_earlier_version(
    gcs: FakeGcs, store: GcsArtifactStore
) -> None:
    store.write_json(DOM, b"1")
    store.write_json(DOM, b"2")

    assert gcs.data(BUCKET, KEY) == b"2"


def test_write_json_sends_a_large_document_resumably_with_a_checksum(
    gcs: FakeGcs, store: GcsArtifactStore
) -> None:
    content = b"x" * (8 * 1024 * 1024 + 1)

    store.write_json(DOM, content)

    assert gcs.data(BUCKET, KEY) == content
    start, send = gcs.requests
    assert start.query["uploadType"] == "resumable"
    assert send.headers["x-goog-hash"] == f"crc32c={crc32c(content)}"


@pytest.mark.usefixtures("no_backoff")
def test_write_json_retries_an_upload_that_has_no_precondition(
    gcs: FakeGcs, store: GcsArtifactStore
) -> None:
    gcs.fail(503, times=2)

    store.write_json(DOM, b"{}")

    assert gcs.data(BUCKET, KEY) == b"{}"
    assert len(gcs.requests) == 3


# Addresses and health


def test_uri_names_the_environment_bucket(store: GcsArtifactStore) -> None:
    path = ArtifactPath("prod", "t1", Stage.DOCLING_DOM)

    assert store.uri(path) == "gs://rag-pipeline-prod/t1/03-docling-dom/"


def test_check_lists_one_object_in_every_environment(
    gcs: FakeGcs, store: GcsArtifactStore
) -> None:
    gcs.put(BUCKET, "a", b"x")
    gcs.put(BUCKET, "b", b"x")

    store.check()

    assert [(r.path, r.query["maxResults"]) for r in gcs.requests] == [
        (f"/storage/v1/b/{BUCKET}/o", "1"),
        ("/storage/v1/b/rag-pipeline-prod/o", "1"),
    ]


def test_check_does_not_retry(gcs: FakeGcs, store: GcsArtifactStore) -> None:
    gcs.fail(503)

    _, code = _service_error("check", store)

    assert code == ErrorCode.STORAGE_UNAVAILABLE
    assert len(gcs.requests) == 1


# Errors


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, ErrorCode.STORAGE_DENIED),
        (403, ErrorCode.STORAGE_DENIED),
        (400, ErrorCode.STORAGE_UNAVAILABLE),
    ],
)
def test_error_status_is_classified(
    gcs: FakeGcs,
    store: GcsArtifactStore,
    operation: str,
    status: int,
    expected: ErrorCode,
) -> None:
    gcs.fail(status)

    error, code = _service_error(operation, store)

    assert code == expected
    assert error.details["service_name"] == "gcs"
    assert error.details["operation"] == operation
    assert error.details["status_code"] == status
    assert BUCKET not in error.message
    assert "fake failure" not in error.message


def test_outage_that_outlasts_the_retries_reports_its_cause(gcs: FakeGcs) -> None:
    store = GcsArtifactStore(gcs.client(), TEMPLATE, 0.05, ("dev",))
    gcs.fail(503, times=100)

    error, code = _service_error("read", store)

    assert code == ErrorCode.STORAGE_UNAVAILABLE
    assert isinstance(error.__cause__, RetryError)
    assert error.details["error_type"] == "ServiceUnavailable"
    assert error.details["status_code"] == 503


@pytest.mark.parametrize("operation", ["list", "write", "check"])
def test_missing_bucket_is_a_deployment_fault(gcs: FakeGcs, operation: str) -> None:
    store = GcsArtifactStore(gcs.client(), "absent-{env}", 5.0, ("dev",))

    _, code = _service_error(operation, store)

    assert code == ErrorCode.STORAGE_DENIED


def test_missing_bucket_looks_like_a_missing_object_to_reads(gcs: FakeGcs) -> None:
    store = GcsArtifactStore(gcs.client(), "absent-{env}", 5.0, ("dev",))

    assert store.exists(DOM) is False
    with pytest.raises(ResourceNotFoundError):
        store.read(DOM, max_bytes=10)


@pytest.mark.usefixtures("no_backoff")
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (RefreshError("invalid_grant"), ErrorCode.STORAGE_DENIED),
        (DefaultCredentialsError("none"), ErrorCode.STORAGE_DENIED),
        (RefreshError("busy", retryable=True), ErrorCode.STORAGE_UNAVAILABLE),
        (TransportError("no route"), ErrorCode.STORAGE_UNAVAILABLE),
        (requests.ConnectionError("refused"), ErrorCode.STORAGE_UNAVAILABLE),
        (requests.ReadTimeout("slow"), ErrorCode.STORAGE_UNAVAILABLE),
        (OSError("broken"), ErrorCode.STORAGE_UNAVAILABLE),
    ],
    ids=[
        "bad-grant",
        "no-credentials",
        "retryable-refresh",
        "auth-transport",
        "refused",
        "timeout",
        "socket",
    ],
)
def test_transport_failure_is_classified(error: Exception, expected: ErrorCode) -> None:
    _, code = _service_error("read", _store_raising(error))

    assert code == expected


def test_unreachable_metadata_server_is_not_a_credentials_fault() -> None:
    try:
        raise RefreshError("metadata") from TransportError("unreachable")
    except RefreshError as caught:
        error = caught

    _, code = _service_error("list", _store_raising(error))

    assert code == ErrorCode.STORAGE_UNAVAILABLE


# Construction


def test_from_settings_uses_default_credentials_without_calling_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "google.auth.default", lambda **_: (AnonymousCredentials(), None)
    )
    settings = Settings(gcs_bucket_template="b-{env}", allowed_environments=("prod",))

    store = GcsArtifactStore.from_settings(settings)

    assert store.uri(ArtifactPath("prod", "t", Stage.SOURCE, "f")) == (
        "gs://b-prod/t/00-source/f"
    )


def test_from_settings_without_credentials_is_denied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_credentials(**_: object) -> None:
        msg = "none found"
        raise DefaultCredentialsError(msg)

    monkeypatch.setattr("google.auth.default", no_credentials)

    with pytest.raises(ExternalServiceError) as caught:
        GcsArtifactStore.from_settings(Settings())

    assert caught.value.error_code == ErrorCode.STORAGE_DENIED
