"""Relations between elements that only show once pages are read in order.

Chunk builds its chunks from these: the headings above an element give it context, and
a paragraph broken by a page break should end up in one chunk. Merging is Chunk's job,
because it has to keep the page range, so elements are linked here and left as they are.

Known limitation: a figure that covers most of a page counts as its background, so a
label in it that starts in lower case can be linked as a continuation.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from foundry_unify.processing.reading_order import PICTURE_LABELS, inside_pictures

if TYPE_CHECKING:
    from collections.abc import Sequence

    from foundry_unify.processing.parsed import ParsedElement, ParsedPage

_HEADINGS = frozenset({"title", "section_header"})
_NOT_PROSE = PICTURE_LABELS | {"footnote", "caption"}
_SENTENCE_ENDS = (".", "!", "?", ":", ";", "\u3002", "\uff01", "\uff1f")
_CLOSERS = "\"')]}\u201d\u2019\u00bb"
# A path is repeated on every element under it, so its size is bounded. A text of
# any length can be styled as a heading.
_MAX_PATH_HEADINGS = 8
_MAX_HEADING_CHARS = 200
_MAX_PATH_CHARS = 400


def assign_heading_paths(pages: Sequence[ParsedPage]) -> None:
    """Record for every element the headings it sits under.

    docling reports every heading as level 1 unless its hierarchy option found more, so
    with a flat document the path is the last heading only. A long heading is cut
    short, and a long path keeps the nearest headings.

    Args:
        pages (Sequence[ParsedPage]): Pages in order, elements in reading order.
    """
    open_headings: list[tuple[int, str]] = []
    current: tuple[str, ...] = ()
    for page in pages:
        for element in page.elements:
            if element.parasitic_type is not None:
                continue
            if element.label in _HEADINGS and element.text.strip():
                level = 0 if element.label == "title" else element.heading_level or 1
                while open_headings and open_headings[-1][0] >= level:
                    open_headings.pop()
                element.heading_path = _path(open_headings)
                open_headings.append((level, _shortened(element.text.strip())))
                current = _path(open_headings)
            else:
                element.heading_path = current


def _shortened(heading: str) -> str:
    """Cut a heading that is too long for a path, and say so with an ellipsis."""
    if len(heading) <= _MAX_HEADING_CHARS:
        return heading
    return f"{heading[: _MAX_HEADING_CHARS - 1]}\u2026"


def _path(open_headings: Sequence[tuple[int, str]]) -> tuple[str, ...]:
    """The nearest headings, outermost first, as many as fit."""
    kept: list[str] = []
    room = _MAX_PATH_CHARS
    for _, text in reversed(open_headings[-_MAX_PATH_HEADINGS:]):
        room -= len(text)
        if room < 0:
            break
        kept.append(text)
    return tuple(reversed(kept))


def link_continuations(pages: Sequence[ParsedPage]) -> None:
    """Link a paragraph to the one it continues from the page before.

    Args:
        pages (Sequence[ParsedPage]): Pages in order, elements in reading order.
    """
    previous: tuple[int, ParsedElement] | None = None
    seen: set[int] = set()  # ids of the elements already in the running text
    for page in pages:
        # The labels of a figure are read with it, but are no part of the text.
        inside = inside_pictures(page.elements, (page.width, page.height))
        flow = [
            e for i, e in enumerate(page.elements) if i not in inside and _in_flow(e)
        ]
        # docling reported the parts of one item as one text, or would have across
        # the end of a page range, whatever they look like.
        parts = [e for e in flow if id(e.split_from) in seen]
        for element in parts:
            element.continues_from = element.split_from
        if (
            previous is not None
            and flow
            and page.page_number == previous[0] + 1
            and flow[0].continues_from is None
            and all(e.split_from is not previous[1] for e in parts)
            and _continues(previous[1], flow[0])
        ):
            flow[0].continues_from = previous[1]
        seen.update(map(id, flow))
        previous = (page.page_number, flow[-1]) if flow else None


def _in_flow(element: ParsedElement) -> bool:
    """Whether an element is part of the running text."""
    return (
        element.parasitic_type is None
        and not element.repeats_in_margin
        and element.linked_to is None  # a note of a table or picture
        and element.label not in _NOT_PROSE
        and bool(element.text.strip())
    )


def _continues(before: ParsedElement, after: ParsedElement) -> bool:
    """Judge whether two paragraphs are one that a page break cut in two.

    Only a lower case start counts. A capital can also start a new paragraph, and a
    wrong link would glue unrelated text together.

    Args:
        before (ParsedElement): Last paragraph of a page.
        after (ParsedElement): First paragraph of the next page.

    Returns:
        bool: True when the second paragraph finishes the first.
    """
    if before.label != "text" or after.label != "text":
        return False
    head = before.text.rstrip().rstrip(_CLOSERS)
    return (
        bool(head)
        and not head.endswith(_SENTENCE_ENDS)
        and after.text.lstrip()[0].islower()
    )
