"""Finds page furniture: running headers, footers and page numbers.

docling labels most of it. This module adds what repeats across pages but was labelled
as text, and tells page numbers apart, for which docling has no label. The elements stay
in the DOM; Chunk decides what to leave out, because some legal and financial footers
carry content.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import TYPE_CHECKING

from foundry_unify.contracts.output import ParasiticType

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from foundry_unify.processing.parsed import ParsedElement, ParsedPage

_EDGE_ZONE = 0.12
_MAX_WORDS = 25
_MAX_PER_ZONE = 10
_SAME_HEIGHT = 0.02
_SAME_TEXT = 0.85
_MIN_PAGES = 3
_MIN_COVERAGE = 0.5
_HEADING_COVERAGE = 0.8
_MAX_GAP = 4

_HEADINGS = frozenset({"section_header", "title"})
_ROMAN = re.compile(
    r"m{0,3}(cm|cd|d?c{0,3})(xc|xl|l?x{0,3})(ix|iv|v?i{0,3})", re.IGNORECASE
)
_ROMAN_VALUES = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
_PAGE_NUMBER = re.compile(
    r"""
    (?: page | pg\.? | p\.? )? \s*                  # optional prefix
    [-\u2013\u2014|\[(]* \s*
    ( \d{1,4} | [ivxlcdm]{1,7} )                    # the number
    \s* [-\u2013\u2014|\])]*
    (?: \s* (?: of | / ) \s* \d{1,4} )?              # optional total
    """,
    re.IGNORECASE | re.VERBOSE,
)


@dataclass(frozen=True, slots=True)
class _Candidate:
    """A short text in the top or bottom margin of one page."""

    page: int
    element: ParsedElement
    zone: ParasiticType
    center: float


@dataclass(slots=True)
class _Cluster:
    """Margin texts that repeat at one height."""

    zone: ParasiticType
    key: str
    center: float
    members: list[_Candidate] = field(default_factory=list)


def mark_furniture(pages: Sequence[ParsedPage]) -> None:
    """Set ``parasitic_type`` on every element that is page furniture.

    Args:
        pages (Sequence[ParsedPage]): All pages of the document, in order. A repeated
            header cannot be recognized from one page.
    """
    for page in pages:
        for element in page.elements:
            element.parasitic_type = element.own_furniture
    candidates = [c for page in pages for c in _edge_elements(page)]
    if len(pages) >= _MIN_PAGES:
        for cluster in _repeated(candidates):
            if _is_running(cluster, len(pages)):
                for member in cluster.members:
                    if member.element.parasitic_type is None:
                        member.element.parasitic_type = cluster.zone
    _mark_page_numbers(candidates)


def _edge_elements(page: ParsedPage) -> Iterable[_Candidate]:
    """Yield short texts that lie entirely in the top or bottom margin.

    Args:
        page (ParsedPage): The page to search.

    Yields:
        _Candidate: Elements nearest to the edge first, a limited number per margin.
    """
    if not page.height:
        return
    top: list[_Candidate] = []
    bottom: list[_Candidate] = []
    for element in page.elements:
        words = len(element.text.split())
        # A footnote belongs to the text even where it sits in the bottom margin.
        if element.label == "footnote" or element.box is None:
            continue
        if not 0 < words <= _MAX_WORDS:
            continue
        start, end = element.box.top / page.height, element.box.bottom / page.height
        center = (start + end) / 2
        if end <= _EDGE_ZONE:
            top.append(
                _Candidate(page.page_number, element, ParasiticType.PAGE_HEADER, center)
            )
        elif start >= 1 - _EDGE_ZONE:
            bottom.append(
                _Candidate(page.page_number, element, ParasiticType.PAGE_FOOTER, center)
            )
    yield from sorted(top, key=lambda c: c.center)[:_MAX_PER_ZONE]
    yield from sorted(bottom, key=lambda c: -c.center)[:_MAX_PER_ZONE]


def _repeated(candidates: Iterable[_Candidate]) -> list[_Cluster]:
    """Group texts that recur at the same height, ignoring numbers in them.

    Args:
        candidates (Iterable[_Candidate]): Margin texts in page order.

    Returns:
        list[_Cluster]: Groups, including those with a single member.
    """
    clusters: list[_Cluster] = []
    # Comparing only with recently seen texts keeps this linear in the page count.
    recent: list[_Cluster] = []
    for candidate in candidates:
        key = re.sub(r"\d+", "#", " ".join(candidate.element.text.split()).casefold())
        if not any(char.isalpha() for char in key):
            continue
        recent = [c for c in recent if candidate.page - c.members[-1].page <= _MAX_GAP]
        for cluster in recent:
            if (
                cluster.zone is candidate.zone
                and abs(cluster.center - candidate.center) <= _SAME_HEIGHT
                and _similar(cluster.key, key)
            ):
                cluster.members.append(candidate)
                break
        else:
            cluster = _Cluster(candidate.zone, key, candidate.center, [candidate])
            clusters.append(cluster)
            recent.append(cluster)
    return clusters


def _similar(a: str, b: str) -> bool:
    """Whether two texts match, allowing for a few recognition errors."""
    if a == b:
        return True
    matcher = SequenceMatcher(None, a, b, autojunk=False)
    return matcher.real_quick_ratio() >= _SAME_TEXT and matcher.ratio() >= _SAME_TEXT


def _is_running(cluster: _Cluster, page_count: int) -> bool:
    """Whether a cluster repeats often enough to be a running title."""
    pages = sorted({member.page for member in cluster.members})
    if len(pages) < _MIN_PAGES:
        return False
    # Slide decks repeat titles on purpose, so a heading needs much stronger evidence.
    if any(member.element.label in _HEADINGS for member in cluster.members):
        return len(pages) / page_count >= _HEADING_COVERAGE
    # Books often alternate between a left and a right running head.
    step = 2 if len({page % 2 for page in pages}) == 1 else 1
    expected = (pages[-1] - pages[0]) / step + 1
    return len(pages) / expected >= _MIN_COVERAGE


def _mark_page_numbers(candidates: Sequence[_Candidate]) -> None:
    """Mark margin numbers that advance with the pages.

    Args:
        candidates (Sequence[_Candidate]): Margin texts.
    """
    numbered = [
        (value - candidate.page, candidate)
        for candidate in candidates
        if (value := page_number_value(candidate.element.text)) is not None
    ]
    offsets = Counter(offset for offset, _ in numbered)
    for offset, candidate in numbered:
        labelled = candidate.element.parasitic_type is not None
        if labelled or offsets[offset] >= _MIN_PAGES:
            candidate.element.parasitic_type = ParasiticType.PAGE_NUMBER


def page_number_value(text: str) -> int | None:
    """Read a printed page number.

    Args:
        text (str): Element text, such as ``"- 12 -"``, ``"Page 5 of 20"`` or ``"xiv"``.

    Returns:
        int | None: The number, or None when the text is anything else.
    """
    match = _PAGE_NUMBER.fullmatch(text.strip())
    if match is None:
        return None
    printed = match.group(1).lower()
    if printed.isdecimal():
        return int(printed)
    if not _ROMAN.fullmatch(printed):
        return None
    values = [_ROMAN_VALUES[char] for char in printed]
    return sum(
        -value if value < following else value
        for value, following in zip(values, [*values[1:], 0], strict=True)
    )
