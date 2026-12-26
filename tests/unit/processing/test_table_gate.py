"""Telling text set in columns apart from genuine tables."""

import pytest

from foundry_unify.contracts.output import TableCell, TableStructure
from foundry_unify.processing.table_gate import SUSPECT_SCORE, suspect_score


def grid(*rows, spans=1):
    return TableStructure(
        num_rows=len(rows),
        num_cols=len(rows[0]) if rows else 0,
        cells=[
            TableCell(row=r, col=c, col_span=spans, text=text)
            for r, row in enumerate(rows)
            for c, text in enumerate(row)
        ],
    )


FALSE_TABLE = grid(
    ["The committee met in March to", "Members who attended the first"],
    ["review the draft policy and the", "session agreed that the plan was"],
    ["comments received from staff in", "sound but asked for more detail"],
    ["the weeks before the meeting.", "on how the costs would be met."],
)
GENUINE = {
    "financial": grid(
        ["Item", "2023", "2024"],
        ["Revenue", "1,200", "1,350"],
        ["Costs", "900", "980"],
    ),
    "directory": grid(
        ["Name", "Role", "City"],
        ["Ana Ruiz", "Engineer", "Lima"],
        ["Bo Chen", "Analyst", "Oslo"],
    ),
    "glossary": grid(
        ["Term", "Meaning"],
        ["Lease", "A contract for the use of property."],
        ["Lien", "A right to keep property until a debt is paid."],
    ),
    "requirements": grid(
        ["Access control", "the system shall record every sign in attempt and"],
        ["Retention", "keep the record for seven years in a store that"],
        ["Review", "cannot be changed by the administrator of the system"],
    ),
}


def test_text_set_in_two_columns_is_suspect():
    assert suspect_score(FALSE_TABLE, width_fraction=0.8) >= SUSPECT_SCORE


@pytest.mark.parametrize("name", GENUINE)
def test_genuine_table_is_not_suspect(name):
    assert suspect_score(GENUINE[name], width_fraction=0.8) < SUSPECT_SCORE


@pytest.mark.parametrize(
    "table",
    [
        grid(),
        grid(["", ""], ["", ""], ["", ""]),
        grid(["only one column"], ["of text"], ["in this grid"]),
        grid(["a", "b", "c", "d", "e"], ["f", "g", "h", "i", "j"], ["k"] * 5),
        grid(["two rows", "only"], ["in this", "one"]),
        grid(["merged", "cells"], ["are a", "real"], ["table", "mark"], spans=2),
    ],
    ids=["no_cells", "blank", "one_column", "five_columns", "two_rows", "merged"],
)
def test_shape_that_text_columns_do_not_take_scores_zero(table):
    assert suspect_score(table, width_fraction=1.0) == 0.0
