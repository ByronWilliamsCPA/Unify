"""Checks docling's reading order and repairs it where it cannot be trusted.

The order is recomputed from the boxes alone, as a precedence graph built with the two
rules of Breuel (2003): text comes before what is below it in the same column, and
before what is right of it unless something spanning both columns separates them.
Titles, mid-page figures and changes in column count need no column detection.

docling keeps the last word on pages it understood. The comparison with the graph gives
a confidence, which Chunk uses to choose its fallback strategy.

Known limitation: rows of labels and values on a right-to-left page, as in a form, are
read column by column, because docling's order is not used there and the rules above do
not know rows. Such a page only gets a lower confidence.
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

from foundry_unify.processing.parsed import Box

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from foundry_unify.processing.parsed import ParsedElement

_SAME_COLUMN_OVERLAP = 0.10
_VERTICAL_SLACK = 0.25
_CONFLICT_OVERLAP = 0.50
_INSIDE_PICTURE = 0.80
_PAGE_SIZED = 0.80  # a picture over more of the page is a background or a frame
_LINE_HEIGHT = 0.03  # of the page height; a taller box holds more than one line
_SAME_LINE = 0.50

PICTURE_LABELS = frozenset({"picture", "chart"})

_AGREEMENT_WEIGHT = 0.5
_DETERMINACY_WEIGHT = 0.3
_GEOMETRY_WEIGHT = 0.2
_SINGLE_SOURCE_CAP = 0.9

MAX_GRAPH_ELEMENTS = 400
"""Building the graph is quadratic, so a page with more elements is not measured."""


@dataclass(frozen=True, slots=True)
class PageOrder:
    """Reading order of one page.

    Attributes:
        indexes (tuple[int, ...]): Positions in the input, in reading order.
        confidence (float | None): 0 to 1, or None when it could not be measured. It is
            a heuristic for ranking pages, not a calibrated probability.
    """

    indexes: tuple[int, ...]
    confidence: float | None


@dataclass(frozen=True, slots=True)
class _Graph:
    """The order found in the precedence graph, with its quality measures."""

    order: list[int]
    determinacy: float
    acyclic: float


def order_page(
    elements: Sequence[ParsedElement],
    *,
    misread: Collection[str] = (),
    right_to_left: bool = False,
    page_size: tuple[float | None, float | None] = (None, None),
) -> PageOrder:
    """Order the elements of one page.

    Headers come first, then body text, footnotes and footers. docling places a
    footnote at the end of its column, which would split a sentence that continues in
    the next column.

    Args:
        elements (Sequence[ParsedElement]): Elements in docling's order.
        misread (Collection[str]): Refs of elements that docling misread, as when text
            columns came back as a table. Their order among themselves comes from the
            geometry; docling's order is kept for everything else.
        right_to_left (bool): The page is in a right-to-left script. docling always
            reads columns left to right, so its order is then not used either.
        page_size (tuple[float | None, float | None]): Width and height of the page.
            Without them no picture counts as a background and no box as one line.

    Returns:
        PageOrder: A permutation of the input and how far it can be trusted.
    """
    groups: dict[str, list[int]] = {}
    for index, element in enumerate(elements):
        group = element.label if element.label in _FIXED_GROUPS else "body"
        groups.setdefault(group, []).append(index)
    body = groups.get("body", [])

    inside = inside_pictures(elements, page_size)
    boxes = _placed_boxes(
        elements,
        [i for i in body if i not in inside],
        right_to_left=right_to_left,
        page_size=page_size,
    )
    trusted = not right_to_left
    if len(boxes) > MAX_GRAPH_ELEMENTS:
        ordered, confidence = body, None
    else:
        graph = _build_graph(boxes)
        if trusted:
            chosen = {i for i in body if elements[i].ref in misread}
            ordered = _sorted_within(body, graph.order, chosen)
        else:
            ordered = _with_unplaced(graph.order, body)
        confidence = _confidence(
            graph,
            boxes,
            coverage=_coverage(elements, body),
            engine_order=[i for i in ordered if i in boxes] if trusted else None,
        )
        # Weighed by characters: a chart's tick labels are many but say little.
        boxed = [i for i in body if elements[i].box is not None]
        compared = sum(len(elements[i].text) for i in boxed if i not in inside)
        pictured = sum(len(elements[i].text) for i in boxed if i in inside)
        if pictured > compared:
            confidence = None  # most of the text was never compared
        # #EDGE: data-integrity: label and value rows of a right-to-left page were
        # read column by column.
        # #VERIFY: single lines that stand side by side lower the confidence.
        if confidence is not None and right_to_left and page_size[1]:
            confidence = round(confidence * (1 - _in_rows(boxes, page_size[1])), 4)
    indexes = (
        *groups.get("page_header", ()),
        *ordered,
        *groups.get("footnote", ()),
        *groups.get("page_footer", ()),
    )
    return PageOrder(indexes, confidence)


_FIXED_GROUPS = frozenset({"page_header", "page_footer", "footnote"})


def inside_pictures(
    elements: Sequence[ParsedElement], page_size: tuple[float | None, float | None]
) -> set[int]:
    """Find the elements that lie mostly inside a picture or chart.

    A picture that is itself furniture or hidden holds nothing, so that the text it
    covers is read as usual.

    Args:
        elements (Sequence[ParsedElement]): The elements of one page.
        page_size (tuple[float | None, float | None]): Width and height of the page. A
            picture over most of it is a background or a frame and holds nothing.

    Returns:
        set[int]: Positions of the contained elements in the input.
    """
    boxes = {i: e.box for i, e in enumerate(elements) if e.box is not None}
    pictures = [
        i
        for i, box in boxes.items()
        if elements[i].label in PICTURE_LABELS
        and not elements[i].is_parasitic
        and not _is_backdrop(box, page_size)
    ]
    return {
        i
        for i, box in boxes.items()
        for p in pictures
        if i != p and _shared_area(box, boxes[p]) > _INSIDE_PICTURE * _area(box)
    }


def _is_backdrop(box: Box, page_size: tuple[float | None, float | None]) -> bool:
    """Whether a box covers most of the page."""
    width, height = page_size
    if not width or not height:
        return False
    return _area(box) > _PAGE_SIZED * width * height


def _placed_boxes(
    elements: Sequence[ParsedElement],
    outside: list[int],
    *,
    right_to_left: bool,
    page_size: tuple[float | None, float | None],
) -> dict[int, Box]:
    """Collect the boxes that take part in ordering.

    Text inside a picture follows the picture, so it would only add conflicts. A
    picture that covers the page, is furniture or is hidden is left out itself, so that
    the text under it is ordered without conflicts.

    Args:
        elements (Sequence[ParsedElement]): All elements of the page.
        outside (list[int]): Indexes of the body elements that are in no picture.
        right_to_left (bool): Mirror the boxes, so that one set of rules serves both.
        page_size (tuple[float | None, float | None]): Width and height of the page.

    Returns:
        dict[int, Box]: Boxes by element index.
    """
    boxes = {
        i: box
        for i in outside
        if (box := elements[i].box) is not None
        and not (
            elements[i].label in PICTURE_LABELS
            and (elements[i].is_parasitic or _is_backdrop(box, page_size))
        )
    }
    if right_to_left:
        return {
            i: Box(-box.right, box.top, -box.left, box.bottom)
            for i, box in boxes.items()
        }
    return boxes


def _in_rows(boxes: dict[int, Box], page_height: float) -> float:
    """Measure how many single lines stand side by side, as label and value do.

    Args:
        boxes (dict[int, Box]): Boxes by element index.
        page_height (float): Height of the page, to tell a line from a paragraph.

    Returns:
        float: Share of the elements that share a row with one in another column.
    """
    lines = [i for i, box in boxes.items() if not is_multiline(box, page_height)]
    paired: set[int] = set()
    for n, i in enumerate(lines):
        for j in lines[n + 1 :]:
            a, b = boxes[i], boxes[j]
            shorter = min(a.bottom - a.top, b.bottom - b.top)
            level = _overlap(a.top, a.bottom, b.top, b.bottom) > _SAME_LINE * shorter
            if level and not _same_column(a, b):
                paired |= {i, j}
    return len(paired) / len(boxes) if boxes else 0.0


def _build_graph(boxes: dict[int, Box]) -> _Graph:
    """Add an edge for every pair that the two rules put in order."""
    ids = list(boxes)
    column: dict[int, set[int]] = {i: set() for i in ids}
    for n, i in enumerate(ids):
        for j in ids[n + 1 :]:
            if _same_column(boxes[i], boxes[j]):
                column[i].add(j)
                column[j].add(i)
    # Only an element that overlaps two separate columns can separate them.
    spanning = [k for k in ids if any(column[k] - column[i] - {i} for i in column[k])]
    after: dict[int, set[int]] = {i: set() for i in ids}
    for i in ids:
        for j in ids:
            if i == j:
                continue
            if j in column[i]:
                if _above(boxes[i], boxes[j]):
                    after[i].add(j)
            elif boxes[i].left < boxes[j].left and not (
                spanning
                and any(
                    _separates(boxes[k], boxes[i], boxes[j])
                    for k in spanning
                    if k in column[i] and k in column[j]
                )
            ):
                after[i].add(j)
    return _sort_graph(boxes, after)


def _sort_graph(boxes: dict[int, Box], after: dict[int, set[int]]) -> _Graph:
    """Sort the graph so that equal inputs always give equal output.

    Overlapping boxes can form a cycle. It is broken at the element with the fewest
    unmet predecessors, and the broken edges lower the confidence.

    Args:
        boxes (dict[int, Box]): Boxes by element index.
        after (dict[int, set[int]]): For each element, those that must follow it.

    Returns:
        _Graph: The order with its quality measures.
    """
    waiting = dict.fromkeys(boxes, 0)
    for followers in after.values():
        for j in followers:
            waiting[j] += 1
    edges = sum(waiting.values())

    def key(i: int) -> tuple[float, float, int]:
        """Order ready elements from the top, then from the left."""
        return (boxes[i].top, boxes[i].left, i)

    ready = [key(i) for i, count in waiting.items() if count == 0]
    heapq.heapify(ready)
    order: list[int] = []
    violated = 0
    while waiting:
        if ready:
            current = heapq.heappop(ready)[2]
        else:
            current = min(waiting, key=lambda i: (waiting[i], key(i)))
            violated += waiting[current]
        del waiting[current]
        order.append(current)
        for j in after[current]:
            if j in waiting:
                waiting[j] -= 1
                if waiting[j] == 0:
                    heapq.heappush(ready, key(j))

    joined = sum(b in after[a] for a, b in pairwise(order))
    return _Graph(
        order=order,
        determinacy=joined / (len(order) - 1) if len(order) > 1 else 1.0,
        acyclic=1 - violated / edges if edges else 1.0,
    )


def _sorted_within(body: list[int], order: list[int], chosen: set[int]) -> list[int]:
    """Reorder some elements among their own places, as the graph orders them.

    Args:
        body (list[int]): All body elements, in docling's order.
        order (list[int]): Order of the elements that took part in the graph.
        chosen (set[int]): Elements to reorder.

    Returns:
        list[int]: Every body element once.
    """
    ranked = [i for i in order if i in chosen]
    movable = set(ranked)
    replacements = iter(ranked)
    return [next(replacements) if i in movable else i for i in body]


def is_multiline(box: Box, page_height: float) -> bool:
    """Whether a box is taller than one line of text."""
    return box.bottom - box.top > _LINE_HEIGHT * page_height


def _with_unplaced(order: list[int], body: list[int]) -> list[int]:
    """Insert elements the graph left out after the element docling put before them.

    Args:
        order (list[int]): Order of the elements that took part.
        body (list[int]): All body elements, in docling's order.

    Returns:
        list[int]: Every body element once.
    """
    placed = set(order)
    followers: dict[int | None, list[int]] = {}
    anchor: int | None = None
    for i in body:
        if i in placed:
            anchor = i
        else:
            followers.setdefault(anchor, []).append(i)
    result = followers.get(None, [])[:]
    for i in order:
        result.append(i)
        result.extend(followers.get(i, ()))
    return result


def _confidence(
    graph: _Graph,
    boxes: dict[int, Box],
    *,
    coverage: float,
    engine_order: list[int] | None,
) -> float | None:
    """Combine agreement, determinacy and geometry into one score."""
    if not boxes:
        return None
    geometry = _geometry(boxes)
    if engine_order is None:
        weight = _DETERMINACY_WEIGHT + _GEOMETRY_WEIGHT
        quality = (
            _DETERMINACY_WEIGHT * graph.determinacy + _GEOMETRY_WEIGHT * geometry
        ) / weight
        quality *= _SINGLE_SOURCE_CAP
    else:
        quality = (
            _AGREEMENT_WEIGHT * _agreement(graph.order, engine_order)
            + _DETERMINACY_WEIGHT * graph.determinacy
            + _GEOMETRY_WEIGHT * geometry
        )
    return round(quality * coverage * graph.acyclic, 4)


def _coverage(elements: Sequence[ParsedElement], body: list[int]) -> float:
    """Share of the body elements that have a position, speaker notes aside.

    Notes and comments belong to no place on the page, so their lack of one says
    nothing about the order.
    """
    placeable = [i for i in body if elements[i].layer != "notes"]
    located = sum(elements[i].box is not None for i in placeable)
    return located / len(placeable) if placeable else 1.0


def _geometry(boxes: dict[int, Box]) -> float:
    """Measure how many elements lie on top of another one.

    Args:
        boxes (dict[int, Box]): Boxes by element index.

    Returns:
        float: 1.0 when no two elements compete for the same area.
    """
    # Only boxes whose heights overlap can share area: with the boxes sorted from
    # the top, each one is compared with those that start before it ends.
    ids = sorted(boxes, key=lambda i: boxes[i].top)
    conflicting: set[int] = set()
    for n, i in enumerate(ids):
        for m in range(n + 1, len(ids)):
            j = ids[m]
            if boxes[j].top >= boxes[i].bottom:
                break
            smaller = min(_area(boxes[i]), _area(boxes[j]))
            if _shared_area(boxes[i], boxes[j]) > _CONFLICT_OVERLAP * smaller:
                conflicting |= {i, j}
    return 1 - len(conflicting) / len(ids)


def _agreement(order: list[int], other: list[int]) -> float:
    """Compare two orders of the same elements with Kendall's tau, clipped at 0.

    Args:
        order (list[int]): One order.
        other (list[int]): Another order of the same elements.

    Returns:
        float: 1.0 for the same order, 0.0 for unrelated or reversed ones.
    """
    count = len(order)
    if count < 2:
        return 1.0
    position = {i: n for n, i in enumerate(other)}
    ranks = [position[i] for i in order]
    inversions = sum(
        first > second for n, first in enumerate(ranks) for second in ranks[n + 1 :]
    )
    return max(0.0, 1 - 4 * inversions / (count * (count - 1)))


def _overlap(start_a: float, end_a: float, start_b: float, end_b: float) -> float:
    """Length shared by two intervals; negative for a gap between them."""
    return min(end_a, end_b) - max(start_a, start_b)


def _same_column(a: Box, b: Box) -> bool:
    """Whether two boxes overlap horizontally."""
    narrower = min(a.right - a.left, b.right - b.left)
    shared = _overlap(a.left, a.right, b.left, b.right)
    return shared > _SAME_COLUMN_OVERLAP * narrower


def _above(a: Box, b: Box) -> bool:
    """Whether one box lies above another, allowing a little vertical overlap."""
    if a.top + a.bottom >= b.top + b.bottom:
        return False
    shorter = min(a.bottom - a.top, b.bottom - b.top)
    return _overlap(a.top, a.bottom, b.top, b.bottom) <= _VERTICAL_SLACK * shorter


def _separates(k: Box, i: Box, j: Box) -> bool:
    """Whether a box lies between two others, one above and one below."""
    return (_above(i, k) and _above(k, j)) or (_above(j, k) and _above(k, i))


def _area(box: Box) -> float:
    """Area of a box."""
    return (box.right - box.left) * (box.bottom - box.top)


def _shared_area(a: Box, b: Box) -> float:
    """Area that two boxes have in common."""
    width = _overlap(a.left, a.right, b.left, b.right)
    height = _overlap(a.top, a.bottom, b.top, b.bottom)
    return width * height if width > 0 and height > 0 else 0.0
