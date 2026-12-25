"""The places that state the version agree."""

from __future__ import annotations

import tomllib
from pathlib import Path

import foundry_unify

ROOT = Path(__file__).parents[2]


def _declared() -> str:
    with (ROOT / "pyproject.toml").open("rb") as handle:
        return str(tomllib.load(handle)["project"]["version"])


def test_package_version_is_the_declared_one() -> None:
    assert foundry_unify.__version__ == _declared()


def test_image_label_is_the_declared_version() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert f'org.opencontainers.image.version="{_declared()}"' in dockerfile
