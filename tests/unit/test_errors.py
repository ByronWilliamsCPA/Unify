"""Tests for the error code table and its description in the API."""

from __future__ import annotations

import pytest

from foundry_unify.api.errors import PUBLIC_MESSAGES, ProcessingError, error_docs
from foundry_unify.core.errors import ERROR_POLICIES, ErrorCode, policy_for


def test_every_code_has_a_policy() -> None:
    assert set(ERROR_POLICIES) == set(ErrorCode)


def test_exactly_the_server_errors_have_a_fixed_public_message() -> None:
    server_codes = {
        code for code, policy in ERROR_POLICIES.items() if policy.http_status >= 500
    }

    assert set(PUBLIC_MESSAGES) == server_codes


def test_of_the_client_errors_only_a_running_trace_is_worth_retrying() -> None:
    retryable = {
        code
        for code, policy in ERROR_POLICIES.items()
        if policy.retryable and policy.http_status < 500
    }

    assert retryable == {ErrorCode.ALREADY_PROCESSING}


@pytest.mark.parametrize("code", [None, "", "VALIDATION_ERROR"])
def test_unknown_code_is_an_internal_error(code: str | None) -> None:
    assert policy_for(code)[0] is ErrorCode.INTERNAL_ERROR


def test_documentation_groups_codes_by_status() -> None:
    documented = error_docs(
        ErrorCode.EMPTY_TRANSCRIPT,
        ErrorCode.UNAUTHORIZED,
        ErrorCode.MISSING_DOCLING_DOM,
    )

    assert documented == {
        401: {"model": ProcessingError, "description": "UNAUTHORIZED"},
        422: {
            "model": ProcessingError,
            "description": "EMPTY_TRANSCRIPT, MISSING_DOCLING_DOM",
        },
    }
