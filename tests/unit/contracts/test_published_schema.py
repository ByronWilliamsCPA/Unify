"""The files Chunk builds against say what the code does."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from foundry_unify.contracts.output import SCHEMA_VERSION, DoclingDOM
from tests.support.fixtures import FIXTURES
from tools.export_schema import TARGET, render

EXAMPLES = Path(__file__).parents[3] / "docs" / "schemas" / "examples"


def test_the_published_schema_matches_the_models():
    published = TARGET.read_text(encoding="utf-8")

    assert published == render(), "run: uv run python tools/export_schema.py"


@pytest.mark.parametrize("name", ["document.json", "audio.json"])
def test_each_example_is_a_current_dom(name: str):
    dom = DoclingDOM.model_validate_json((EXAMPLES / name).read_text(encoding="utf-8"))

    assert dom.schema_version == SCHEMA_VERSION
    assert dom.pages


def test_the_published_schema_takes_what_a_later_minor_version_adds():
    schema = json.loads(TARGET.read_text(encoding="utf-8"))

    assert '"additionalProperties": false' not in TARGET.read_text(encoding="utf-8")
    for name in ("ParasiticType", "WarningCode"):
        assert "enum" not in schema["$defs"][name]
        assert "Known values: " in schema["$defs"][name]["description"]


def test_a_dom_written_by_schema_1_0_0_is_still_read():
    path = FIXTURES / "doclingdom" / "doclingdom-1.0.0.json"

    dom = DoclingDOM.model_validate_json(path.read_text(encoding="utf-8"))

    assert dom.schema_version == "1.0.0"
    assert dom.pages[0].elements[0].heading_path == []
