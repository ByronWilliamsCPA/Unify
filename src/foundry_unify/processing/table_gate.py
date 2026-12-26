"""Spots tables that are probably text set in columns (known issue KI-002).

docling's table model sometimes reads a multi-column page as a table. The parser
already repairs the unmistakable shape, a grid that holds nothing but a reference to
text. A real grid is ambiguous: a wrong repair destroys a genuine table, so this module
only reports what it sees and leaves the table alone.

The weights and the threshold were set on hand-made examples, not on a labelled corpus.
"""

from __future__ import annotations

import re
from itertools import pairwise
from statistics import median
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from foundry_unify.contracts.output import TableStructure

SUSPECT_SCORE = 0.70

_MAX_COLUMNS = 4
_MIN_ROWS = 3
_NUMERIC_SHARE = 0.30
_PROSE_WORDS = 5
_WIDE_FRACTION = 0.6
_NUMBER = re.compile(r"[\s$\u20ac\u00a3(+-]*[\d.,]+\s*[%)]?")
_SENTENCE_ENDS = (".", "!", "?", ":", ";")


def suspect_score(table: TableStructure, *, width_fraction: float) -> float:
    """Estimate how much a table looks like running text in columns.

    Args:
        table (TableStructure): The grid docling recovered.
        width_fraction (float): Table width divided by page width.

    Returns:
        float: 0.0 for anything that has the marks of a real table, up to 1.0.
            Compare with :data:`SUSPECT_SCORE`.
    """
    filled = [cell for cell in table.cells if cell.text.strip()]
    if (
        not filled
        or not 1 < table.num_cols <= _MAX_COLUMNS
        or table.num_rows < _MIN_ROWS
        or any(cell.row_span > 1 or cell.col_span > 1 for cell in table.cells)
    ):
        return 0.0
    numeric = sum(bool(_NUMBER.fullmatch(c.text.strip())) for c in filled) / len(filled)
    if numeric >= _NUMERIC_SHARE:
        return 0.0

    words = median(len(cell.text.split()) for cell in filled)
    score = (
        0.40 * _prose_flow(table)
        + 0.30 * min(words / _PROSE_WORDS, 1.0)
        + 0.15 * min(width_fraction / _WIDE_FRACTION, 1.0)
        + 0.15 * (1 - numeric / _NUMERIC_SHARE)
    )
    return round(score, 4)


def _prose_flow(table: TableStructure) -> float:
    """Measure how often a sentence runs on from one row to the next.

    The minimum over the columns counts, because a genuine two-column table often has
    one column of long, flowing text beside a column of labels.

    Args:
        table (TableStructure): The grid.

    Returns:
        float: Share of vertically adjacent cells that read as one sentence.
    """
    shares: list[float] = []
    for column in range(table.num_cols):
        texts = [
            cell.text.strip()
            for cell in sorted(table.cells, key=lambda c: c.row)
            if cell.col == column
        ]
        pairs = [(a, b) for a, b in pairwise(texts) if a and b]
        running = sum(
            not a.endswith(_SENTENCE_ENDS) and (b[0].islower() or a.endswith("-"))
            for a, b in pairs
        )
        shares.append(running / len(pairs) if pairs else 0.0)
    return min(shares, default=0.0)
