"""Table grids and their Markdown rendering."""

from __future__ import annotations

import pytest

from foundry_unify.contracts.output import TableCell, TableStructure
from foundry_unify.processing.tables import build_table, render_table


def cell(row: int, col: int, text: str = "x", **spans: int) -> TableCell:
    return TableCell(row=row, col=col, text=text, **spans)


@pytest.mark.parametrize(
    ("num_rows", "num_cols", "cells"),
    [
        (2, 2, []),
        (0, 2, [cell(0, 0)]),
        (2, 0, [cell(0, 0)]),
    ],
    ids=["no cells", "no rows", "no columns"],
)
def test_no_grid_without_rows_columns_and_cells(
    num_rows: int, num_cols: int, cells: list[TableCell]
) -> None:
    assert build_table(num_rows, num_cols, cells) is None


def test_grid_grows_to_hold_every_cell() -> None:
    table = build_table(1, 1, [cell(2, 3)])

    assert table is not None
    assert (table.num_rows, table.num_cols) == (3, 4)


def test_spans_are_cut_at_the_edge_of_the_grid() -> None:
    table = build_table(2, 2, [cell(1, 0, row_span=9, col_span=9)])

    assert table is not None
    assert (table.cells[0].row_span, table.cells[0].col_span) == (1, 2)


@pytest.mark.parametrize(
    ("num_rows", "num_cols"),
    [(10**9, 10**9), (1_000_000, 1)],
    ids=["both sides huge", "one side huge"],
)
def test_size_out_of_proportion_to_the_cells_is_refused(
    num_rows: int, num_cols: int
) -> None:
    assert build_table(num_rows, num_cols, [cell(0, 0)]) is None


def test_cell_position_out_of_proportion_is_refused() -> None:
    assert build_table(2, 2, [cell(10**12, 0)]) is None


def test_small_sparse_grid_is_accepted() -> None:
    assert build_table(100, 100, [cell(0, 0)]) is not None


def test_large_grid_is_accepted_when_the_cells_back_it_up() -> None:
    cells = [cell(row, col) for row in range(200) for col in range(60)]

    assert build_table(200, 60, cells) is not None


def test_first_row_is_the_markdown_header() -> None:
    table = build_table(2, 2, [cell(0, 0, "a"), cell(0, 1, "b"), cell(1, 0, "c")])

    assert table is not None
    assert render_table(table) == "| a | b |\n| --- | --- |\n| c |  |"


def test_pipes_and_line_breaks_cannot_break_the_table() -> None:
    table = build_table(1, 1, [cell(0, 0, "a|b\nc\r\n  d")])

    assert table is not None
    assert render_table(table).splitlines()[0] == "| a\\|b c d |"


def test_spanning_cell_appears_once() -> None:
    cells = [cell(0, 0, "wide", col_span=2), cell(1, 0, "a"), cell(1, 1, "b")]
    table = build_table(2, 2, cells)

    assert table is not None
    assert render_table(table).splitlines()[0] == "| wide |  |"


def test_cells_at_the_same_position_keep_both_texts() -> None:
    table = build_table(1, 1, [cell(0, 0, "one"), cell(0, 0, "two")])

    assert table is not None
    assert render_table(table).splitlines()[0] == "| one two |"


def test_grid_without_text_renders_as_nothing() -> None:
    empty = TableStructure(num_rows=1, num_cols=1, cells=[cell(0, 0, "  ")])

    assert render_table(empty) == ""
