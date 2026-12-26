"""Finds page furniture: running headers, footers and page numbers.

docling labels most of it. This module adds what repeats across pages but was labelled
as text, and tells page numbers apart, for which docling has no label. The elements stay
in the DOM; Chunk decides what to leave out, because some legal and financial footers
carry content.

Known limitations. A line is kept when its number differs between pages without
following them: a numbering that restarts and is printed bare, as "1/2", after a word
other than "page", "pg" and "p.", or in a heading, and a print time with seconds. A line
is flagged although it is content when its number follows the pages by chance, when its
digits are joined to letters, as in INV000123, or when only a page that it cites
differs, as in "see p. 4".
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import InitVar, dataclass, field
from difflib import SequenceMatcher
from typing import TYPE_CHECKING

from foundry_unify.contracts.output import ParasiticType

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from foundry_unify.processing.parsed import ParsedElement, ParsedPage

_EDGE_ZONE = 0.12
_MAX_WORDS = 25
# Far above 25 words of most text. It also bounds int() on the numbers in a margin,
# which refuses more than 4300 digits.
_MAX_CHARS = 500
# Characters of scripts written without spaces between words. Korean uses spaces.
_UNSPACED = re.compile(
    r"""
    [\u0e00-\u0fff\u1000-\u109f\u1780-\u17ff]  # Thai, Lao, Tibetan, Myanmar, Khmer
    | [\u3040-\u30ff\u31f0-\u31ff\uff66-\uff9f]  # kana
    | [\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003ffff]  # Han
    """,
    re.VERBOSE,
)
_MAX_PER_ZONE = 10
_SAME_HEIGHT = 0.02
_SAME_TEXT = 0.85
_MIN_PAGES = 3
_MIN_COVERAGE = 0.5
_HEADING_COVERAGE = 0.8
_MAX_GAP = 4

_HEADINGS = frozenset({"section_header", "title"})
# These belong to the text even where they sit in a margin.
NEVER_RUNNING = frozenset({"footnote", "caption"})
_LABELLED_FURNITURE = frozenset({"page_header", "page_footer"})
# Not the digit inside a misread word or a code. Only Latin letters and digits join a
# number to a word: Chinese, Japanese and Korean put no space around it.
_NUMBER = re.compile(r"(?<![A-Za-z0-9])\d+(?![A-Za-z0-9])")
_DIGITS = re.compile(r"\d+")
_PAGE_WORD = r"(?<![a-z])(?:page|pg\.?|p\.)\s*\d{1,4}"  # matched in casefolded text
# A page word with its number and any total, as in "page 1 of 2" or "page 1/2".
_PAGE_GROUP = re.compile(_PAGE_WORD + r"(?:\s*(?:of|/)\s*\d{1,4})?(?![a-z0-9])")
# A page number that is set apart: after a page word, or alone between "|" bars.
_PAGE_FIELD = re.compile(
    _PAGE_WORD
    + r"""(?![a-z0-9])
    | (?: ^ | (?<=\|) ) \s* \d{1,4} \s* (?=\|)
    | (?<=\|) \s* \d{1,4} $
    """,
    re.VERBOSE,
)
_ROMAN = re.compile(
    r"m{0,3}(cm|cd|d?c{0,3})(xc|xl|l?x{0,3})(ix|iv|v?i{0,3})",
    # Without ASCII, a dotless i (U+0131) counts as an i.
    re.IGNORECASE | re.ASCII,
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


def is_short(text: str) -> bool:
    """Whether a text is short enough to be page furniture.

    A paragraph in a script without spaces can count as one word, so there each
    character counts as half a word.

    Args:
        text (str): Element text.

    Returns:
        bool: True for at most 25 words.
    """
    if len(text) > _MAX_CHARS:
        return False
    spaced, unspaced = _UNSPACED.subn("", text)
    return len(spaced.split()) + unspaced / 2 <= _MAX_WORDS


def _mask(pattern: re.Pattern[str], text: str) -> str:
    """Replace the digits of every match with "#"."""

    def hide(match: re.Match[str]) -> str:
        """Keep the words of a match, not its digits."""
        return _DIGITS.sub("#", match.group())

    return pattern.sub(hide, text)


@dataclass(slots=True)
class _Candidate:
    """A short text in the top or bottom margin of one page.

    The forms that are compared are worked out once, as each text is compared with many
    others. ``key`` and ``numbers`` serve running text; ``title_key`` and
    ``title_numbers`` serve headings, where less may differ.
    """

    page: int
    element: ParsedElement
    zone: ParasiticType
    center: float
    page_count: InitVar[int]
    heading: bool = field(init=False)
    key: str = field(init=False)
    numbers: tuple[int, ...] = field(init=False)
    title_key: str = field(init=False)
    title_numbers: tuple[int, ...] = field(init=False)

    def __post_init__(self, page_count: int) -> None:
        """Even out case and spacing, then take the numbers out of the text."""
        text = " ".join(self.element.text.split()).casefold()
        self.heading = self.element.label in _HEADINGS

        # A page number restarts in a bundle, so it may be anything up to the number
        # of pages. A larger number after "page" is an amount, as in "this page 125".
        def restartable(match: re.Match[str]) -> str:
            """Hide the digits of a number that can be a restarting page number."""
            numbers: list[str] = _DIGITS.findall(match.group())
            number = int(numbers[0])
            hidden = _DIGITS.sub("#", match.group())
            return hidden if number <= page_count else match.group()

        masked = _PAGE_GROUP.sub(restartable, text)
        self.key = _NUMBER.sub("#", masked)
        found: list[str] = _NUMBER.findall(masked)
        self.numbers = tuple(map(int, found))
        self.title_key = _mask(_PAGE_FIELD, text)
        fields: list[str] = _PAGE_FIELD.findall(text)
        found = _DIGITS.findall(" ".join(fields))
        self.title_numbers = tuple(map(int, found))


@dataclass(slots=True)
class _Cluster:
    """Margin texts that repeat at one height."""

    zone: ParasiticType
    key: str
    center: float
    members: list[_Candidate] = field(default_factory=list)
    has_heading: bool = False


def mark_furniture(pages: Sequence[ParsedPage]) -> None:
    """Set ``parasitic_type`` on every element that is page furniture.

    Args:
        pages (Sequence[ParsedPage]): All pages of the document, in order. A repeated
            header cannot be recognized from one page.
    """
    for page in pages:
        for element in page.elements:
            element.parasitic_type = element.own_furniture
            element.repeats_in_margin = False
    candidates = [c for page in pages for c in _edge_elements(page, len(pages))]
    if len(pages) >= _MIN_PAGES:
        for cluster in _repeated(candidates):
            if _is_running(cluster, len(pages)):
                for member in cluster.members:
                    if member.element.parasitic_type is None:
                        member.element.parasitic_type = cluster.zone
    _mark_twins(candidates)
    _mark_page_numbers(candidates)


def _edge_elements(page: ParsedPage, page_count: int) -> Iterable[_Candidate]:
    """Yield short texts that lie entirely in the top or bottom margin.

    Args:
        page (ParsedPage): The page to search.
        page_count (int): Number of pages of the document.

    Yields:
        _Candidate: Elements nearest to the edge first, a limited number per margin.
    """
    if not page.height:
        return
    top: list[_Candidate] = []
    bottom: list[_Candidate] = []
    for element in page.elements:
        if element.label in NEVER_RUNNING or element.box is None:
            continue
        # Hidden text and remarks are no evidence that a visible line repeats.
        if element.is_comment or element.layer == "invisible":
            continue
        if not element.text.strip() or not is_short(element.text):
            continue
        start, end = element.box.top / page.height, element.box.bottom / page.height
        center = (start + end) / 2
        if end <= _EDGE_ZONE:
            top.append(
                _Candidate(
                    page.page_number,
                    element,
                    ParasiticType.PAGE_HEADER,
                    center,
                    page_count,
                )
            )
        elif start >= 1 - _EDGE_ZONE:
            bottom.append(
                _Candidate(
                    page.page_number,
                    element,
                    ParasiticType.PAGE_FOOTER,
                    center,
                    page_count,
                )
            )
    yield from sorted(top, key=lambda c: c.center)[:_MAX_PER_ZONE]
    yield from sorted(bottom, key=lambda c: -c.center)[:_MAX_PER_ZONE]


def _mark_twins(candidates: Sequence[_Candidate]) -> None:
    """Note margin lines that stand at the same place on a nearby page.

    Two pages are too few to show that a line repeats, so that alone does not flag it.
    docling, though, may label a footer on one page and not on the next: the twin of a
    line it labelled is flagged like it. Any other twin is only kept from being read as
    the start or end of a paragraph.

    Args:
        candidates (Sequence[_Candidate]): Margin texts in page order.
    """
    alike: defaultdict[tuple[ParasiticType, str], list[_Candidate]] = defaultdict(list)
    for candidate in candidates:
        if not candidate.heading:
            alike[candidate.zone, candidate.key].append(candidate)
    for group in alike.values():
        pages = [member.page for member in group]
        for candidate in group:
            start = bisect_left(pages, candidate.page - _MAX_GAP)
            stop = bisect_right(pages, candidate.page + _MAX_GAP)
            twins = [
                other
                for other in group[start:stop]
                if other.page != candidate.page and _stands_like(candidate, other)
            ]
            if not twins:
                continue
            candidate.element.repeats_in_margin = True
            # A line without a word says too little to be flagged.
            words = any(char.isalpha() for char in candidate.key)
            labelled = any(o.element.label in _LABELLED_FURNITURE for o in twins)
            if words and labelled and candidate.element.parasitic_type is None:
                candidate.element.parasitic_type = candidate.zone


def _stands_like(candidate: _Candidate, other: _Candidate) -> bool:
    """Whether two margin texts with one key stand alike on their pages."""
    return abs(candidate.center - other.center) <= _SAME_HEIGHT and _numbers_fit(
        (candidate.page, other.page, other.page),
        (candidate.numbers, other.numbers, other.numbers),
    )


def _repeated(candidates: Iterable[_Candidate]) -> list[_Cluster]:
    """Group texts that recur at the same height.

    Args:
        candidates (Iterable[_Candidate]): Margin texts in page order.

    Returns:
        list[_Cluster]: Groups, including those with a single member.
    """
    clusters: list[_Cluster] = []
    # Comparing only with recently seen texts keeps this linear in the page count.
    recent: list[_Cluster] = []
    for candidate in candidates:
        if not any(char.isalpha() for char in candidate.key):
            continue
        recent = [c for c in recent if candidate.page - c.members[-1].page <= _MAX_GAP]
        level = [
            c
            for c in recent
            if c.zone is candidate.zone
            and abs(c.center - candidate.center) <= _SAME_HEIGHT
        ]
        cluster = _find(level, candidate)
        if cluster is None:
            cluster = _Cluster(candidate.zone, candidate.key, candidate.center)
            clusters.append(cluster)
            recent.append(cluster)
        cluster.members.append(candidate)
        cluster.has_heading |= candidate.heading
    return clusters


def _find(clusters: Sequence[_Cluster], candidate: _Candidate) -> _Cluster | None:
    """Find the cluster a text belongs to, trying identical texts before similar ones.

    Args:
        clusters (Sequence[_Cluster]): Recent clusters at the height of the text.
        candidate (_Candidate): A text further down in the document.

    Returns:
        _Cluster | None: The cluster, or None when the text starts a new one.
    """
    for identical in (True, False):
        for cluster in clusters:
            if (cluster.key == candidate.key) is identical and _same_title(
                cluster, candidate
            ):
                return cluster
    return None


def _same_title(cluster: _Cluster, candidate: _Candidate) -> bool:
    """Whether a margin text is another instance of a cluster's running title.

    A heading names its section, so "Annex 1" and "Annex 2" are two of them: headings
    must be identical, apart from a page number that is set apart and advances with the
    pages. Elsewhere a few recognition errors are allowed. A number after a page word
    may be anything, and any other number may differ only where it advances with the
    pages, as a section number does. An invoice number or a total does not, and is
    content.

    Args:
        cluster (_Cluster): Margin texts that repeat.
        candidate (_Candidate): A text further down in the document.

    Returns:
        bool: True when the text belongs to the cluster.
    """
    first, last = cluster.members[0], cluster.members[-1]
    if cluster.has_heading or candidate.heading:
        return candidate.title_key == first.title_key == last.title_key and (
            _numbers_fit(
                (candidate.page, first.page, last.page),
                (candidate.title_numbers, first.title_numbers, last.title_numbers),
            )
        )
    # The numbers first: comparing them costs far less than comparing the texts.
    return _numbers_fit(
        (candidate.page, first.page, last.page),
        (candidate.numbers, first.numbers, last.numbers),
    ) and _similar(cluster.key, candidate.key)


def _numbers_fit(
    pages: tuple[int, int, int],
    numbers: tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]],
) -> bool:
    """Whether each number stays the same or advances with the pages.

    Every cluster holds, at each position, either one value or one difference between
    value and page. Its first and last member therefore stand for all of them.

    Args:
        pages (tuple[int, int, int]): Pages of a text, then of the first and the last
            member of a cluster.
        numbers (tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]]): Their
            numbers, in the same order.

    Returns:
        bool: True when the text fits the numbers seen so far.
    """
    new, old, latest = numbers
    if not len(new) == len(old) == len(latest):
        return False
    page, first_page, last_page = pages
    return all(
        (a == b == c) or (a - b == page - first_page and a - c == page - last_page)
        for a, b, c in zip(new, old, latest, strict=True)
    )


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
    # Pages are counted, not hits: equal values side by side are data, not numbering.
    offsets = Counter(offset for offset, _ in {(o, c.page) for o, c in numbered})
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
