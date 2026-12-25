"""LocalArtifactStore against a temporary directory."""

from __future__ import annotations

import errno
import os
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import pytest

from foundry_unify.adapters.local import LocalArtifactStore
from foundry_unify.adapters.storage import ArtifactPath, Stage
from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import (
    ExternalServiceError,
    ResourceNotFoundError,
    ValidationError,
)

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = pytest.mark.unit

DOM = ArtifactPath("dev", "t1", Stage.DOCLING_DOM, "DoclingDOM.json")
DIRECTORY = ArtifactPath("dev", "t1", Stage.PREPROCESSED)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / "root"
    path.mkdir()
    return path


@pytest.fixture
def store(root: Path) -> LocalArtifactStore:
    return LocalArtifactStore(root, "rag-pipeline-{env}")


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    """A directory beside the root, holding a file nobody should reach."""
    path = tmp_path / "outside"
    path.mkdir()
    (path / "secret").write_bytes(b"secret")
    return path


def _put(root: Path, path: ArtifactPath, content: bytes = b"{}") -> Path:
    target = root / f"rag-pipeline-{path.env}" / path.key
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    return target


def _refuse(error: OSError) -> Callable[..., NoReturn]:
    def raiser(*_args: object, **_kwargs: object) -> NoReturn:
        raise error

    return raiser


def _code(call: Callable[[], object]) -> str | None:
    with pytest.raises(ExternalServiceError) as caught:
        call()
    assert caught.value.details["service_name"] == "local"
    return caught.value.error_code


# Reading


def test_read_returns_what_a_producer_wrote(
    root: Path, store: LocalArtifactStore
) -> None:
    _put(root, DOM, b"12345")

    assert store.read(DOM, max_bytes=5) == b"12345"


def test_read_refuses_a_file_over_the_limit(
    root: Path, store: LocalArtifactStore
) -> None:
    _put(root, DOM, b"123456")

    with pytest.raises(ValidationError) as caught:
        store.read(DOM, max_bytes=5)

    assert caught.value.error_code == ErrorCode.ARTIFACT_TOO_LARGE


@pytest.mark.parametrize("layout", ["nothing", "parent-is-a-file", "is-a-directory"])
def test_read_of_no_such_object_is_not_found(
    root: Path, store: LocalArtifactStore, layout: str
) -> None:
    target = root / "rag-pipeline-dev" / DOM.key
    if layout == "parent-is-a-file":
        target.parent.parent.mkdir(parents=True)
        target.parent.write_bytes(b"x")
    elif layout == "is-a-directory":
        target.mkdir(parents=True)

    with pytest.raises(ResourceNotFoundError) as caught:
        store.read(DOM, max_bytes=5)

    assert caught.value.error_code == ErrorCode.ARTIFACT_NOT_FOUND
    assert str(root) not in caught.value.message


def test_read_of_a_directory_is_not_found_where_opening_it_is_refused(
    root: Path, store: LocalArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # What Windows does.
    (root / "rag-pipeline-dev" / DOM.key).mkdir(parents=True)

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise PermissionError(errno.EACCES, "denied")

    monkeypatch.setattr(Path, "open", refuse)

    with pytest.raises(ResourceNotFoundError):
        store.read(DOM, max_bytes=5)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (PermissionError(errno.EACCES, "denied"), ErrorCode.STORAGE_DENIED),
        (OSError(errno.EIO, "io"), ErrorCode.STORAGE_UNAVAILABLE),
    ],
)
def test_read_failure_is_classified(
    store: LocalArtifactStore,
    monkeypatch: pytest.MonkeyPatch,
    error: OSError,
    expected: ErrorCode,
) -> None:
    monkeypatch.setattr(Path, "open", _refuse(error))

    assert _code(lambda: store.read(DOM, max_bytes=5)) == expected


# Listing and existence


def test_list_names_are_recursive_relative_and_sorted(
    root: Path, store: LocalArtifactStore
) -> None:
    for name in ["pages/p2.png", "DocumentMetadata.json", "pages/p1.png"]:
        _put(root, DIRECTORY.child(name))
    _put(root, DIRECTORY.child(".unify-tmp-abandoned"))
    _put(root, ArtifactPath("dev", "t1", Stage.TRANSCRIBED, "other.json"))

    names = store.list_names(DIRECTORY)

    assert names == ["DocumentMetadata.json", "pages/p1.png", "pages/p2.png"]


@pytest.mark.parametrize("stage_is_a_file", [True, False])
def test_list_names_without_a_directory_is_empty(
    root: Path, store: LocalArtifactStore, stage_is_a_file: bool
) -> None:
    if stage_is_a_file:
        trace = root / "rag-pipeline-dev" / "t1"
        trace.mkdir(parents=True)
        (trace / Stage.PREPROCESSED.value).write_bytes(b"x")

    assert store.list_names(DIRECTORY) == []


def test_list_names_reports_an_unreadable_directory_instead_of_omitting_it(
    root: Path, store: LocalArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _put(root, DIRECTORY.child("a"))
    monkeypatch.setattr(os, "scandir", _refuse(PermissionError(errno.EACCES, "no")))

    assert _code(lambda: store.list_names(DIRECTORY)) == ErrorCode.STORAGE_DENIED


def test_exists_is_true_only_for_a_file(root: Path, store: LocalArtifactStore) -> None:
    assert store.exists(DOM) is False
    target = _put(root, DOM)
    assert store.exists(DOM) is True
    assert store.exists(ArtifactPath("dev", "t1", Stage.DOCLING_DOM)) is False
    assert target.is_file()


# Writing


def test_write_json_creates_directories_and_replaces_without_leftovers(
    root: Path, store: LocalArtifactStore
) -> None:
    store.write_json(DOM, b"1")
    uri = store.write_json(DOM, b"2")

    target = root / "rag-pipeline-dev" / DOM.key
    assert target.read_bytes() == b"2"
    assert list(target.parent.iterdir()) == [target]
    assert uri == target.as_uri()


@pytest.mark.parametrize(
    ("method", "error", "expected"),
    [
        (
            "write_bytes",
            PermissionError(errno.EACCES, "denied"),
            ErrorCode.STORAGE_DENIED,
        ),
        ("replace", OSError(errno.ENOSPC, "full"), ErrorCode.STORAGE_UNAVAILABLE),
    ],
)
def test_failed_write_keeps_the_old_content_and_cleans_up(
    root: Path,
    store: LocalArtifactStore,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    error: OSError,
    expected: ErrorCode,
) -> None:
    target = _put(root, DOM, b"old")
    monkeypatch.setattr(Path, method, _refuse(error))

    code = _code(lambda: store.write_json(DOM, b"new"))

    assert code == expected
    assert target.read_bytes() == b"old"
    assert list(target.parent.iterdir()) == [target]


def test_write_json_does_not_create_a_missing_root(tmp_path: Path) -> None:
    root = tmp_path / "typo"
    store = LocalArtifactStore(root, "rag-pipeline-{env}")

    assert _code(lambda: store.write_json(DOM, b"{}")) == ErrorCode.STORAGE_DENIED
    assert not root.exists()


# Containment


OPERATIONS: dict[str, Callable[[LocalArtifactStore, ArtifactPath], object]] = {
    "read": lambda store, path: store.read(path, max_bytes=100),
    "exists": lambda store, path: store.exists(path),
    "write": lambda store, path: store.write_json(path, b"changed"),
}


@pytest.mark.security
@pytest.mark.parametrize("operation", OPERATIONS)
def test_link_to_a_file_outside_the_root_is_not_followed(
    root: Path, store: LocalArtifactStore, outside: Path, operation: str
) -> None:
    link = _put(root, DOM)
    link.unlink()
    link.symlink_to(outside / "secret")

    code = _code(lambda: OPERATIONS[operation](store, DOM))

    assert code == ErrorCode.STORAGE_DENIED
    assert (outside / "secret").read_bytes() == b"secret"


@pytest.mark.security
@pytest.mark.parametrize("linked", ["rag-pipeline-dev", "rag-pipeline-dev/t1"])
def test_linked_directory_outside_the_root_is_not_listed_or_written(
    root: Path, store: LocalArtifactStore, outside: Path, linked: str
) -> None:
    link = root / linked
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside)

    assert _code(lambda: store.list_names(DIRECTORY)) == ErrorCode.STORAGE_DENIED
    assert _code(lambda: store.write_json(DOM, b"{}")) == ErrorCode.STORAGE_DENIED
    assert [entry.name for entry in outside.iterdir()] == ["secret"]


def test_link_that_stays_below_the_root_is_followed(
    root: Path, store: LocalArtifactStore
) -> None:
    real = _put(root, DIRECTORY.child("real"), b"linked")
    (real.parent / "alias").symlink_to(real)

    assert store.read(DIRECTORY.child("alias"), max_bytes=10) == b"linked"


def test_link_loop_is_reported_as_unavailable(
    root: Path, store: LocalArtifactStore
) -> None:
    link = _put(root, DOM)
    link.unlink()
    link.symlink_to(link)

    assert _code(lambda: store.read(DOM, max_bytes=5)) == ErrorCode.STORAGE_UNAVAILABLE


# Addresses and health


def test_uri_of_a_directory_ends_in_a_slash(tmp_path: Path) -> None:
    store = LocalArtifactStore(tmp_path, "rag-pipeline-{env}")

    uri = store.uri(ArtifactPath("prod", "t1", Stage.DOCLING_DOM))

    assert uri == f"{tmp_path.as_uri()}/rag-pipeline-prod/t1/03-docling-dom/"


def test_relative_root_gives_absolute_uris(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    store = LocalArtifactStore(Path("storage"), "rag-pipeline-{env}")

    assert store.uri(DOM) == f"{tmp_path.as_uri()}/storage/rag-pipeline-dev/{DOM.key}"


def test_check_accepts_a_readable_root_and_creates_nothing(
    root: Path, store: LocalArtifactStore
) -> None:
    store.check()

    assert list(root.iterdir()) == []


@pytest.mark.parametrize("state", ["missing", "file", "unreadable"])
def test_check_rejects_an_unusable_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    root = tmp_path / "root"
    if state == "file":
        root.write_bytes(b"x")
    elif state == "unreadable":
        root.mkdir()
        monkeypatch.setattr(os, "access", lambda *_: False)
    store = LocalArtifactStore(root, "rag-pipeline-{env}")

    assert _code(store.check) == ErrorCode.STORAGE_DENIED
