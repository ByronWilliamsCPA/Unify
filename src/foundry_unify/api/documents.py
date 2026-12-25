"""The ``/v1`` routes: process a document and ask how it went.

The handlers are plain functions, so FastAPI runs them in its thread pool. The service
underneath blocks on storage and docling-serve.
"""

from __future__ import annotations

import unicodedata
from typing import TYPE_CHECKING, Annotated, Final, cast

from fastapi import APIRouter, Request
from pydantic import AfterValidator, BaseModel, StringConstraints

from foundry_unify.adapters.storage import TRACE_ID_PATTERN
from foundry_unify.api.errors import error_docs
from foundry_unify.contracts.output import ProcessingStatus, ProcessingTier, SourceTrack
from foundry_unify.core.config import Environment
from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import ResourceNotFoundError
from foundry_unify.jobs import JobState, ProcessingJob

if TYPE_CHECKING:
    from foundry_unify.service import DocumentService

_MAX_DOCUMENT_ID_LENGTH: Final = 256
# Control characters, and halves of a surrogate pair, which are not valid text.
_FORBIDDEN_CATEGORIES: Final = frozenset({"Cc", "Cs"})

_STATUS_ERRORS: Final = (
    ErrorCode.UNAUTHORIZED,
    ErrorCode.ENVIRONMENT_NOT_ALLOWED,
    ErrorCode.NOT_FOUND,
    ErrorCode.INVALID_REQUEST,
    ErrorCode.STORAGE_DENIED,
    ErrorCode.INTERNAL_ERROR,
    ErrorCode.STORAGE_UNAVAILABLE,
)


def _check_document_id(value: str) -> str:
    """Refuse ids that could be read as a path or break a log line.

    Args:
        value (str): The submitted id.

    Returns:
        str: The id, unchanged.

    Raises:
        ValueError: If it holds a control character, a slash or two dots in a row.
    """
    if (
        ".." in value
        or "/" in value
        or "\\" in value
        or any(unicodedata.category(char) in _FORBIDDEN_CATEGORIES for char in value)
    ):
        msg = "must not contain control characters, slashes or '..'"
        raise ValueError(msg)
    return value


TraceId = Annotated[str, StringConstraints(pattern=TRACE_ID_PATTERN)]
DocumentId = Annotated[
    str,
    StringConstraints(min_length=1, max_length=_MAX_DOCUMENT_ID_LENGTH),
    AfterValidator(_check_document_id),
]


class ProcessRequest(BaseModel):
    """Body of ``POST /v1/process``.

    Unknown fields are ignored, so that a newer caller keeps working with an older
    service.
    """

    trace_id: TraceId
    document_id: DocumentId
    source_track: SourceTrack
    env: Environment = "dev"


class ProcessResponse(BaseModel):
    """A written DoclingDOM."""

    trace_id: str
    document_id: str
    output_path: str
    processing_tier: ProcessingTier
    processing_status: ProcessingStatus


class StatusResponse(BaseModel):
    """What is known about a trace."""

    trace_id: str
    status: JobState
    output_path: str | None = None
    error_code: ErrorCode | None = None


router = APIRouter(prefix="/v1", tags=["documents"])


def _service(request: Request) -> DocumentService:
    """Get the service that the lifespan put on the request."""
    return cast("DocumentService", request.state.service)


@router.post(
    "/process",
    responses=error_docs(*(code for code in ErrorCode if code != ErrorCode.NOT_FOUND)),
)
def process(body: ProcessRequest, request: Request) -> ProcessResponse:
    """Process one document and wait for the result.

    This can take minutes. A caller that loses the connection can ask the status route.

    Args:
        body (ProcessRequest): What to process.
        request (Request): The incoming request.

    Returns:
        ProcessResponse: Where the DoclingDOM is and how complete it is.
    """
    # Error responses name the trace from here on.
    request.state.trace_id = body.trace_id
    outcome = _service(request).process(
        ProcessingJob(
            env=body.env,
            trace_id=body.trace_id,
            document_id=body.document_id,
            source_track=body.source_track,
        )
    )
    return ProcessResponse(
        trace_id=body.trace_id,
        document_id=body.document_id,
        output_path=outcome.output_path,
        processing_tier=outcome.processing_tier,
        processing_status=outcome.processing_status,
    )


@router.get("/status/{trace_id}", responses=error_docs(*_STATUS_ERRORS))
def status(
    trace_id: TraceId,
    request: Request,
    env: Environment = "dev",
) -> StatusResponse:
    """Report whether a trace is processing, completed or failed.

    ``completed`` means that a DoclingDOM exists, which may be partial or halted: read
    its ``processing_status``. Running and failed jobs are remembered by this process only. After a restart, only
    finished work is known, through the stored DoclingDOM.

    Args:
        trace_id (TraceId): Pipeline trace.
        request (Request): The incoming request.
        env (Environment): Pipeline environment.

    Returns:
        StatusResponse: The state of the trace.

    Raises:
        ResourceNotFoundError: If nothing is known about the trace.
    """
    request.state.trace_id = trace_id
    known = _service(request).status(env, trace_id)
    if known is None:
        msg = "There is no record of this trace"
        raise ResourceNotFoundError(msg, error_code=ErrorCode.NOT_FOUND)
    return StatusResponse(
        trace_id=trace_id,
        status=known.state,
        output_path=known.output_path,
        error_code=known.error_code,
    )
