"""Turns every failure into the one error body the API promises.

Messages for client errors come from our own exceptions, which never carry upstream
text. Messages for server errors are fixed per code. What really happened goes to the
log, and the correlation id links the two.
"""

from __future__ import annotations

import re
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, Final, cast

from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

from foundry_unify.adapters.storage import TRACE_ID_PATTERN
from foundry_unify.core.errors import ERROR_POLICIES, ErrorCode, policy_for
from foundry_unify.core.exceptions import ProjectBaseError
from foundry_unify.utils.logging import get_logger

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

    from starlette.requests import Request
    from starlette.responses import Response

RETRY_AFTER_SECONDS: Final = 30
"""Pause suggested to callers. A document takes from seconds to minutes, so retrying
sooner mostly meets the same busy or restarting service."""

PUBLIC_MESSAGES: Final[dict[ErrorCode, str]] = {
    ErrorCode.SERVICE_BUSY: "All processing slots are in use.",
    ErrorCode.SHUTTING_DOWN: "The service is shutting down. Send the request again.",
    ErrorCode.STORAGE_UNAVAILABLE: "Artifact storage did not respond.",
    ErrorCode.DOCLING_UNAVAILABLE: "The document conversion service did not respond.",
    ErrorCode.DOCLING_BAD_RESPONSE: (
        "The document conversion service sent an unusable response."
    ),
    ErrorCode.DOCLING_TIMEOUT: "The document conversion took too long.",
    ErrorCode.STORAGE_DENIED: "Artifact storage refused access. An operator must act.",
    ErrorCode.DOCLING_REJECTED: (
        "The document conversion service refused the request. An operator must act."
    ),
    ErrorCode.INTERNAL_ERROR: "An unexpected error occurred.",
}
"""What a caller is told for each code with a 5xx status."""

_CODE_BY_STATUS: Final = {
    401: ErrorCode.UNAUTHORIZED,
    404: ErrorCode.NOT_FOUND,
    413: ErrorCode.PAYLOAD_TOO_LARGE,
}

logger = get_logger(__name__)


class ProcessingError(BaseModel):
    """Body of every error response."""

    error_code: ErrorCode
    trace_id: str | None = Field(
        description="The pipeline trace, or null when the request did not name one."
    )
    message: str = Field(description="For people. Automate on `error_code` instead.")
    retryable: bool = Field(description="Whether the same request can succeed later.")
    correlation_id: str | None = Field(
        description="Finds the log lines of this request."
    )


def error_response(
    request: Request,
    code: ErrorCode,
    message: str | None = None,
    status: int | None = None,
) -> JSONResponse:
    """Build an error response.

    Args:
        request (Request): The failed request. Its state supplies the trace and
            correlation ids.
        code (ErrorCode): What went wrong.
        message (str | None): Text for the caller. Ignored for server errors, which
            have a fixed text.
        status (int | None): HTTP status, when it is not the usual one for the code.

    Returns:
        JSONResponse: The response.
    """
    policy = ERROR_POLICIES[code]
    body = ProcessingError(
        error_code=code,
        trace_id=getattr(request.state, "trace_id", None),
        message=PUBLIC_MESSAGES.get(code) or message or "The request was refused.",
        retryable=policy.retryable,
        correlation_id=getattr(request.state, "correlation_id", None),
    )
    headers: dict[str, str] = {}
    if policy.retryable:
        headers["Retry-After"] = str(RETRY_AFTER_SECONDS)
    if code is ErrorCode.UNAUTHORIZED:
        headers["WWW-Authenticate"] = "API-Key"
    return JSONResponse(
        body.model_dump(mode="json"),
        status_code=status or policy.http_status,
        headers=headers,
    )


async def handle_project_error(request: Request, exc: ProjectBaseError) -> Response:
    """Answer an error raised on purpose by our own code.

    Args:
        request (Request): The failed request.
        exc (ProjectBaseError): The error.

    Returns:
        Response: The error response.
    """
    code, policy = policy_for(exc.error_code)
    context: dict[str, object] = {
        "error_code": code.value,
        "error": exc.message,
        "details": exc.details,
        "trace_id": getattr(request.state, "trace_id", None),
    }
    if policy.http_status < 500:
        logger.info("request_refused", **context)
    elif policy.retryable:
        logger.warning("request_failed", **context, exc_info=exc.__cause__)
    else:
        logger.error("request_failed", **context, exc_info=exc)
    return error_response(request, code, exc.message)


async def handle_validation_error(
    request: Request, exc: RequestValidationError
) -> Response:
    """Answer a request that does not fit the schema.

    Only field names from our own schema are repeated, never what was submitted. A
    missing, null or unknown ``source_track`` has its own code in the upstream contracts
    and outranks other problems.

    Args:
        request (Request): The failed request.
        exc (RequestValidationError): FastAPI's list of problems.

    Returns:
        Response: The error response.
    """
    if isinstance(exc.body, dict):
        trace_id = cast("dict[str, object]", exc.body).get("trace_id")
        if isinstance(trace_id, str) and re.fullmatch(TRACE_ID_PATTERN, trace_id):
            request.state.trace_id = trace_id

    locations = [cast("tuple[object, ...]", error["loc"]) for error in exc.errors()]
    if any(location[:2] == ("body", "source_track") for location in locations):
        code = ErrorCode.MISSING_SOURCE_TRACK
        message = "source_track must be 'document' or 'audio'"
    else:
        code = ErrorCode.INVALID_REQUEST
        fields = {part for loc in locations for part in loc[1:2] if type(part) is str}
        message = (
            f"Missing or invalid: {', '.join(sorted(fields))}"
            if fields
            else "The request body must be a JSON object"
        )
    logger.info("request_refused", error_code=code.value, error=message)
    return error_response(request, code, message)


async def handle_http_error(request: Request, exc: HTTPException) -> Response:
    """Answer an error raised by the web framework, such as an unknown path.

    Args:
        request (Request): The failed request.
        exc (HTTPException): The framework's error.

    Returns:
        Response: The error response.
    """
    status = exc.status_code
    fallback = ErrorCode.INVALID_REQUEST if status < 500 else ErrorCode.INTERNAL_ERROR
    code = _CODE_BY_STATUS.get(status, fallback)
    response = error_response(request, code, HTTPStatus(status).phrase, status)
    response.headers.update(exc.headers or {})
    return response


ERROR_HANDLERS: Final[
    dict[int | type[Exception], Callable[[Request, Any], Coroutine[Any, Any, Response]]]
] = {
    ProjectBaseError: handle_project_error,
    RequestValidationError: handle_validation_error,
    HTTPException: handle_http_error,
}
"""Handlers for ``FastAPI(exception_handlers=...)``.

Anything else is caught by the request context middleware."""


def error_docs(*codes: ErrorCode) -> dict[int | str, dict[str, object]]:
    """Describe error responses for the OpenAPI schema.

    Args:
        *codes (ErrorCode): Codes an endpoint can answer with.

    Returns:
        dict[int | str, dict[str, object]]: Value for a route's ``responses``.
    """
    by_status: dict[int, list[str]] = {}
    for code in codes:
        by_status.setdefault(ERROR_POLICIES[code].http_status, []).append(code.value)
    return {
        status: {"model": ProcessingError, "description": ", ".join(names)}
        for status, names in sorted(by_status.items())
    }
