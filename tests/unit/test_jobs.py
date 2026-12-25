"""Tests for admitting jobs and remembering how they ended."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from foundry_unify import jobs
from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import (
    BusinessLogicError,
    ExternalServiceError,
    ProjectBaseError,
    ValidationError,
)
from foundry_unify.jobs import JobRegistry, ProcessingJob

if TYPE_CHECKING:
    from foundry_unify.core.config import Environment


def make_job(trace_id: str = "t-1", env: Environment = "dev") -> ProcessingJob:
    return ProcessingJob(
        env=env, trace_id=trace_id, document_id="d", source_track="document"
    )


def fail(registry: JobRegistry, job: ProcessingJob, error: Exception) -> None:
    with pytest.raises(type(error)), registry.track(job):
        raise error


def test_job_is_running_only_while_it_holds_its_slot() -> None:
    registry = JobRegistry(max_concurrent=1)

    with registry.track(make_job()):
        assert registry.is_running("dev", "t-1")
        assert not registry.is_running("prod", "t-1")

    assert not registry.is_running("dev", "t-1")
    assert registry.last_failure("dev", "t-1") is None


def test_second_job_for_a_running_trace_is_refused() -> None:
    registry = JobRegistry(max_concurrent=2)

    with (
        registry.track(make_job()),
        pytest.raises(BusinessLogicError) as caught,
        registry.track(make_job()),
    ):
        pass

    assert caught.value.error_code == ErrorCode.ALREADY_PROCESSING


def test_same_trace_in_another_environment_is_a_different_job() -> None:
    registry = JobRegistry(max_concurrent=2)

    with registry.track(make_job(env="dev")), registry.track(make_job(env="prod")):
        assert registry.is_running("prod", "t-1")


def test_job_beyond_the_limit_is_refused_and_not_recorded_as_failed() -> None:
    registry = JobRegistry(max_concurrent=1)

    with (
        registry.track(make_job("t-1")),
        pytest.raises(ExternalServiceError) as caught,
        registry.track(make_job("t-2")),
    ):
        pass

    assert caught.value.error_code == ErrorCode.SERVICE_BUSY
    assert registry.last_failure("dev", "t-2") is None


def test_refusal_leaves_the_running_job_in_place() -> None:
    registry = JobRegistry(max_concurrent=1)

    with registry.track(make_job()):
        with pytest.raises(BusinessLogicError), registry.track(make_job()):
            pass

        assert registry.is_running("dev", "t-1")


@pytest.mark.parametrize(
    ("error", "recorded"),
    [
        (
            ValidationError("bad", error_code=ErrorCode.INVALID_METADATA),
            ErrorCode.INVALID_METADATA,
        ),
        (ProjectBaseError("odd", error_code="NOT_A_CODE"), ErrorCode.INTERNAL_ERROR),
        (RuntimeError("bug"), ErrorCode.INTERNAL_ERROR),
    ],
)
def test_failure_frees_the_slot_and_is_remembered(
    error: Exception, recorded: ErrorCode
) -> None:
    registry = JobRegistry(max_concurrent=1)

    fail(registry, make_job(), error)

    assert not registry.is_running("dev", "t-1")
    assert registry.last_failure("dev", "t-1") is recorded


def test_new_attempt_clears_the_earlier_failure() -> None:
    registry = JobRegistry(max_concurrent=1)
    fail(registry, make_job(), RuntimeError("bug"))

    with registry.track(make_job()):
        assert registry.last_failure("dev", "t-1") is None

    assert registry.last_failure("dev", "t-1") is None


def test_only_the_most_recent_failures_are_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(jobs, "_FAILURE_HISTORY", 2)
    registry = JobRegistry(max_concurrent=1)

    for trace_id in ("t-1", "t-2", "t-1", "t-3"):
        fail(registry, make_job(trace_id), RuntimeError("bug"))

    assert registry.last_failure("dev", "t-2") is None
    assert registry.last_failure("dev", "t-1") is ErrorCode.INTERNAL_ERROR
    assert registry.last_failure("dev", "t-3") is ErrorCode.INTERNAL_ERROR
