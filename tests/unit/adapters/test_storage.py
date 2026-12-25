"""Artifact paths, and the choice of backend."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from google.auth.credentials import AnonymousCredentials

from foundry_unify.adapters.factory import open_store
from foundry_unify.adapters.gcs import GcsArtifactStore
from foundry_unify.adapters.local import LocalArtifactStore
from foundry_unify.adapters.storage import ArtifactPath, Stage
from foundry_unify.core.config import Settings
from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import ValidationError

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.unit


def test_stages_are_the_pipeline_directories() -> None:
    assert [stage.value for stage in Stage] == [
        "00-source",
        "01-preprocessed",
        "02-transcribed",
        "03-docling-dom",
    ]


def test_key_joins_trace_stage_and_name() -> None:
    path = ArtifactPath("dev", "t1", Stage.PREPROCESSED, "pages/page-001.png")

    assert path.key == "t1/01-preprocessed/pages/page-001.png"


def test_directory_key_ends_in_a_slash_and_has_children() -> None:
    directory = ArtifactPath("dev", "t1", Stage.SOURCE)

    assert directory.key == "t1/00-source/"
    assert directory.child("a.pdf") == ArtifactPath("dev", "t1", Stage.SOURCE, "a.pdf")


@pytest.mark.parametrize(
    "trace_id", ["a", "9f1c2a44-7b1e-4c3d-9a0f", "Run_1.2", "a" * 128]
)
def test_reasonable_trace_ids_are_accepted(trace_id: str) -> None:
    assert ArtifactPath("dev", trace_id, Stage.SOURCE).trace_id == trace_id


@pytest.mark.security
@pytest.mark.parametrize(
    "trace_id",
    ["", ".", "..", ".hidden", "-x", "a/b", "../x", "a\\b", "a b", "a\n", "a" * 129],
)
def test_trace_ids_that_could_change_the_location_are_rejected(trace_id: str) -> None:
    with pytest.raises(ValidationError) as caught:
        ArtifactPath("dev", trace_id, Stage.SOURCE)

    assert caught.value.error_code == ErrorCode.INVALID_REQUEST


@pytest.mark.parametrize("name", ["a.json", "pages/p 1.png", "..hidden", "x" * 512])
def test_reasonable_names_are_accepted(name: str) -> None:
    assert ArtifactPath("dev", "t1", Stage.SOURCE, name).name == name


@pytest.mark.security
@pytest.mark.parametrize(
    "name",
    [
        "/etc/passwd",
        "..",
        "../x",
        "a/../b",
        "a/./b",
        "a//b",
        "a/",
        "a\\b",
        "a\x00b",
        "a\nb",
        "a\x7f",
        "x" * 513,
    ],
)
def test_unsafe_names_are_rejected(name: str) -> None:
    directory = ArtifactPath("dev", "t1", Stage.SOURCE)

    with pytest.raises(ValidationError) as caught:
        directory.child(name)

    assert caught.value.error_code == ErrorCode.INVALID_METADATA


def test_open_store_uses_the_local_directory(tmp_path: Path) -> None:
    store = open_store(
        Settings(storage_backend="local", local_storage_root=tmp_path),
    )

    assert isinstance(store, LocalArtifactStore)
    assert store.uri(ArtifactPath("dev", "t", Stage.SOURCE)).startswith(
        f"{tmp_path.as_uri()}/rag-pipeline-dev/"
    )


def test_open_store_uses_cloud_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "google.auth.default", lambda **_: (AnonymousCredentials(), None)
    )

    store = open_store(Settings(storage_backend="gcs"))

    assert isinstance(store, GcsArtifactStore)
