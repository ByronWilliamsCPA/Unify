"""Runs the passes that need whole pages, after conversion and before assembly.

The order matters. Furniture is found first, because headings and continuations skip
it. Each page is then ordered, captions are put beside their tables and pictures, and
only then are the relations that follow the reading order worked out.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from foundry_unify.contracts.output import ProcessingWarning, WarningCode
from foundry_unify.processing.parasitic import mark_furniture
from foundry_unify.processing.reading_order import order_page
from foundry_unify.processing.structure import assign_heading_paths, link_continuations
from foundry_unify.processing.table_gate import SUSPECT_SCORE, suspect_score
from foundry_unify.processing.upstream_marks import apply_marks

if TYPE_CHECKING:
    from collections.abc import Sequence

    from foundry_unify.processing.parsed import ParsedElement, ParsedPage
    from foundry_unify.processing.upstream_marks import Mark


def analyse_layout(
    pages: Sequence[ParsedPage],
    *,
    right_to_left: bool = False,
    marks: dict[int, list[Mark]] | None = None,
) -> list[ProcessingWarning]:
    """Order the elements of every page and record how they relate, in place.

    Args:
        pages (Sequence[ParsedPage]): All pages of a document, in order.
        right_to_left (bool): The document is in a right-to-left script.
        marks (dict[int, list[Mark]] | None): Furniture that Prepare-Doc detected.

    Returns:
        list[ProcessingWarning]: Tables that may be columns of text. They are reported
            only; the output keeps them.
    """
    mark_furniture(pages)
    apply_marks(pages, marks or {})
    for page in pages:
        order = order_page(
            page.elements,
            misread=page.misread_refs,
            right_to_left=right_to_left,
            page_size=(page.width, page.height),
        )
        page.elements = [page.elements[i] for i in order.indexes]
        page.reading_order_confidence = order.confidence
        page.elements = _beside_targets(page.elements)
    assign_heading_paths(pages)
    link_continuations(pages)
    return [warning for page in pages for warning in _suspect_tables(page)]


def _beside_targets(elements: list[ParsedElement]) -> list[ParsedElement]:
    """Put each caption and footnote of a table or picture next to it.

    A caption that sits above its target comes before it, anything else after it. Where
    the boxes do not tell, as without positions or with one box for both, a caption
    stays on the side it was on.

    Args:
        elements (list[ParsedElement]): Elements of one page in reading order.

    Returns:
        list[ParsedElement]: The same elements, linked ones moved.
    """
    by_ref = {e.ref: e for e in elements if e.linked_ref is None}
    place = {id(e): number for number, e in enumerate(elements)}
    before: dict[int, list[ParsedElement]] = {}
    after: dict[int, list[ParsedElement]] = {}
    for element in elements:
        target = by_ref.get(element.linked_ref or "")
        if target is None:
            continue
        element.linked_to = target
        if element.label != "caption":
            above = False
        elif element.box and target.box and element.box != target.box:
            above = element.box.top < target.box.top
        else:
            above = place[id(element)] < place[id(target)]
        (before if above else after).setdefault(id(target), []).append(element)
    if not before and not after:
        return elements
    ordered: list[ParsedElement] = []
    for element in elements:
        if element.linked_to is not None:
            continue
        ordered.extend(before.get(id(element), ()))
        ordered.append(element)
        ordered.extend(after.get(id(element), ()))
    return ordered


def _suspect_tables(page: ParsedPage) -> list[ProcessingWarning]:
    """Warn about the tables of a page that look like columns of text."""
    if not page.width:
        return []
    return [
        ProcessingWarning(
            code=WarningCode.TABLE_MAY_BE_TEXT_COLUMNS,
            message=f"The table at {element.ref} may be text set in columns",
            page_number=page.page_number,
        )
        for element in page.elements
        if element.table is not None
        and element.box is not None
        and suspect_score(
            element.table,
            width_fraction=(element.box.right - element.box.left) / page.width,
        )
        >= SUSPECT_SCORE
    ]
