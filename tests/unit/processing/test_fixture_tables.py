"""The genuine tables of the docling fixtures stay tables, all the way to the DOM.

Every table of every fixture is listed here, as a genuine one or as an intended fake,
so a new fixture with a table fails until someone has said which it is.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from foundry_unify.contracts.docling import ConvertResponse
from foundry_unify.contracts.output import ElementType, LayoutElement
from foundry_unify.processing.docling_parser import parse_conversion
from foundry_unify.processing.dom_assembler import DocumentContext, assemble_document
from foundry_unify.processing.layout import analyse_layout
from tests.support.fixtures import FIXTURES, load_json

# Rows and columns of each genuine table, or None where docling found no grid.
GENUINE: dict[str, dict[str, tuple[int, int] | None]] = {
    "real_async_result": {"#/tables/0": (4, 4)},
    "real_boundaries_pages_5_6": {"#/tables/0": (2, 3)},
    "real_boundaries_whole": {"#/tables/0": (2, 3)},
    "real_docx_formatted": {"#/tables/0": (2, 2)},
    "real_pdf_two_pages": {"#/tables/0": (4, 4)},
    # A page image with a genuine table, converted with OCR off (ADR-009).
    "real_png_page2": {"#/tables/0": None},
    "real_pptx_deck": {"#/tables/0": (2, 2)},
    "real_range_pages_1_2": {"#/tables/0": (4, 3)},
    "real_range_pages_3_on": {"#/tables/0": (4, 3)},
    "real_range_whole": {"#/tables/0": (4, 3), "#/tables/1": (4, 3)},
    # The second one is on a hidden sheet.
    "real_xlsx_workbook": {"#/tables/0": (3, 3), "#/tables/1": (1, 1)},
    "synthetic_full_born_digital": {"#/tables/0": (4, 3)},
    "synthetic_full_two_column": {"#/tables/3": (4, 3)},
    "synthetic_tables_real_and_fake": {"#/tables/1": (3, 3)},
}

# One empty cell that points at text docling swallowed (KI-002). The structure gate
# puts the text back and drops the table.
DEMOTED_FAKES = {
    "synthetic_full_two_column": {"#/tables/0"},
    "synthetic_ki002_table_no_structure": {"#/tables/0"},
}
# Intended fakes that stay table elements: one column of prose and a region without
# cells, which no rule acts on, and prose in two columns, which the geometry gate
# only reports.
KEPT_FAKES = {
    "synthetic_full_two_column": {"#/tables/1", "#/tables/2"},
    "synthetic_tables_real_and_fake": {"#/tables/0"},
}


def raw_tables(name: str) -> dict[str, dict[str, Any]]:
    """The tables docling-serve sent in one fixture, by reference."""
    document: dict[str, Any] = load_json(f"docling/{name}.json").get("document") or {}
    content: dict[str, Any] = document.get("json_content") or {}
    tables: list[dict[str, Any]] = content.get("tables") or []
    return {table["self_ref"]: table for table in tables}


WITH_TABLES = sorted(
    path.stem for path in (FIXTURES / "docling").glob("*.json") if raw_tables(path.stem)
)


def swallowed_texts(name: str, ref: str) -> set[str]:
    """The texts that the cells of a table shell point at, directly or in groups."""
    document: dict[str, Any] = load_json(f"docling/{name}.json")["document"]
    content: dict[str, Any] = document["json_content"]
    cells = raw_tables(name)[ref]["data"]["table_cells"]
    pending: list[str] = [cell["ref"]["$ref"] for cell in cells if cell.get("ref")]
    texts: set[str] = set()
    while pending:
        _, kind, index = pending.pop().split("/")
        item: dict[str, Any] = content[kind][int(index)]
        pending.extend(child["$ref"] for child in item.get("children", []))
        if item.get("text"):
            texts.add(item["text"])
    return texts


def dom_elements(name: str) -> dict[str | None, LayoutElement]:
    """Run one fixture through parsing, layout analysis and assembly."""
    response = ConvertResponse.model_validate(load_json(f"docling/{name}.json"))
    parsed = parse_conversion(response)
    analyse_layout(parsed.pages)
    context = DocumentContext(
        document_id="doc", trace_id="trace", created_at=datetime(2026, 1, 2, tzinfo=UTC)
    )
    dom = assemble_document(parsed, context)
    return {e.docling_ref: e for page in dom.pages for e in page.elements}


def test_every_fixture_table_is_classified() -> None:
    listed = {
        name: set(GENUINE.get(name, ()))
        | DEMOTED_FAKES.get(name, set())
        | KEPT_FAKES.get(name, set())
        for name in {*GENUINE, *DEMOTED_FAKES, *KEPT_FAKES}
    }

    assert listed == {name: set(raw_tables(name)) for name in WITH_TABLES}


@pytest.mark.parametrize("name", GENUINE)
def test_genuine_tables_are_never_demoted(name: str) -> None:
    elements = dom_elements(name)

    for ref, shape in GENUINE[name].items():
        element = elements[ref]
        assert element.element_type is ElementType.TABLE, ref
        grid = element.table
        assert (None if grid is None else (grid.num_rows, grid.num_cols)) == shape, ref
        sent = {cell["text"] for cell in raw_tables(name)[ref]["data"]["table_cells"]}
        assert sent == ({cell.text for cell in grid.cells} if grid else set()), ref


@pytest.mark.parametrize("name", DEMOTED_FAKES)
def test_empty_table_shells_give_way_to_their_text(name: str) -> None:
    elements = dom_elements(name)

    written = " ".join(element.text or "" for element in elements.values())
    for ref in DEMOTED_FAKES[name]:
        assert ref not in elements
        swallowed = swallowed_texts(name, ref)
        assert swallowed, ref
        assert [text for text in swallowed if text not in written] == [], ref


@pytest.mark.parametrize("name", KEPT_FAKES)
def test_other_fakes_stay_table_elements(name: str) -> None:
    elements = dom_elements(name)

    for ref in KEPT_FAKES[name]:
        assert elements[ref].element_type is ElementType.TABLE, ref
