"""Google Cloud Storage backend for pipeline artifacts.

The service account needs to list, get, create and delete objects in each
environment's bucket (``roles/storage.objectUser``). Delete is needed because GCS
treats replacing an object as deleting the old one.
"""

from __future__ import annotations

import io
from contextlib import contextmanager
from typing import TYPE_CHECKING, Protocol, TypedDict, Unpack, cast

from google.api_core.exceptions import (
    Forbidden,
    GoogleAPICallError,
    GoogleAPIError,
    NotFound,
    RetryError,
    Unauthorized,
)
from google.auth.exceptions import GoogleAuthError, TransportError
from google.cloud import storage  # pyright: ignore[reportMissingTypeStubs]
from google.cloud.storage.exceptions import (  # pyright: ignore[reportMissingTypeStubs]
    DataCorruption,
)
from google.cloud.storage.retry import (  # pyright: ignore[reportMissingTypeStubs]
    DEFAULT_RETRY,
)

from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import (
    ExternalServiceError,
    ResourceNotFoundError,
    ValidationError,
)

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable

    from _typeshed import ReadableBuffer
    from google.api_core.retry import Retry

    from foundry_unify.adapters.storage import ArtifactPath
    from foundry_unify.core.config import Environment, Settings

# The client's "auto" checksum falls back to MD5 when the crc32c extension is
# missing, and MD5 is unavailable on FIPS hosts.
_CHECKSUM = "crc32c"

# Readiness probes give up after a few seconds, so nobody sees a slower answer.
_CHECK_TIMEOUT_SECONDS = 5.0


class GcsArtifactStore:
    """Reads and writes artifacts in one bucket per environment.

    A missing bucket is reported as ``STORAGE_DENIED``: it is a deployment fault that
    no retry fixes. :meth:`read` and :meth:`exists` cannot tell it apart from a
    missing object, because GCS answers 404 to both; :meth:`check` finds it first.

    Args:
        client (storage.Client): Authenticated client, shared between threads.
        bucket_template (str): Bucket name with ``{env}`` for the environment.
        timeout_seconds (float): Limit for each HTTP exchange, and for how long a
            failing exchange keeps being retried.
        environments (tuple[Environment, ...]): Environments :meth:`check` covers.
    """

    def __init__(
        self,
        client: storage.Client,
        bucket_template: str,
        timeout_seconds: float,
        environments: tuple[Environment, ...],
    ) -> None:
        # #ASSUME: concurrency: several worker threads use this one client at once,
        # as the library's own transfer_manager does.
        # #VERIFY: keep to plain object calls; the client's batches are not shareable.
        self._client = cast("_Client", client)
        self._bucket_template = bucket_template
        self._limits: _CallLimits = {
            "timeout": timeout_seconds,
            "retry": DEFAULT_RETRY.with_timeout(timeout_seconds),
        }
        self._check_limits: _CallLimits = {
            "timeout": min(timeout_seconds, _CHECK_TIMEOUT_SECONDS),
            "retry": None,
        }
        self._environments = environments

    @classmethod
    def from_settings(cls, settings: Settings) -> GcsArtifactStore:
        """Build a store that uses Application Default Credentials.

        Args:
            settings (Settings): Service settings.

        Returns:
            GcsArtifactStore: The store. No bucket has been contacted yet.
        """
        with _service_errors("connect", f"gs://{settings.gcs_bucket_template}"):
            # Object calls need no project, so do not fail where none can be inferred.
            client = storage.Client(project=None)
        return cls(
            client,
            settings.gcs_bucket_template,
            settings.storage_timeout_seconds,
            settings.allowed_environments,
        )

    def read(self, path: ArtifactPath, *, max_bytes: int) -> bytes:
        """Read a whole object.

        Args:
            path (ArtifactPath): Object to read.
            max_bytes (int): Refuse anything larger.

        Returns:
            bytes: The content.

        Raises:
            ResourceNotFoundError: If the object does not exist.
            ValidationError: If the object is larger than ``max_bytes``.
        """
        uri = self.uri(path)
        with _service_errors("read", uri):
            try:
                return self._download(path, max_bytes)
            except NotFound as error:
                msg = "artifact does not exist"
                raise ResourceNotFoundError(
                    msg,
                    resource_type="artifact",
                    resource_id=uri,
                    error_code=ErrorCode.ARTIFACT_NOT_FOUND,
                ) from error
            except _LimitExceededError as error:
                msg = "artifact is larger than the configured limit"
                raise ValidationError(
                    msg,
                    details={"uri": uri, "max_bytes": max_bytes},
                    error_code=ErrorCode.ARTIFACT_TOO_LARGE,
                ) from error

    def list_names(self, directory: ArtifactPath) -> list[str]:
        """List the objects below a stage directory.

        Args:
            directory (ArtifactPath): Path with an empty name.

        Returns:
            list[str]: Names relative to the directory, sorted; empty if none.
        """
        prefix = directory.key
        with _service_errors("list", self.uri(directory)):
            blobs = self._client.list_blobs(
                self._bucket_name(directory.env),
                prefix=prefix,
                fields="items(name),nextPageToken",
                **self._limits,
            )
            keys = [blob.name for blob in blobs]
        # Keys ending in a slash are the empty objects consoles create as folders.
        return sorted(key.removeprefix(prefix) for key in keys if key[-1:] != "/")

    def exists(self, path: ArtifactPath) -> bool:
        """Tell whether an object exists.

        Args:
            path (ArtifactPath): Object to look for.

        Returns:
            bool: True when it exists.
        """
        with _service_errors("exists", self.uri(path)):
            return self._blob(path).exists(**self._limits)

    def write_json(self, path: ArtifactPath, content: bytes) -> str:
        """Write a JSON object, replacing any earlier version atomically.

        Args:
            path (ArtifactPath): Object to write.
            content (bytes): UTF-8 encoded JSON.

        Returns:
            str: URI of the written object.
        """
        uri = self.uri(path)
        with _service_errors("write", uri):
            # Retried without a generation precondition: sending the same bytes twice
            # leaves the same object behind.
            self._blob(path).upload_from_string(
                content,
                content_type="application/json",
                checksum=_CHECKSUM,
                **self._limits,
            )
        return uri

    def uri(self, path: ArtifactPath) -> str:
        """Build the URI other services use for an object.

        Args:
            path (ArtifactPath): Object or directory.

        Returns:
            str: ``gs://bucket/key``.
        """
        return f"gs://{self._bucket_name(path.env)}/{path.key}"

    def check(self) -> None:
        """Raise unless every configured environment's bucket can be listed.

        Listing is used because reading a bucket's metadata needs a bucket-level
        permission that the service has no other use for. Write access is not proven.
        """
        for env in self._environments:
            bucket = self._bucket_name(env)
            with _service_errors("check", f"gs://{bucket}"):
                blobs = self._client.list_blobs(
                    bucket, max_results=1, fields="items(name)", **self._check_limits
                )
                next(iter(blobs), None)

    def _bucket_name(self, env: Environment) -> str:
        """Name the bucket that holds an environment's artifacts."""
        return self._bucket_template.format(env=env)

    def _blob(self, path: ArtifactPath) -> _Blob:
        """Refer to an object without contacting the service."""
        return self._client.bucket(self._bucket_name(path.env)).blob(path.key)

    def _download(self, path: ArtifactPath, max_bytes: int) -> bytes:
        """Fetch an object, giving up as soon as it proves too large."""
        described = self._blob(path)
        described.reload(**self._limits)
        if described.size > max_bytes:
            raise _LimitExceededError

        # A fresh blob, because the described one is pinned to its generation and
        # would answer 404 if a producer replaced the object in between.
        sink = _CappedBuffer(max_bytes)
        self._blob(path).download_to_file(sink, checksum=_CHECKSUM, **self._limits)
        return sink.getvalue()


class _CallLimits(TypedDict):
    """Keyword arguments every call to the library takes."""

    timeout: float
    retry: Retry | None


# The library ships no types, and what a type checker infers from its default values
# is wrong (a float timeout is rejected). These describe the calls made above.
class _Blob(Protocol):
    """One object."""

    name: str
    size: int

    def reload(self, **limits: Unpack[_CallLimits]) -> None:
        """Fetch the object's metadata."""
        ...

    def exists(self, **limits: Unpack[_CallLimits]) -> bool:
        """Ask whether the object is there."""
        ...

    def download_to_file(
        self,
        file_obj: io.BytesIO,
        *,
        checksum: str,
        **limits: Unpack[_CallLimits],
    ) -> None:
        """Stream the content into a file."""
        ...

    def upload_from_string(
        self,
        data: bytes,
        *,
        content_type: str,
        checksum: str,
        **limits: Unpack[_CallLimits],
    ) -> None:
        """Replace the content."""
        ...


class _Bucket(Protocol):
    """One bucket."""

    def blob(self, blob_name: str) -> _Blob:
        """Refer to an object."""
        ...


class _Client(Protocol):
    """The storage client."""

    def bucket(self, bucket_name: str) -> _Bucket:
        """Refer to a bucket."""
        ...

    def list_blobs(
        self,
        bucket_or_name: str,
        *,
        fields: str,
        prefix: str | None = None,
        max_results: int | None = None,
        **limits: Unpack[_CallLimits],
    ) -> Iterable[_Blob]:
        """Iterate over objects, fetching pages as needed."""
        ...


class _LimitExceededError(Exception):
    """An object turned out to be larger than the reader allows."""


class _CappedBuffer(io.BytesIO):
    """Stops a download as soon as it passes the limit.

    The size read beforehand is not enough: the object can be replaced in between,
    and gzip-encoded objects expand while they are read. A byte range is not used to
    enforce the limit because the client skips the checksum of a ranged response.
    """

    def __init__(self, limit: int) -> None:
        super().__init__()
        self._limit = limit

    def write(self, data: ReadableBuffer, /) -> int:
        """Keep one chunk, unless it passes the limit."""
        written = super().write(data)
        if self.tell() > self._limit:
            raise _LimitExceededError
        return written


@contextmanager
def _service_errors(operation: str, target: str) -> Generator[None]:
    """Turn client library failures into the service's own exceptions.

    Args:
        operation (str): What was being done, for the log.
        target (str): What it was done to, for the log.

    Yields:
        None: Control to the wrapped calls.

    Raises:
        ExternalServiceError: If the wrapped calls fail.
    """
    try:
        yield
    except (GoogleAPIError, GoogleAuthError, DataCorruption, OSError) as error:
        # requests' exceptions are OSErrors, and so are plain socket failures.
        denied = _is_denied(error)
        reason = _reason(error)
        msg = (
            "artifact storage refused access"
            if denied
            else "artifact storage is unavailable"
        )
        raise ExternalServiceError(
            msg,
            service_name="gcs",
            status_code=reason.code if isinstance(reason, GoogleAPICallError) else None,
            details={
                "operation": operation,
                "uri": target,
                "error_type": type(reason).__name__,
            },
            error_code=(
                ErrorCode.STORAGE_DENIED if denied else ErrorCode.STORAGE_UNAVAILABLE
            ),
        ) from error


def _reason(error: Exception) -> BaseException | None:
    """Unwrap a RetryError, which only says that time ran out."""
    return error.__cause__ if isinstance(error, RetryError) else error


def _is_denied(error: Exception) -> bool:
    """Tell whether access was refused, so that retrying is pointless."""
    if isinstance(error, GoogleAuthError):
        # An unreachable metadata server surfaces as a RefreshError caused by a
        # TransportError, which says nothing about the credentials.
        causes = (error, error.__cause__)
        return not (
            error.retryable  # pyright: ignore[reportUnknownMemberType]
            or any(isinstance(cause, TransportError) for cause in causes)
        )
    # Reads handle their own 404s, so NotFound here means the bucket is missing.
    return isinstance(error, (Forbidden, Unauthorized, NotFound))
