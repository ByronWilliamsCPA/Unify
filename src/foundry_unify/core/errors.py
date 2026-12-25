"""Error codes Unify returns, and what a caller should do about each.

One table keeps the wire behaviour in a single place: raise any exception from
:mod:`foundry_unify.core.exceptions` with an :class:`ErrorCode`, and the API layer
looks up the HTTP status and whether a retry can help.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final, NamedTuple


class ErrorCode(StrEnum):
    """Machine-readable failure reasons."""

    # Named by the Prepare-Doc, Prepare-Audio and Unify contracts.
    MISSING_SOURCE_TRACK = "MISSING_SOURCE_TRACK"
    MISSING_DOCLING_DOM = "MISSING_DOCLING_DOM"
    EMPTY_TRANSCRIPT = "EMPTY_TRANSCRIPT"

    # The caller must change something before trying again.
    INVALID_REQUEST = "INVALID_REQUEST"
    UNAUTHORIZED = "UNAUTHORIZED"
    ENVIRONMENT_NOT_ALLOWED = "ENVIRONMENT_NOT_ALLOWED"
    NOT_FOUND = "NOT_FOUND"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    INVALID_METADATA = "INVALID_METADATA"
    IDENTITY_MISMATCH = "IDENTITY_MISMATCH"
    ARTIFACT_NOT_FOUND = "ARTIFACT_NOT_FOUND"
    ARTIFACT_TOO_LARGE = "ARTIFACT_TOO_LARGE"
    SOURCE_AMBIGUOUS = "SOURCE_AMBIGUOUS"
    CONVERSION_FAILED = "CONVERSION_FAILED"

    # Transient. The same request may succeed later.
    ALREADY_PROCESSING = "ALREADY_PROCESSING"
    SERVICE_BUSY = "SERVICE_BUSY"
    SHUTTING_DOWN = "SHUTTING_DOWN"
    STORAGE_UNAVAILABLE = "STORAGE_UNAVAILABLE"
    DOCLING_UNAVAILABLE = "DOCLING_UNAVAILABLE"
    DOCLING_BAD_RESPONSE = "DOCLING_BAD_RESPONSE"
    DOCLING_TIMEOUT = "DOCLING_TIMEOUT"

    # An operator must fix the deployment.
    STORAGE_DENIED = "STORAGE_DENIED"
    DOCLING_REJECTED = "DOCLING_REJECTED"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class ErrorPolicy(NamedTuple):
    """How one error code appears on the wire.

    Attributes:
        http_status (int): Status code of the response.
        retryable (bool): Whether repeating the same request can succeed.
    """

    http_status: int
    retryable: bool = False


ERROR_POLICIES: Final[dict[ErrorCode, ErrorPolicy]] = {
    ErrorCode.MISSING_SOURCE_TRACK: ErrorPolicy(422),
    ErrorCode.MISSING_DOCLING_DOM: ErrorPolicy(422),
    ErrorCode.EMPTY_TRANSCRIPT: ErrorPolicy(422),
    ErrorCode.INVALID_REQUEST: ErrorPolicy(422),
    ErrorCode.UNAUTHORIZED: ErrorPolicy(401),
    ErrorCode.ENVIRONMENT_NOT_ALLOWED: ErrorPolicy(403),
    ErrorCode.NOT_FOUND: ErrorPolicy(404),
    ErrorCode.PAYLOAD_TOO_LARGE: ErrorPolicy(413),
    ErrorCode.INVALID_METADATA: ErrorPolicy(422),
    ErrorCode.IDENTITY_MISMATCH: ErrorPolicy(422),
    ErrorCode.ARTIFACT_NOT_FOUND: ErrorPolicy(404),
    ErrorCode.ARTIFACT_TOO_LARGE: ErrorPolicy(422),
    ErrorCode.SOURCE_AMBIGUOUS: ErrorPolicy(422),
    ErrorCode.CONVERSION_FAILED: ErrorPolicy(422),
    ErrorCode.ALREADY_PROCESSING: ErrorPolicy(409, retryable=True),
    ErrorCode.SERVICE_BUSY: ErrorPolicy(503, retryable=True),
    ErrorCode.SHUTTING_DOWN: ErrorPolicy(503, retryable=True),
    ErrorCode.STORAGE_UNAVAILABLE: ErrorPolicy(503, retryable=True),
    ErrorCode.DOCLING_UNAVAILABLE: ErrorPolicy(503, retryable=True),
    ErrorCode.DOCLING_BAD_RESPONSE: ErrorPolicy(502, retryable=True),
    ErrorCode.DOCLING_TIMEOUT: ErrorPolicy(504, retryable=True),
    ErrorCode.STORAGE_DENIED: ErrorPolicy(500),
    ErrorCode.DOCLING_REJECTED: ErrorPolicy(500),
    ErrorCode.INTERNAL_ERROR: ErrorPolicy(500),
}


def policy_for(code: str | None) -> tuple[ErrorCode, ErrorPolicy]:
    """Resolve an exception's code, treating anything unknown as an internal error.

    Args:
        code (str | None): The ``error_code`` carried by an exception.

    Returns:
        tuple[ErrorCode, ErrorPolicy]: The code to report and its wire behaviour.
    """
    try:
        known = ErrorCode(code) if code else ErrorCode.INTERNAL_ERROR
    except ValueError:
        known = ErrorCode.INTERNAL_ERROR
    return known, ERROR_POLICIES[known]
