"""Local directory backend for pipeline artifacts, for development and tests.

The layout matches Google Cloud Storage, one directory per bucket below the root::

    {root} / {bucket} / {trace_id} / {stage} / {name}
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn
from uuid import uuid4

from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import (
    ExternalServiceError,
    ResourceNotFoundError,
    ValidationError,
)

if TYPE_CHECKING:
    from collections.abc import Generator
    from io import BufferedReader

    from foundry_unify.adapters.storage import ArtifactPath
    from foundry_unify.core.config import Environment

_TEMPORARY_PREFIX = ".unify-tmp-"

# What the file system says where GCS would answer 404: a parent that is a file and a
# name that is a directory are both simply "no such object" there.
_MISSING = (FileNotFoundError, NotADirectoryError, IsADirectoryError)


class LocalArtifactStore:
    """Reads and writes artifacts below a root directory.

    The root must exist: producers put their artifacts there first, so a missing root
    means a wrong path or a missing mount. Directories below it are created on write.

    Args:
        root (Path): Directory that holds the buckets.
        bucket_template (str): Bucket name with ``{env}`` for the environment.
    """

    def __init__(self, root: Path, bucket_template: str) -> None:
        self._root = root.resolve()
        self._bucket_template = bucket_template

    def read(self, path: ArtifactPath, *, max_bytes: int) -> bytes:
        """Read a whole file.

        Args:
            path (ArtifactPath): File to read.
            max_bytes (int): Refuse anything larger.

        Returns:
            bytes: The content.

        Raises:
            ResourceNotFoundError: If the file does not exist.
            ValidationError: If the file is larger than ``max_bytes``.
        """
        uri = self.uri(path)
        with _service_errors("read", uri):
            try:
                with _open_object(self._locate(path)) as stream:
                    content = stream.read(max_bytes + 1)
            except _MISSING as error:
                msg = "artifact does not exist"
                raise ResourceNotFoundError(
                    msg,
                    resource_type="artifact",
                    resource_id=uri,
                    error_code=ErrorCode.ARTIFACT_NOT_FOUND,
                ) from error
        if len(content) > max_bytes:
            msg = "artifact is larger than the configured limit"
            raise ValidationError(
                msg,
                details={"uri": uri, "max_bytes": max_bytes},
                error_code=ErrorCode.ARTIFACT_TOO_LARGE,
            )
        return content

    def list_names(self, directory: ArtifactPath) -> list[str]:
        """List the files below a stage directory, at any depth.

        Args:
            directory (ArtifactPath): Path with an empty name.

        Returns:
            list[str]: Names relative to the directory, sorted; empty if none.
        """
        with _service_errors("list", self.uri(directory)):
            base = self._locate(directory)
            if not base.is_dir():
                return []
            return sorted(
                (Path(parent) / name).relative_to(base).as_posix()
                for parent, _, names in os.walk(base, onerror=_reraise)
                for name in names
                if not name.startswith(_TEMPORARY_PREFIX)
            )

    def exists(self, path: ArtifactPath) -> bool:
        """Tell whether a file exists.

        Args:
            path (ArtifactPath): File to look for.

        Returns:
            bool: True when it exists.
        """
        with _service_errors("exists", self.uri(path)):
            return self._locate(path).is_file()

    def write_json(self, path: ArtifactPath, content: bytes) -> str:
        """Write a JSON file, replacing any earlier version atomically.

        Args:
            path (ArtifactPath): File to write.
            content (bytes): UTF-8 encoded JSON.

        Returns:
            str: URI of the written file.
        """
        uri = self.uri(path)
        # Without this, creating parent directories would create a mistyped root.
        self._require_root()
        with _service_errors("write", uri):
            target = self._locate(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            # Not tempfile, whose files only the current user can read: other services
            # may share this directory under another user.
            temporary = target.with_name(f"{_TEMPORARY_PREFIX}{uuid4().hex}")
            try:
                temporary.write_bytes(content)
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
        return uri

    def uri(self, path: ArtifactPath) -> str:
        """Build the URI other services use for a file.

        Args:
            path (ArtifactPath): File or directory.

        Returns:
            str: A ``file://`` URI, ending in a slash for a directory.
        """
        uri = self._unresolved(path).as_uri()
        return uri if path.name else f"{uri}/"

    def check(self) -> None:
        """Raise unless the root is a readable directory. Creates nothing."""
        self._require_root()

    def _require_root(self) -> None:
        """Reject a root that cannot hold the buckets.

        Raises:
            ExternalServiceError: If it is missing, not a directory or not readable.
        """
        # access() first: it answers False where is_dir() would raise.
        if not os.access(self._root, os.R_OK | os.X_OK) or not self._root.is_dir():
            msg = "artifact storage root is not a readable directory"
            raise ExternalServiceError(
                msg,
                service_name="local",
                details={"root": str(self._root)},
                error_code=ErrorCode.STORAGE_DENIED,
            )

    def _unresolved(self, path: ArtifactPath) -> Path:
        """Join the path below the root, without following links."""
        return self._root / self._bucket_name(path.env) / path.key

    def _bucket_name(self, env: Environment) -> str:
        """Name the directory that stands for an environment's bucket."""
        return self._bucket_template.format(env=env)

    def _locate(self, path: ArtifactPath) -> Path:
        """Find where a path really leads, refusing anything outside the root."""
        # #CRITICAL: security: names come from other services, and a symlink planted
        # below the root could point a valid name at any file on the host.
        # #VERIFY: follow every link first, then insist on still being below the root.
        # realpath rather than Path.resolve, which raises RuntimeError for link loops
        # on Python 3.12 and older.
        target = Path(os.path.realpath(self._unresolved(path)))
        if not target.is_relative_to(self._root):
            msg = "artifact path leaves the storage root"
            raise PermissionError(msg)
        return target


def _open_object(target: Path) -> BufferedReader:
    """Open a file for reading.

    Args:
        target (Path): File to open.

    Returns:
        BufferedReader: The open file.

    Raises:
        IsADirectoryError: If the name is a directory, on every system.
        PermissionError: If the file may not be read.
    """
    try:
        return target.open("rb")
    except PermissionError as error:
        # #EDGE: external-resources: Windows refuses to open a directory instead of
        # saying that it is one.
        # #VERIFY: any other refusal stays a refusal.
        if target.is_dir():
            raise IsADirectoryError(error.errno, "is a directory") from error
        raise


def _reraise(error: OSError) -> NoReturn:
    """Stop os.walk from skipping a directory it cannot read."""
    raise error


@contextmanager
def _service_errors(operation: str, uri: str) -> Generator[None]:
    """Turn file system failures into the service's own exceptions.

    Args:
        operation (str): What was being done, for the log.
        uri (str): What it was done to, for the log.

    Yields:
        None: Control to the wrapped calls.

    Raises:
        ExternalServiceError: If the wrapped calls fail.
    """
    try:
        yield
    except OSError as error:
        denied = isinstance(error, PermissionError)
        msg = (
            "artifact storage refused access"
            if denied
            else "artifact storage is unavailable"
        )
        raise ExternalServiceError(
            msg,
            service_name="local",
            details={
                "operation": operation,
                "uri": uri,
                "error_type": type(error).__name__,
                "reason": error.strerror or str(error),
            },
            error_code=(
                ErrorCode.STORAGE_DENIED if denied else ErrorCode.STORAGE_UNAVAILABLE
            ),
        ) from error
