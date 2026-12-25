"""Tests for ``POST /v1/process``, ``GET /v1/status`` and their error responses."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from foundry_unify.api.errors import PUBLIC_MESSAGES, RETRY_AFTER_SECONDS
from foundry_unify.core.errors import ERROR_POLICIES, ErrorCode
from foundry_unify.core.exceptions import ExternalServiceError, ValidationError
from foundry_unify.jobs import JobState, JobStatus, ProcessingJob
from tests.unit.api.conftest import OUTCOME, VALID

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

    from tests.unit.api.conftest import StubService

SECRET = "s3cr3t-value"


def post(client: TestClient, body: Any) -> Any:
    return client.post("/v1/process", json=body)


def test_process_hands_the_job_to_the_service_and_reports_the_result(
    client: TestClient, service: StubService
) -> None:
    response = post(client, VALID)

    assert response.status_code == 200
    assert response.json() == {
        "trace_id": "t-1",
        "document_id": "doc-1",
        "output_path": OUTCOME.output_path,
        "processing_tier": "standard",
        "processing_status": "complete",
    }
    assert service.jobs == [ProcessingJob("dev", "t-1", "doc-1", "document")]


def test_environment_and_track_are_passed_on(
    client: TestClient, service: StubService
) -> None:
    post(client, VALID | {"env": "prod", "source_track": "audio"})

    assert service.jobs == [ProcessingJob("prod", "t-1", "doc-1", "audio")]


def test_unknown_fields_are_ignored_for_forward_compatibility(
    client: TestClient,
) -> None:
    assert post(client, VALID | {"priority": "high"}).status_code == 200


@pytest.mark.parametrize(
    "change",
    [
        {"source_track": None},
        {"source_track": "video"},
        {"source_track": 3},
        {"source_track": "DOCUMENT"},
        # It outranks other problems: the contracts name this code.
        {"source_track": None, "trace_id": "../x"},
    ],
)
def test_bad_source_track_has_its_own_code(
    client: TestClient, service: StubService, change: dict[str, Any]
) -> None:
    response = post(client, VALID | change)

    assert response.status_code == 422
    assert response.json()["error_code"] == "MISSING_SOURCE_TRACK"
    assert service.jobs == []


def test_absent_source_track_has_its_own_code_and_names_the_trace(
    client: TestClient,
) -> None:
    response = post(client, {"trace_id": "t-1", "document_id": "doc-1"})

    body = response.json()
    assert body["error_code"] == "MISSING_SOURCE_TRACK"
    assert body["trace_id"] == "t-1"
    assert body["retryable"] is False
    assert body["correlation_id"] == response.headers["X-Correlation-ID"]


@pytest.mark.security
@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"trace_id": f"../{SECRET}"}, "trace_id"),
        ({"trace_id": f"{SECRET}\n"}, "trace_id"),
        ({"trace_id": f"-{SECRET}"}, "trace_id"),
        ({"trace_id": SECRET * 20}, "trace_id"),
        ({"trace_id": 7}, "trace_id"),
        ({"document_id": ""}, "document_id"),
        ({"document_id": "d" * 257}, "document_id"),
        ({"document_id": f"{SECRET}/x"}, "document_id"),
        ({"document_id": f"{SECRET}\\x"}, "document_id"),
        ({"document_id": f"..{SECRET}"}, "document_id"),
        ({"document_id": f"{SECRET}\x00"}, "document_id"),
        ({"document_id": f"{SECRET}\r\n"}, "document_id"),
        ({"env": SECRET}, "env"),
        ({"env": None}, "env"),
    ],
)
def test_invalid_field_is_named_but_never_quoted(
    client: TestClient, service: StubService, change: dict[str, Any], field: str
) -> None:
    response = post(client, VALID | change)

    assert response.status_code == 422
    body = response.json()
    assert body["error_code"] == "INVALID_REQUEST"
    assert body["message"] == f"Missing or invalid: {field}"
    assert SECRET not in response.text
    assert service.jobs == []


@pytest.mark.security
def test_half_a_surrogate_pair_is_refused(client: TestClient) -> None:
    body = json.dumps(VALID | {"document_id": "a\ud800b"})

    response = client.post(
        "/v1/process", content=body, headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 422
    assert response.json()["error_code"] == "INVALID_REQUEST"


@pytest.mark.parametrize("document_id", ["report v2.pdf", "rapport-é 1\u202fPM"])
def test_ordinary_file_name_characters_are_accepted(
    client: TestClient, document_id: str
) -> None:
    assert post(client, VALID | {"document_id": document_id}).status_code == 200


def test_every_invalid_field_is_listed(client: TestClient) -> None:
    response = post(client, {"source_track": "audio", "env": "qa"})

    assert (
        response.json()["message"] == "Missing or invalid: document_id, env, trace_id"
    )
    assert response.json()["trace_id"] is None


@pytest.mark.parametrize("content", [b"", b"{", b"[1, 2]", b'"text"'])
def test_body_that_is_not_an_object_is_refused(
    client: TestClient, content: bytes
) -> None:
    response = client.post(
        "/v1/process", content=content, headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 422
    assert response.json()["error_code"] == "INVALID_REQUEST"
    assert response.json()["message"] == "The request body must be a JSON object"


@pytest.mark.parametrize(
    "content",
    [b'{"trace_id": ' + b"9" * 5000 + b"}", b"[" * 30000 + b"]" * 30000],
    ids=["huge-integer", "deep-nesting"],
)
def test_body_that_strains_the_decoder_is_a_client_error(
    client: TestClient, content: bytes
) -> None:
    response = client.post(
        "/v1/process", content=content, headers={"Content-Type": "application/json"}
    )

    # 400 where the decoder gives up, 422 where the Python version copes with it.
    assert response.status_code in {400, 422}
    assert response.json()["error_code"] == "INVALID_REQUEST"


def test_oversized_body_gets_the_common_error_format(
    client: TestClient, service: StubService
) -> None:
    response = post(client, VALID | {"padding": "x" * 70_000})

    assert response.status_code == 413
    assert response.json()["error_code"] == "PAYLOAD_TOO_LARGE"
    assert response.headers["X-Correlation-ID"]
    assert service.jobs == []


@pytest.mark.parametrize("code", [c for c in ErrorCode if c != ErrorCode.NOT_FOUND])
def test_service_error_follows_its_policy(
    client: TestClient, service: StubService, code: ErrorCode
) -> None:
    service.error = ExternalServiceError("what happened", error_code=code)

    response = post(client, VALID)

    policy = ERROR_POLICIES[code]
    body = response.json()
    assert response.status_code == policy.http_status
    assert body["error_code"] == code.value
    assert body["trace_id"] == "t-1"
    assert body["retryable"] is policy.retryable
    retry_after = str(RETRY_AFTER_SECONDS) if policy.retryable else None
    assert response.headers.get("Retry-After") == retry_after


@pytest.mark.security
@pytest.mark.parametrize("code", list(PUBLIC_MESSAGES))
def test_server_errors_answer_with_fixed_text(
    client: TestClient, service: StubService, code: ErrorCode
) -> None:
    service.error = ExternalServiceError(
        f"failed at http://10.0.0.1/{SECRET}",
        details={"path": SECRET},
        error_code=code,
    )

    response = post(client, VALID)

    assert response.json()["message"] == PUBLIC_MESSAGES[code]
    assert SECRET not in response.text


def test_client_error_keeps_its_own_message(
    client: TestClient, service: StubService
) -> None:
    service.error = ValidationError(
        "The transcript holds no speech", error_code=ErrorCode.EMPTY_TRANSCRIPT
    )

    response = post(client, VALID)

    assert response.json()["message"] == "The transcript holds no speech"


@pytest.mark.security
def test_unexpected_exception_is_an_internal_error_that_leaks_nothing(
    client: TestClient, service: StubService
) -> None:
    service.error = RuntimeError(f"boom {SECRET}")

    response = post(client, VALID)

    assert response.status_code == 500
    assert response.json()["error_code"] == "INTERNAL_ERROR"
    assert response.json()["trace_id"] == "t-1"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert SECRET not in response.text


@pytest.mark.parametrize(
    ("method", "path", "status", "code"),
    [
        ("GET", "/nowhere", 404, "NOT_FOUND"),
        ("GET", "/v1/process", 405, "INVALID_REQUEST"),
        ("POST", "/health", 405, "INVALID_REQUEST"),
    ],
)
def test_framework_errors_use_the_common_format(
    client: TestClient, method: str, path: str, status: int, code: str
) -> None:
    response = client.request(method, path)

    assert response.status_code == status
    assert response.json()["error_code"] == code
    assert response.json()["correlation_id"]


@pytest.mark.parametrize(
    ("known", "expected"),
    [
        (
            JobStatus(JobState.PROCESSING),
            {"status": "processing", "output_path": None, "error_code": None},
        ),
        (
            JobStatus(JobState.COMPLETED, output_path="gs://b/k"),
            {"status": "completed", "output_path": "gs://b/k", "error_code": None},
        ),
        (
            JobStatus(JobState.FAILED, error_code=ErrorCode.DOCLING_TIMEOUT),
            {"status": "failed", "output_path": None, "error_code": "DOCLING_TIMEOUT"},
        ),
    ],
)
def test_status_reports_the_job(
    client: TestClient,
    service: StubService,
    known: JobStatus,
    expected: dict[str, Any],
) -> None:
    service.known = known

    response = client.get("/v1/status/t-1", params={"env": "staging"})

    assert response.status_code == 200
    assert response.json() == {"trace_id": "t-1"} | expected
    assert service.lookups == [("staging", "t-1")]


def test_status_of_an_unknown_trace_is_404(
    client: TestClient, service: StubService
) -> None:
    response = client.get("/v1/status/t-9")

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOT_FOUND"
    assert response.json()["trace_id"] == "t-9"
    assert service.lookups == [("dev", "t-9")]


@pytest.mark.parametrize(
    ("path", "field"),
    [
        ("/v1/status/.hidden", "trace_id"),
        ("/v1/status/a%0A", "trace_id"),
        ("/v1/status/t-1?env=qa", "env"),
    ],
)
def test_status_validates_what_it_is_asked(
    client: TestClient, service: StubService, path: str, field: str
) -> None:
    response = client.get(path)

    assert response.status_code == 422
    assert response.json()["message"] == f"Missing or invalid: {field}"
    assert service.lookups == []
