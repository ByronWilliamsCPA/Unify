"""Client for docling-serve's asynchronous conversion API.

The synchronous route gives up after 120 s and leaves the job running, so a file is
submitted, polled and fetched instead, all against one deadline. Replicas of
docling-serve must share their tasks, or a poll can reach one that never heard of it.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Final, NamedTuple, TypeVar, cast

import httpx
import pydantic

from foundry_unify.contracts.docling import (
    ConversionIssue,
    ConvertResponse,
    DoclingResponseModel,
)
from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import APIError, ConversionTaskError
from foundry_unify.utils.logging import get_logger

if TYPE_CHECKING:
    from collections.abc import Callable

    from foundry_unify.core.config import Settings
    from foundry_unify.routing.conversion import ConversionOptions

logger = get_logger(__name__)

_SERVICE: Final = "docling-serve"
_SUBMIT_PATH: Final = "/v1/convert/file/async"
# The task id comes from the server and is put into a URL path.
_TASK_ID: Final = re.compile(r"[A-Za-z0-9_-]{1,128}")
_UNSAFE_IN_NAME: Final = re.compile(r"[^A-Za-z0-9._-]+")
# docling stops itself a little before Unify gives up, and returns the pages it has.
_DOCUMENT_TIMEOUT_SHARE: Final = 0.9
_FIRST_BACKOFF_SECONDS: Final = 0.5
_MAX_BACKOFF_SECONDS: Final = 10.0
# For failures where the server may already be working on the request.
_CAUTIOUS_ATTEMPTS: Final = 2
# How long status and result requests wait out a server that is restarting or busy.
_OUTAGE_GRACE_SECONDS: Final = 60.0
_BUSY_STATUSES: Final = frozenset({429, 502, 503})
_CONNECTION_FAULTS: Final = (
    httpx.ConnectTimeout,
    httpx.NetworkError,
    httpx.RemoteProtocolError,
)
_CHECK_TIMEOUT_SECONDS: Final = 5.0
_DETAIL_CHARS: Final = 500
# Task failure categories that blame the file rather than the service.
_DOCUMENT_FAILURES: Final = frozenset({"backend_failure", "policy"})

_ModelT = TypeVar("_ModelT", bound=pydantic.BaseModel)


@dataclass(frozen=True, slots=True)
class DoclingClientConfig:
    """Limits of the client.

    Attributes:
        timeout_seconds (float): Time limit for one conversion, end to end.
        request_timeout_seconds (float): Time limit for one HTTP exchange.
        poll_interval_seconds (float): Pause between status polls.
        max_attempts (int): Tries per HTTP exchange on transient failures. Status
            and result requests also wait out a short outage.
        max_response_bytes (int): Largest accepted response body.
    """

    timeout_seconds: float
    request_timeout_seconds: float
    poll_interval_seconds: float
    max_attempts: int
    max_response_bytes: int


class _TaskFailure(DoclingResponseModel):
    """Why a task failed, when the server says."""

    category: str = "unknown"


class _TaskState(DoclingResponseModel):
    """Reply of the submit and status routes."""

    task_id: str
    task_status: str
    error_message: str | None = None
    failure: _TaskFailure | None = None


class _TaskError(ConversionTaskError):
    """A task the server lost or could not run, worth one fresh submission."""


class _Upload(NamedTuple):
    """Multipart body of a submission."""

    files: dict[str, tuple[str, bytes]]
    data: dict[str, str | list[str]]


class _Reply(NamedTuple):
    """What one HTTP exchange returned."""

    status: int
    retry_after: float
    body: bytearray


class DoclingServeClient:
    """Converts files through docling-serve. Safe to share between threads.

    Args:
        http (httpx.Client): Client with ``base_url`` set; closed by ``close``.
        config (DoclingClientConfig): Limits to apply.
        sleep (Callable[[float], None]): Waits between polls and retries.
        clock (Callable[[], float]): Monotonic time in seconds.
    """

    def __init__(
        self,
        http: httpx.Client,
        config: DoclingClientConfig,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._http = http
        self._config = config
        self._sleep = sleep
        self._clock = clock

    def close(self) -> None:
        """Release the connections."""
        self._http.close()

    def convert(
        self, file_name: str, content: bytes, options: ConversionOptions
    ) -> ConvertResponse:
        """Convert one file and wait for the result.

        A task that the server lost or could not run is submitted once more. A result
        over ``options.max_result_bytes`` or the client's own limit, whichever is
        less, is refused while it is still arriving.

        Args:
            file_name (str): Name including the extension, which selects the format.
            content (bytes): File content.
            options (ConversionOptions): How to convert it.

        Returns:
            ConvertResponse: The result. Its status may be ``failure``, which means
                this file could not be converted.

        Raises:
            APIError: With a ``DOCLING_*`` code, when the service itself failed.
                ``DOCLING_TIMEOUT`` also covers a conversion that docling-serve cut
                short, whose pages would be incomplete. With ``ARTIFACT_TOO_LARGE``
                when the result is over the size limit, and ``SHUTTING_DOWN`` when the
                client has been closed. It is a ``ConversionTaskError`` when the
                server lost or could not run the task both times.
        """
        deadline = self._clock() + self._config.timeout_seconds
        upload = _Upload(
            {"files": (_upload_name(file_name), content)}, _form_fields(options)
        )
        max_bytes = self._config.max_response_bytes
        if options.max_result_bytes is not None:
            max_bytes = min(max_bytes, options.max_result_bytes)
        resubmitted = False
        while True:
            try:
                return self._convert_once(upload, deadline, max_bytes)
            except APIError as exc:
                if resubmitted or not isinstance(exc, _TaskError):
                    raise
                resubmitted = True
                logger.warning("docling_task_resubmitted", reason=exc.message)

    def check(self) -> None:
        """Raise ``APIError`` (``DOCLING_UNAVAILABLE``) unless the service is ready."""
        timeout = min(_CHECK_TIMEOUT_SECONDS, self._config.request_timeout_seconds)
        try:
            response = self._http.get("/ready", timeout=timeout)
            # Older servers have no readiness route.
            if response.status_code == HTTPStatus.NOT_FOUND:
                response = self._http.get("/health", timeout=timeout)
        except httpx.RequestError as exc:
            msg = "docling-serve is unreachable"
            raise _error(
                ErrorCode.DOCLING_UNAVAILABLE, msg, reason=type(exc).__name__
            ) from exc
        if response.status_code != HTTPStatus.OK:
            msg = "docling-serve is not ready"
            raise _error(
                ErrorCode.DOCLING_UNAVAILABLE, msg, status_code=response.status_code
            )

    def _convert_once(
        self, upload: _Upload, deadline: float, max_bytes: int
    ) -> ConvertResponse:
        """Submit the file, wait for the task and fetch its result."""
        task_id = self._submit(upload, deadline)
        while True:
            reply = self._request(f"/v1/status/poll/{task_id}", deadline)
            if reply.status == HTTPStatus.NOT_FOUND:
                raise _task_lost()
            state = _parse(_TaskState, reply.body)
            match state.task_status:
                case "pending" | "started":
                    left = max(0.0, deadline - self._clock())
                    self._sleep(min(self._config.poll_interval_seconds, left))
                case "success" | "partial_success" | "skipped":
                    return self._fetch_result(task_id, deadline, max_bytes)
                case "failure":
                    return _task_failure(state)
                case _:
                    msg = "docling-serve reported an unknown task status"
                    raise _error(ErrorCode.DOCLING_BAD_RESPONSE, msg)

    def _submit(self, upload: _Upload, deadline: float) -> str:
        """Start a task with the time left as its limit; return its id."""
        limit = (deadline - self._clock()) * _DOCUMENT_TIMEOUT_SHARE
        data = {**upload.data, "document_timeout": f"{limit:.3f}"}
        reply = self._request(_SUBMIT_PATH, deadline, _Upload(upload.files, data))
        if reply.status == HTTPStatus.NOT_FOUND:
            raise _rejected(reply)
        task_id = _parse(_TaskState, reply.body).task_id
        if not _TASK_ID.fullmatch(task_id):
            msg = "docling-serve returned an unusable task id"
            raise _error(ErrorCode.DOCLING_BAD_RESPONSE, msg)
        return task_id

    def _fetch_result(
        self, task_id: str, deadline: float, max_bytes: int
    ) -> ConvertResponse:
        """Get the result of a finished task and check its shape."""
        reply = self._request(f"/v1/result/{task_id}", deadline, max_bytes=max_bytes)
        if reply.status == HTTPStatus.NOT_FOUND:
            raise _task_lost()
        response = _parse(ConvertResponse, reply.body)
        response.wire_bytes = len(reply.body)
        # A converted document without its JSON means the service broke the
        # contract; passing it on would blame the file.
        converted = response.status in {"success", "partial_success"}
        if "document" not in response.model_fields_set or (
            converted and response.document.json_content is None
        ):
            msg = "docling-serve returned a result without a document"
            raise _error(ErrorCode.DOCLING_BAD_RESPONSE, msg)
        # #CRITICAL: data-integrity: a run cut off by document_timeout still arrives
        # as a result, with pages missing. Passing it on would replace a complete DOM
        # with a truncated one, or blame the file when no page finished.
        # #VERIFY: a timeout in the pipeline itself is the retryable DOCLING_TIMEOUT.
        # One in the reading-order step only affects order and stays a warning.
        if response.status != "success" and any(
            issue.component_type == "pipeline" and issue.category == "timeout"
            for issue in response.errors
        ):
            raise _timed_out()
        return response

    def _request(
        self,
        path: str,
        deadline: float,
        upload: _Upload | None = None,
        *,
        max_bytes: int | None = None,
    ) -> _Reply:
        """Send one request, retrying transient failures.

        A POST is sent when ``upload`` is given, otherwise a GET. Returns a 2xx
        reply, or a 404 for the caller to interpret; anything else raises.

        A POST may start a job, so it gets ``max_attempts`` tries. A GET changes
        nothing, so while the server is unreachable or busy it is repeated for up to
        ``_OUTAGE_GRACE_SECONDS``, which covers a restart.

        ``max_bytes`` is passed on to :meth:`_exchange`.
        """
        attempt = 0
        failures = 0  # the tries that count against max_attempts
        give_up_at: float | None = None
        while True:
            attempt += 1
            retry_after = 0.0
            cause: httpx.RequestError | None = None
            try:
                reply = self._exchange(path, deadline, upload, max_bytes=max_bytes)
            except httpx.RequestError as exc:
                cause = exc
                failure, cautious = _transport_failure(exc, posted=upload is not None)
                outage = isinstance(exc, _CONNECTION_FAULTS)
            else:
                if reply.status == HTTPStatus.NOT_FOUND or httpx.codes.is_success(
                    reply.status
                ):
                    return reply
                failure, cautious = _status_failure(reply)
                outage = reply.status in _BUSY_STATUSES
                retry_after = reply.retry_after
            backoff = min(
                _FIRST_BACKOFF_SECONDS * 2.0 ** (attempt - 1), _MAX_BACKOFF_SECONDS
            )
            delay = max(retry_after, backoff)
            if upload is None and outage:
                if give_up_at is None:
                    give_up_at = self._clock() + _OUTAGE_GRACE_SECONDS
                # A Retry-After is the server's own estimate, so it does not use up
                # the grace; the time limit below still bounds it.
                exhausted = self._clock() + backoff > give_up_at
            else:
                failures += 1
                attempts = self._config.max_attempts
                if cautious:
                    attempts = min(attempts, _CAUTIOUS_ATTEMPTS)
                exhausted = failures >= attempts
            if exhausted or delay >= deadline - self._clock():
                raise failure from cause
            logger.warning(
                "docling_request_retried", reason=failure.message, delay=delay
            )
            self._sleep(delay)

    def _exchange(
        self,
        path: str,
        deadline: float,
        upload: _Upload | None,
        *,
        max_bytes: int | None,
    ) -> _Reply:
        """Perform one HTTP exchange within the deadline.

        ``max_bytes`` caps the body of a successful reply; None applies the client's
        limit. An error reply always gets the client's limit, so that a small one
        left for a result cannot hide why the request failed.
        """
        # #EDGE: concurrency: at shutdown the client is closed while threads may
        # still be converting for requests that were cut off.
        # #VERIFY: report that as SHUTTING_DOWN. httpx would raise a RuntimeError,
        # which is logged as a defect in Unify.
        if self._http.is_closed:
            msg = "The service is shutting down"
            raise _error(ErrorCode.SHUTTING_DOWN, msg)
        # #CRITICAL: external resources: docling-serve may hang or send without end.
        # #VERIFY: each exchange gets at most the time left, and the body is bounded.
        left = deadline - self._clock()
        if left <= 0:
            raise _timed_out()
        body = bytearray()
        with self._http.stream(
            "GET" if upload is None else "POST",
            path,
            files=None if upload is None else upload.files,
            data=None if upload is None else upload.data,
            timeout=min(self._config.request_timeout_seconds, left),
        ) as response:
            limit = self._config.max_response_bytes
            if max_bytes is not None and response.is_success:
                limit = max_bytes
            # No chunk size: httpx would hold a trickle back until a chunk filled.
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > limit:
                    # Not retryable: the same file gives the same result.
                    msg = "The conversion result is larger than the configured limit"
                    raise _error(ErrorCode.ARTIFACT_TOO_LARGE, msg)
                if self._clock() >= deadline:
                    raise _timed_out()
        header = cast("str", response.headers.get("retry-after", ""))
        # The HTTP-date form is ignored; the normal backoff applies to it.
        retry_after = float(header) if header.isascii() and header.isdigit() else 0.0
        return _Reply(response.status_code, retry_after, body)


def open_docling_client(settings: Settings) -> DoclingServeClient:
    """Create the client for the configured docling-serve. Close it when done.

    Args:
        settings (Settings): Service settings.

    Returns:
        DoclingServeClient: A ready client.
    """
    headers: dict[str, str] = {}
    if settings.docling_api_key is not None:
        headers["X-Api-Key"] = settings.docling_api_key.get_secret_value()
    # #ASSUME: security: docling-serve is an internal host that is reached directly.
    # trust_env=False keeps HTTP_PROXY and netrc from sending documents and the key
    # through a proxy that nobody chose for this service.
    # #VERIFY: a deployment that needs a proxy or a private CA needs its own setting.
    http = httpx.Client(
        base_url=settings.docling_serve_url,
        headers=headers,
        follow_redirects=False,
        trust_env=False,
        timeout=settings.docling_request_timeout_seconds,
    )
    config = DoclingClientConfig(
        timeout_seconds=settings.docling_timeout_seconds,
        request_timeout_seconds=settings.docling_request_timeout_seconds,
        poll_interval_seconds=settings.docling_poll_interval_seconds,
        max_attempts=settings.docling_max_attempts,
        max_response_bytes=settings.max_docling_response_bytes,
    )
    return DoclingServeClient(http, config)


def _form_fields(options: ConversionOptions) -> dict[str, str | list[str]]:
    """Build the form fields. docling-serve silently drops names it does not know.

    Args:
        options (ConversionOptions): How to convert the file.

    Returns:
        dict[str, str | list[str]]: Fields; a list is sent as a repeated field.
    """
    flags = {
        "include_images": False,
        "do_pdf_heading_hierarchy": True,
        "do_ocr": options.do_ocr,
        "force_ocr": options.force_ocr,
        "do_table_structure": options.do_table_structure,
        "do_code_enrichment": options.do_code_enrichment,
        "do_formula_enrichment": options.do_formula_enrichment,
    }
    fields: dict[str, str | list[str]] = {
        "to_formats": "json",
        "pipeline": options.pipeline,
        "image_export_mode": "placeholder",
        "ocr_preset": options.ocr_preset,
        "table_mode": options.table_mode,
    }
    fields.update({name: "true" if on else "false" for name, on in flags.items()})
    if options.ocr_lang:
        fields["ocr_lang"] = list(options.ocr_lang)
    if options.page_range is not None:
        # The two numbers of the array are two fields of the same name.
        fields["page_range"] = [str(page) for page in options.page_range]
    if options.pipeline == "vlm":
        # #ASSUME: external resources: without a preset docling-serve runs a fixed
        # local model, not the preset it is configured with. "default" names that one.
        # #VERIFY: recheck when docling-serve is upgraded.
        fields["vlm_pipeline_preset"] = options.vlm_preset or "default"
    return fields


def _upload_name(file_name: str) -> str:
    """Make a plain ASCII name that keeps the extension.

    Args:
        file_name (str): Name from storage, which upstream input can influence.

    Returns:
        str: A name that is safe in a multipart header.
    """
    path = PurePosixPath(file_name.replace("\\", "/"))
    stem = _UNSAFE_IN_NAME.sub("_", path.stem).lstrip(".")[:100]
    suffix = _UNSAFE_IN_NAME.sub("", path.suffix)[:16]
    return f"{stem or 'document'}{suffix}"


# Python 3.11, which the project supports, has no type parameter syntax.
def _parse(model: type[_ModelT], body: bytearray) -> _ModelT:
    """Read a reply into a model."""
    try:
        return model.model_validate_json(body)
    except pydantic.ValidationError as exc:
        msg = "docling-serve returned a response that could not be read"
        # pydantic quotes its input, which can hold document text: no chaining.
        raise _error(
            ErrorCode.DOCLING_BAD_RESPONSE, msg, errors=exc.error_count()
        ) from None


def _error(code: ErrorCode, message: str, **details: object) -> APIError:
    """Build a service error whose context is logged, not returned."""
    return APIError(message, service_name=_SERVICE, details=details, error_code=code)


def _timed_out() -> APIError:
    """Build the error for a missed deadline."""
    msg = "docling-serve did not finish in time"
    return _error(ErrorCode.DOCLING_TIMEOUT, msg)


def _task_lost() -> _TaskError:
    """Build the error for a task the server no longer knows."""
    msg = "docling-serve lost the conversion task"
    return _TaskError(
        msg, service_name=_SERVICE, error_code=ErrorCode.DOCLING_UNAVAILABLE
    )


def _task_failure(state: _TaskState) -> ConvertResponse:
    """Decide who is to blame for a failed task.

    A file docling cannot read normally ends as a successful task whose result says
    ``failure``. A failed task therefore points at the service, such as an OCR model
    that will not load or a crash, unless its category says otherwise. Only the Redis
    and Ray engines of docling-serve name a category at all.

    A file at fault gives a ``failure`` result. A server-side timeout raises at once,
    because another try would repeat it; anything else is tried once more.
    """
    category = state.failure.category if state.failure else "unknown"
    if category in _DOCUMENT_FAILURES:
        issue = ConversionIssue(
            component_type="user_input",
            error_message="docling-serve rejected the document",
        )
        return ConvertResponse(status="failure", errors=[issue])
    reported = (state.error_message or "")[:_DETAIL_CHARS]
    if category == "timeout":
        msg = "docling-serve did not finish in time"
        raise _error(ErrorCode.DOCLING_TIMEOUT, msg, category=category, error=reported)
    msg = "docling-serve could not run the conversion"
    raise _TaskError(
        msg,
        service_name=_SERVICE,
        details={"category": category, "error": reported},
        error_code=ErrorCode.DOCLING_UNAVAILABLE,
    )


def _rejected(reply: _Reply) -> APIError:
    """Build the error for a request a retry cannot fix."""
    msg = "docling-serve rejected the request"
    return _error(
        ErrorCode.DOCLING_REJECTED,
        msg,
        status_code=reply.status,
        response=reply.body[:_DETAIL_CHARS].decode("utf-8", "replace"),
    )


def _status_failure(reply: _Reply) -> tuple[APIError, bool]:
    """Return the error for a status worth retrying, and whether to retry only once."""
    busy = reply.status in _BUSY_STATUSES
    if not busy and not httpx.codes.is_server_error(reply.status):
        raise _rejected(reply)
    msg = "docling-serve is failing or overloaded"
    error = _error(ErrorCode.DOCLING_UNAVAILABLE, msg, status_code=reply.status)
    return error, not busy


def _transport_failure(
    exc: httpx.RequestError, *, posted: bool
) -> tuple[APIError, bool]:
    """Classify a request that got no usable reply.

    Args:
        exc (httpx.RequestError): What httpx raised.
        posted (bool): Whether the request was the upload.

    Returns:
        tuple[APIError, bool]: The error to raise when retries run out, and whether
            to retry only once.
    """
    unsent = isinstance(
        exc, httpx.ConnectError | httpx.ConnectTimeout | httpx.PoolTimeout
    )
    if isinstance(exc, httpx.DecodingError):
        code, msg = ErrorCode.DOCLING_BAD_RESPONSE, "docling-serve sent a garbled body"
    elif isinstance(exc, httpx.ReadTimeout | httpx.WriteTimeout):
        code, msg = ErrorCode.DOCLING_TIMEOUT, "docling-serve did not answer in time"
    else:
        code, msg = ErrorCode.DOCLING_UNAVAILABLE, "docling-serve is unreachable"
    # An upload that may have arrived may have started a job; do not start many.
    return _error(code, msg, reason=type(exc).__name__), posted and not unsent
