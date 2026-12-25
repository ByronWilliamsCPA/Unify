"""Applies the furniture that Prepare-Doc detected on its page images.

The contract has Prepare-Doc report watermarks, stamps and signatures as boxes on the
page image; docling has no label for them. No producer sends these boxes yet, so this
is tested on hand-made input only.

Boxes are compared as fractions of the page, which holds whatever the resolution.
A flagged element is left out of Chunk's output, so a wrong flag loses content. Tables
and long texts are therefore never flagged: a watermark often lies across them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, NamedTuple

from foundry_unify.contracts.output import ParasiticType

if TYPE_CHECKING:
    from collections.abc import Sequence

    from foundry_unify.contracts.document import DetectedElement, PageMetadata
    from foundry_unify.processing.parsed import ParsedPage

# Both boxes must mostly coincide. A watermark box over a whole page then leaves the
# paragraphs under it alone.
_MIN_SHARED: Final = 0.5
_MAX_WORDS: Final = 25
# Chinese, Japanese and Thai use few spaces, so a paragraph can count as one word.
_MAX_CHARS: Final = 200

_TYPES: Final = {
    "watermark": ParasiticType.WATERMARK,
    "stamp": ParasiticType.STAMP,
    "signature": ParasiticType.SIGNATURE,
    "page_header": ParasiticType.PAGE_HEADER,
    "page_footer": ParasiticType.PAGE_FOOTER,
}


class Mark(NamedTuple):
    """Furniture found upstream, as fractions of the page width and height."""

    kind: ParasiticType
    left: float
    top: float
    right: float
    bottom: float


def read_marks(pages: Sequence[PageMetadata]) -> dict[int, list[Mark]]:
    """Turn the detected elements of the metadata into marks by page number.

    Args:
        pages (Sequence[PageMetadata]): Pages as Prepare-Doc saw them.

    Returns:
        dict[int, list[Mark]]: Marks of each page that has any, numbered from 1.
    """
    marks: dict[int, list[Mark]] = {}
    for page in pages:
        width, height, index = page.width_px, page.height_px, page.page_index
        if width is None or height is None or index is None:
            continue
        for element in page.detected_elements:
            kind = _kind(element)
            if kind is None or element.bbox is None:
                continue
            left, top, box_width, box_height = element.bbox
            marks.setdefault(index + 1, []).append(
                Mark(
                    kind,
                    left / width,
                    top / height,
                    (left + box_width) / width,
                    (top + box_height) / height,
                )
            )
    return marks


def apply_marks(pages: Sequence[ParsedPage], marks: dict[int, list[Mark]]) -> None:
    """Flag the elements that a mark covers and that are not yet furniture.

    Args:
        pages (Sequence[ParsedPage]): Pages with their sizes and elements.
        marks (dict[int, list[Mark]]): Marks by page number.
    """
    for page in pages:
        found = marks.get(page.page_number)
        if not found or not page.width or not page.height:
            continue
        for element in page.elements:
            box = element.box
            if (
                box is None
                or element.parasitic_type is not None
                or element.table is not None
                or len(element.text.split()) > _MAX_WORDS
                or len(element.text) > _MAX_CHARS
            ):
                continue
            fraction = (
                box.left / page.width,
                box.top / page.height,
                box.right / page.width,
                box.bottom / page.height,
            )
            element.parasitic_type = next(
                (mark.kind for mark in found if _coincide(fraction, mark)), None
            )


def _kind(element: DetectedElement) -> ParasiticType | None:
    """Say what kind of furniture a detected element marks, if any."""
    kind = _TYPES.get(element.element_type.lower())
    if kind is not None:
        return kind
    if element.is_parasitic:
        named = (element.parasitic_type or "").lower()
        return ParasiticType.WATERMARK if "watermark" in named else ParasiticType.OTHER
    return None


def _coincide(box: tuple[float, float, float, float], mark: Mark) -> bool:
    """Whether an element's box and a mark mostly cover each other."""
    left, top, right, bottom = box
    width = min(right, mark.right) - max(left, mark.left)
    height = min(bottom, mark.bottom) - max(top, mark.top)
    if width <= 0 or height <= 0:
        return False
    shared = width * height
    own = (right - left) * (bottom - top)
    theirs = (mark.right - mark.left) * (mark.bottom - mark.top)
    return shared >= _MIN_SHARED * own and shared >= _MIN_SHARED * theirs
