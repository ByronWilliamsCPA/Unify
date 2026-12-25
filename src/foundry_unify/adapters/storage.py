"""Artifact storage interface and the pipeline's canonical paths.

Every stage of the Foundry pipeline shares one bucket per environment::

    {trace_id}/00-source/        raw upload, written by Ingest
    {trace_id}/01-preprocessed/  DocumentMetadata.json and corrected page images
    {trace_id}/02-transcribed/   TranscriptMetadata.json
    {trace_id}/03-docling-dom/   DoclingDOM.json, written by Unify
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import ValidationError

if TYPE_CHECKING:
    from foundry_unify.core.config import Environment

TRACE_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"

_TRACE_ID = re.compile(TRACE_ID_PATTERN)
_UNSAFE_NAME = re.compile(r"[\x00-\x1f\x7f\\]")
_MAX_NAME_LENGTH = 512


class Stage(StrEnum):
    """Pipeline stage directories."""

    SOURCE = "00-source"
    PREPROCESSED = "01-preprocessed"
    TRANSCRIBED = "02-transcribed"
    DOCLING_DOM = "03-docling-dom"


@dataclass(frozen=True, slots=True)
class ArtifactPath:
    """A validated location inside the pipeline's storage layout.

    Attributes:
        env (Environment): Pipeline environment, which selects the bucket.
        trace_id (str): Pipeline trace that owns the artifact.
        stage (Stage): Stage directory.
        name (str): Object name below the stage directory; empty for the directory.
    """

    env: Environment
    trace_id: str
    stage: Stage
    name: str = ""

    def __post_init__(self) -> None:
        # #CRITICAL: security: trace ids and names come from requests and from other
        # services' JSON, and end up in object keys and local file paths.
        # #VERIFY: reject separators and dot segments here, the one place every
        # backend's paths pass through.
        if not _TRACE_ID.fullmatch(self.trace_id):
            msg = "trace_id contains characters that are not allowed"
            raise ValidationError(
                msg, field="trace_id", error_code=ErrorCode.INVALID_REQUEST
            )
        if self.name and not _is_safe_name(self.name):
            msg = "artifact name is not a safe relative path"
            raise ValidationError(
                msg, field="name", error_code=ErrorCode.INVALID_METADATA
            )

    @property
    def key(self) -> str:
        """Object key within the environment's bucket.

        Returns:
            str: The key, ending in a slash when the path is a directory.
        """
        return f"{self.trace_id}/{self.stage.value}/{self.name}"

    def child(self, name: str) -> ArtifactPath:
        """Point at an object in the same stage directory.

        Args:
            name (str): Object name below the stage directory.

        Returns:
            ArtifactPath: The validated path.
        """
        return ArtifactPath(self.env, self.trace_id, self.stage, name)


def _is_safe_name(name: str) -> bool:
    if len(name) > _MAX_NAME_LENGTH or _UNSAFE_NAME.search(name):
        return False
    return all(part not in {"", ".", ".."} for part in name.split("/"))


class ArtifactStore(Protocol):
    """Reads and writes pipeline artifacts.

    Implementations are synchronous and must be safe to call from several threads.
    They raise :class:`~foundry_unify.core.exceptions.ResourceNotFoundError` with
    ``ARTIFACT_NOT_FOUND`` for a missing object, and
    :class:`~foundry_unify.core.exceptions.ExternalServiceError` with
    ``STORAGE_UNAVAILABLE`` or ``STORAGE_DENIED`` for backend failures.
    """

    def read(self, path: ArtifactPath, *, max_bytes: int) -> bytes:
        """Read a whole object.

        Args:
            path (ArtifactPath): Object to read.
            max_bytes (int): Refuse anything larger, with ``ARTIFACT_TOO_LARGE``.

        Returns:
            bytes: The content.
        """
        ...

    def list_names(self, directory: ArtifactPath) -> list[str]:
        """List the objects below a stage directory.

        Args:
            directory (ArtifactPath): Path with an empty name.

        Returns:
            list[str]: Names relative to the directory, sorted; empty if none.
        """
        ...

    def exists(self, path: ArtifactPath) -> bool:
        """Tell whether an object exists.

        Args:
            path (ArtifactPath): Object to look for.

        Returns:
            bool: True when it exists.
        """
        ...

    def write_json(self, path: ArtifactPath, content: bytes) -> str:
        """Write a JSON object, replacing any earlier version atomically.

        Args:
            path (ArtifactPath): Object to write.
            content (bytes): UTF-8 encoded JSON.

        Returns:
            str: URI of the written object.
        """
        ...

    def uri(self, path: ArtifactPath) -> str:
        """Build the URI other services use for an object.

        Args:
            path (ArtifactPath): Object or directory.

        Returns:
            str: For example ``gs://bucket/key``.
        """
        ...

    def check(self) -> None:
        """Raise if the backend cannot be reached with the configured credentials."""
        ...
