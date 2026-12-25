"""Builds table grids and renders them as Markdown.

Grid sizes and spans come from a remote service, so nothing here allocates memory for
a size that the cells do not back up.
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from foundry_unify.contracts.output import TableStructure

if TYPE_CHECKING:
    from collections.abc import Sequence

    from foundry_unify.contracts.output import TableCell

_SMALL_GRID = 10_000
_MAX_POSITIONS_PER_CELL = 100


def build_table(
    num_rows: int, num_cols: int, cells: Sequence[TableCell]
) -> TableStructure | None:
    """Combine cells into a grid that is consistent with them.

    The grid grows to hold every cell, and spans are cut at its edge, so a consumer can
    index it without checking.

    Args:
        num_rows (int): Number of rows the producer reported.
        num_cols (int): Number of columns the producer reported.
        cells (Sequence[TableCell]): The cells, each listed once.

    Returns:
        TableStructure | None: The grid, or None when there are no rows, columns or
            cells, or when the size is out of proportion to the cells.
    """
    if not cells or num_rows <= 0 or num_cols <= 0:
        return None
    rows = max(num_rows, *(cell.row + 1 for cell in cells))
    cols = max(num_cols, *(cell.col + 1 for cell in cells))
    # #CRITICAL: security: a few bytes of JSON can claim billions of grid positions.
    # #VERIFY: compare the area with the number of cells before building any row.
    if rows * cols > max(_SMALL_GRID, _MAX_POSITIONS_PER_CELL * len(cells)):
        return None
    return TableStructure(
        num_rows=rows,
        num_cols=cols,
        cells=[
            cell.model_copy(
                update={
                    "row_span": min(cell.row_span, rows - cell.row),
                    "col_span": min(cell.col_span, cols - cell.col),
                }
            )
            for cell in cells
        ],
    )


def render_table(table: TableStructure) -> str:
    """Render a grid as a GitHub Markdown table.

    The first row always becomes the Markdown header. docling often marks no header
    cells, even on a table that has them, and Markdown has no other place to put a
    first row. A cell that spans several positions appears once, at its top left.

    Args:
        table (TableStructure): A grid from :func:`build_table`.

    Returns:
        str: The Markdown, or an empty string when no cell has text.
    """
    texts: defaultdict[tuple[int, int], list[str]] = defaultdict(list)
    for cell in table.cells:
        words = cell.text.split()
        if words:
            escaped = " ".join(words).replace("|", "\\|")
            texts[cell.row, cell.col].append(escaped)
    if not texts:
        return ""
    lines = [
        _line([" ".join(texts.get((row, col), ())) for col in range(table.num_cols)])
        for row in range(table.num_rows)
    ]
    lines.insert(1, _line(["---"] * table.num_cols))
    return "\n".join(lines)


def _line(values: list[str]) -> str:
    return f"| {' | '.join(values)} |"
