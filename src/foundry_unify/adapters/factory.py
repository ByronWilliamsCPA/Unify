"""Chooses the artifact storage backend from the settings."""

from __future__ import annotations

from typing import TYPE_CHECKING

from foundry_unify.adapters.gcs import GcsArtifactStore
from foundry_unify.adapters.local import LocalArtifactStore

if TYPE_CHECKING:
    from foundry_unify.adapters.storage import ArtifactStore
    from foundry_unify.core.config import Settings


def open_store(settings: Settings) -> ArtifactStore:
    """Open the configured artifact store.

    The ``gcs`` backend looks up credentials here and fails if there are none, so call
    this when the service starts, not when a module is imported.

    Args:
        settings (Settings): Service settings.

    Returns:
        ArtifactStore: The store.
    """
    if settings.storage_backend == "local":
        return LocalArtifactStore(
            settings.local_storage_root, settings.gcs_bucket_template
        )
    return GcsArtifactStore.from_settings(settings)
