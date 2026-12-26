"""Draw one SVG per page of a DoclingDOM.json, to check the layout by eye.

A developer tool, not part of the service. A page shows the box of every element, its
type and reading-order position, page furniture in grey, and the ``continues_from``
and ``linked_to`` links, beside a list of the elements in reading order. The lines of
the reading order and of the links run from box centre to box centre, wherever the tags
are; arrow heads and the ties from tags to their boxes are drawn above the tags. See
docs/guides/layout-overlay.md.

Usage:
    uv run python tools/render_overlay.py DoclingDOM.json --out overlay/
        [--images 01-preprocessed/]

Boxes are PDF points from the page's top-left corner (``contracts/output.py``), which
is also how SVG counts, so they are drawn as they stand.

Everything in the DOM comes from an untrusted document. It reaches the SVG only as
text and attribute values set by ``_add``, which drops the characters XML forbids;
ElementTree escapes the rest. The SVG has no script and refers to nothing outside
itself. File names come from page numbers alone.
"""

from __future__ import annotations

import argparse
import base64
import math
import re
import sys
import unicodedata

# Only builds the SVG and never parses XML, so parser attacks do not apply.
import xml.etree.ElementTree as ET  # nosec B405
from collections import defaultdict
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from textwrap import wrap
from typing import TYPE_CHECKING, NamedTuple, cast

from pydantic import ValidationError as PydanticValidationError

from foundry_unify.contracts.output import (
    DoclingDOM,
    ElementType,
    OutputModel,
    PageDOM,
)
from foundry_unify.core.exceptions import (
    ConfigurationError,
    ProjectBaseError,
    ResourceNotFoundError,
    ValidationError,
)
from foundry_unify.utils.logging import get_logger, setup_logging

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from foundry_unify.contracts.output import LayoutElement, ProcessingWarning

logger = get_logger(__name__)

# Everything outside the XML 1.0 character range, lone surrogates included.
_XML_INVALID = re.compile(r"[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
# Legal in XML, but they reorder the text around them when it is displayed.
_BIDI_CONTROLS = re.compile(r"[\u202a-\u202e\u2066-\u2069]")

_MAX_PAGE_NUMBER = 1_000_000
_MIN_SIDE, _MAX_SIDE = 1.0, 1_000_000.0
_MAX_IMAGE_BYTES = 50_000_000
_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_MAGIC = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"))

# Lengths below are in units of 1/800 of the page's longer side, shown as 2 pixels.
_PIXELS_PER_UNIT = 2
_UNITS_PER_LONG_SIDE = 800
_FONT = 9.0
_CHAR = 0.6 * _FONT  # advance of a monospace character
_BADGE_HEIGHT = 12.0
_PANEL_WIDTH = 440.0
_PANEL_COLUMNS = 78
_LINE = 11.0
_MAX_PLACED = 600  # beyond this many boxes, badges are no longer kept apart
_MAX_ID = 24
_MAX_TOOLTIP_TEXT = 2000
_MAX_WARNINGS = 12
_INSET = 2.0  # how far into its box the tie of a tag reaches
_MARK = 8.0  # side of the room that tags leave free round arrow heads and ties
_SLACK = 1e-6  # rounding allowed when a tag is said to touch its box
_BOW = 7.0  # how far a link steps aside, so that its head misses the reading order's
_SHORTEST_HEADED = 3.0  # between centres closer than this a head points anywhere
_DEFAULT_SIDE = 800.0  # points; the sheet for a page image without a page size

_COLOURS = {
    ElementType.TITLE: "#b91c1c",
    ElementType.SECTION_HEADER: "#b91c1c",
    ElementType.TEXT: "#1d4ed8",
    ElementType.LIST_ITEM: "#0e7490",
    ElementType.TABLE: "#15803d",
    ElementType.PICTURE: "#a16207",
    ElementType.FORMULA: "#6d28d9",
    ElementType.CODE: "#6d28d9",
    ElementType.CAPTION: "#be185d",
    ElementType.FOOTNOTE: "#be185d",
    ElementType.HANDWRITING: "#9a3412",
    ElementType.FORM: "#4338ca",
    ElementType.KEY_VALUE: "#4338ca",
}
_PARASITIC_COLOUR = "#6b7280"
_PATH_COLOUR = "#ea580c"
_LINK_COLOUR = "#9333ea"
_INK = "#111827"

Point = tuple[float, float]


class Rect(NamedTuple):
    """A rectangle on the page, with left <= right and top <= bottom."""

    left: float
    top: float
    right: float
    bottom: float

    @property
    def center(self) -> Point:
        """The middle of the rectangle.

        Returns:
            tuple[float, float]: Its x and y.
        """
        return (self.left + self.right) / 2, (self.top + self.bottom) / 2

    @property
    def area(self) -> float:
        """Surface of the rectangle.

        Returns:
            float: Width times height.
        """
        return (self.right - self.left) * (self.bottom - self.top)

    def overlap(self, other: Rect) -> float:
        """Area shared with another rectangle.

        Args:
            other (Rect): The other rectangle.

        Returns:
            float: The shared area, 0 when they are apart.
        """
        width = min(self.right, other.right) - max(self.left, other.left)
        height = min(self.bottom, other.bottom) - max(self.top, other.top)
        return width * height if width > 0 and height > 0 else 0.0


class Segment(NamedTuple):
    """One line between two boxes, with the place of its arrow head.

    Attributes:
        kind (str): ``path`` for the reading order, ``link`` for a link.
        start (Point): The centre of the box it leaves.
        middle (Point): Where the arrow head goes.
        end (Point): The centre of the box it reaches.
    """

    kind: str
    start: Point
    middle: Point
    end: Point

    @property
    def outline(self) -> str:
        """The line as SVG path data.

        Returns:
            str: A move to the start and lines through the middle to the end.
        """
        start, middle, end = (
            f"{x:.6g} {y:.6g}" for x, y in (self.start, self.middle, self.end)
        )
        return f"M {start} L {middle} L {end}"


@dataclass(frozen=True, slots=True)
class Canvas:
    """The drawing area of one page.

    Attributes:
        width (float): Width in page units, 0 when there is nothing to place.
        height (float): Height in page units, 0 when there is nothing to place.
        unit (float): Length that all fonts and strokes are measured in.
        size_known (bool): Whether the DOM gave the page's size.
    """

    width: float
    height: float
    unit: float
    size_known: bool


@dataclass(frozen=True, slots=True)
class DocumentFacts:
    """What a page's drawing needs to know about the rest of the document.

    Attributes:
        page_total (int): Number of pages in the DOM.
        continued_by (Mapping[str, Sequence[str]]): Ids of the elements that continue
            the element with the key's id.
        warnings (Sequence[ProcessingWarning]): All warnings of the document.
    """

    page_total: int
    continued_by: Mapping[str, Sequence[str]]
    warnings: Sequence[ProcessingWarning]


@dataclass(frozen=True, slots=True)
class Item:
    """One element with what is worked out about how to draw it.

    Attributes:
        element (LayoutElement): The element.
        box (Rect | None): Where it is drawn, or None when it has no position.
        notes (str): Its links, in words.
    """

    element: LayoutElement
    box: Rect | None
    notes: str

    @property
    def parasitic(self) -> bool:
        """Whether the element is drawn as page furniture.

        Returns:
            bool: True when either parasitic field says so.
        """
        return self.element.is_parasitic or self.element.parasitic_type is not None

    @property
    def colour(self) -> str:
        """The colour of the element's box.

        Returns:
            str: A hex colour.
        """
        if self.parasitic:
            return _PARASITIC_COLOUR
        return _COLOURS.get(self.element.element_type, _INK)

    @property
    def title(self) -> str:
        """Reading-order position, type and kind of furniture.

        Returns:
            str: Such as ``3 Text`` or ``8 PageFooter [page_number]``.
        """
        text = f"{self.element.reading_order} {self.element.element_type.value}"
        if not self.parasitic:
            return text
        kind = self.element.parasitic_type
        return f"{text} [{kind.value if kind else 'parasitic'}]"


def load_dom(path: Path) -> DoclingDOM:
    """Read a DoclingDOM.json through the output models.

    Args:
        path (Path): The file.

    Returns:
        DoclingDOM: The document.

    Raises:
        ResourceNotFoundError: If the file cannot be read.
        ValidationError: If it is not a DoclingDOM, or its page numbers cannot name
            one file each.
    """
    try:
        raw = path.read_bytes()
    except OSError as exc:
        msg = "The DoclingDOM file cannot be read"
        raise ResourceNotFoundError(msg, resource_id=str(path)) from exc
    try:
        dom = DoclingDOM.model_validate_json(raw)
    except PydanticValidationError as exc:
        msg = f"Not a DoclingDOM: {_describe(exc)}"
        # Not chained: pydantic's own message quotes the document.
        raise ValidationError(msg) from None
    numbers = [page.page_number for page in dom.pages]
    if len(set(numbers)) != len(numbers):
        msg = "Two pages share a page number"
        raise ValidationError(msg, field="pages")
    if max(numbers, default=0) > _MAX_PAGE_NUMBER:
        msg = f"A page number is above {_MAX_PAGE_NUMBER}"
        raise ValidationError(msg, field="pages")
    return dom


def _describe(error: PydanticValidationError) -> str:
    """Say where a DOM is invalid without repeating anything it contains.

    Args:
        error (PydanticValidationError): What pydantic found.

    Returns:
        str: The first few places and error types. A key that is not a field name of
            the models may be document text, so it is shown as ``?``.
    """
    known = {name for m in OutputModel.__subclasses__() for name in m.model_fields}
    found = error.errors(include_url=False, include_context=False, include_input=False)
    places = [
        ".".join(
            str(part) if isinstance(part, int) or part in known else "?"
            for part in entry["loc"]
        )
        + f" ({entry['type']})"
        for entry in found[:5]
    ]
    return f"{len(found)} error(s): {', '.join(places)}"


def find_page_images(
    directory: Path, document_id: str, pages: Sequence[int]
) -> dict[int, Path]:
    """Find page images named as Prepare-Doc names them, ``page_0000.png`` first.

    Looked at are the files of ``directory`` and of its subdirectory named after the
    document; an image in the subdirectory wins over one of the same name above it.

    Args:
        directory (Path): Directory holding the images.
        document_id (str): ``document_id`` of the DOM.
        pages (Sequence[int]): Page numbers of the DOM, starting at 1.

    Returns:
        dict[int, Path]: Image per page number; pages without one are left out.

    Raises:
        ResourceNotFoundError: If a directory or a file in it cannot be looked at.
    """
    try:
        by_stem = _images_by_stem(directory)
        # #CRITICAL: security: the document id comes from upstream and may be a path.
        # #VERIFY: it is only compared with the names iterdir() returns, never joined.
        for entry in directory.iterdir():
            if entry.name == document_id and entry.is_dir():
                by_stem |= _images_by_stem(entry)
    except OSError as exc:
        msg = "The image directory cannot be read"
        raise ResourceNotFoundError(msg, resource_id=str(directory)) from exc
    # #ASSUME: data-integrity: page_0000 shows page 1, as the service assumes. A set
    # without it that reaches the last page number was counted from 1.
    # #VERIFY: look at the overlay; shifted images are obvious.
    last = max(pages, default=0)
    first = int("page_0000" not in by_stem and f"page_{last:04d}" in by_stem)
    return {
        number: by_stem[stem]
        for number in pages
        if (stem := f"page_{number - 1 + first:04d}") in by_stem
    }


def _images_by_stem(directory: Path) -> dict[str, Path]:
    """List the raster images of one directory.

    Args:
        directory (Path): The directory.

    Returns:
        dict[str, Path]: Image per lower-case name without suffix. Of two names that
            differ in the suffix only, the one that sorts last is taken.
    """
    return {
        path.stem.lower(): path
        for path in sorted(directory.iterdir())
        if path.suffix.lower() in _IMAGE_SUFFIXES and path.is_file()
    }


def _data_uri(path: Path) -> str | None:
    """Embed a raster image, so that the SVG refers to nothing outside itself.

    Args:
        path (Path): The image.

    Returns:
        str | None: A data URI, or None when the file cannot be read, is too large or
            does not start like a PNG, JPEG or WebP image.
    """
    try:
        if path.stat().st_size > _MAX_IMAGE_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    mime = next((mime for magic, mime in _MAGIC if data.startswith(magic)), None)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        mime = "image/webp"
    if mime is None:
        return None
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _clean(text: str) -> str:
    """Drop what XML cannot hold and what would reorder the text around it.

    Args:
        text (str): Any string.

    Returns:
        str: The string without those characters.
    """
    return _BIDI_CONTROLS.sub("", _XML_INVALID.sub("", text))


# #CRITICAL: security: these strings come from untrusted documents and end up in a
# file that a browser opens.
# #VERIFY: no markup is ever built from strings; tests feed hostile values through.
def _add(
    parent: ET.Element,
    tag: str,
    attributes: Mapping[str, str | float],
    text: str | None = None,
) -> ET.Element:
    """Append an SVG element. Every string from the DOM passes through here.

    Args:
        parent (ET.Element): Element to append to.
        tag (str): Element name.
        attributes (Mapping[str, str | float]): Attribute values; numbers are rounded.
        text (str | None): Text content.

    Returns:
        ET.Element: The new element.
    """
    node = ET.SubElement(parent, tag)
    for name, value in attributes.items():
        node.set(name, _clean(value) if isinstance(value, str) else f"{value:.6g}")
    if text is not None:
        node.text = _clean(text)
    return node


def _shorten(text: str, columns: int) -> str:
    """Put a text on one line of at most so many monospace columns.

    Args:
        text (str): Any text.
        columns (int): Room available; East Asian wide characters take two.

    Returns:
        str: The text with runs of white space turned into one space, ending in
            ``...`` when it was cut.
    """
    # A column holds at most one character, so a slice this long is always enough.
    line = " ".join(_clean(text[: 4 * columns]).split())
    used = 0
    for index, char in enumerate(line):
        used += 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
        if used > columns:
            return f"{line[: max(index - 3, 0)]}..."
    return line if len(text) <= 4 * columns else f"{line}..."


def _side(value: float | None) -> float | None:
    """Keep a page side that can be drawn.

    Args:
        value (float | None): Width or height from the DOM.

    Returns:
        float | None: The value, or None when it is missing, infinite or absurd.
    """
    return value if value is not None and _MIN_SIDE <= value <= _MAX_SIDE else None


def _canvas(page: PageDOM, least: float = 0.0) -> Canvas:
    """Size the drawing from the page, or from its boxes when the size is unknown.

    Args:
        page (PageDOM): The page.
        least (float): Smallest length of a side that the page does not give, so
            that there is room for an image.

    Returns:
        Canvas: An empty one when the page has no size and no box, and ``least`` is 0.
    """
    width, height = _side(page.width), _side(page.height)
    size_known = width is not None and height is not None
    if width is None or height is None:
        boxes = [e.bbox for e in page.elements if e.bbox is not None]
        if not boxes and not least:
            return Canvas(0.0, 0.0, 1.0, size_known=False)
        right = max((max(box.left, box.right) for box in boxes), default=least)
        bottom = max((max(box.top, box.bottom) for box in boxes), default=least)
        width = width or min(max(right, least, _MIN_SIDE), _MAX_SIDE)
        height = height or min(max(bottom, least, _MIN_SIDE), _MAX_SIDE)
    unit = max(width, height) / _UNITS_PER_LONG_SIDE
    return Canvas(width, height, unit, size_known=size_known)


def _placed_box(element: LayoutElement, canvas: Canvas) -> Rect | None:
    """Put an element's box inside the canvas, sides in order.

    Args:
        element (LayoutElement): The element.
        canvas (Canvas): The page's drawing area.

    Returns:
        Rect | None: The box, or None when the element has none.
    """
    box = element.bbox
    if box is None:
        return None
    left, right = sorted(min(max(x, 0), canvas.width) for x in (box.left, box.right))
    top, bottom = sorted(min(max(y, 0), canvas.height) for y in (box.top, box.bottom))
    return Rect(left, top, right, bottom)


def _items(page: PageDOM, facts: DocumentFacts, canvas: Canvas) -> list[Item]:
    """Prepare the elements of a page, in reading order.

    Args:
        page (PageDOM): The page.
        facts (DocumentFacts): Facts about the document.
        canvas (Canvas): The page's drawing area.

    Returns:
        list[Item]: One per element.
    """
    items: list[Item] = []
    for element in sorted(page.elements, key=lambda e: e.reading_order):
        notes: list[str] = []
        if element.continues_from is not None:
            notes.append(f"continues {_shorten(element.continues_from, _MAX_ID)}")
        notes += [
            f"continued by {_shorten(later, _MAX_ID)}"
            for later in facts.continued_by.get(element.element_id, ())[:3]
        ]
        if element.linked_to is not None:
            notes.append(f"for {_shorten(element.linked_to, _MAX_ID)}")
        items.append(Item(element, _placed_box(element, canvas), ", ".join(notes)))
    return items


def _tooltip(item: Item) -> str:
    """Everything about an element that does not fit on the page.

    Args:
        item (Item): The element.

    Returns:
        str: Lines shown when the pointer rests on the element.
    """
    element = item.element
    lines = [item.title, f"id: {element.element_id[:200]}", item.notes]
    facts: list[tuple[str, object]] = [
        ("source label", element.source_label),
        ("heading level", element.heading_level),
        ("heading path", " > ".join(element.heading_path[:8])),
        ("confidence", element.confidence),
        ("engine", element.ocr_engine_provenance),
        ("docling ref", element.docling_ref),
    ]
    if (box := element.bbox) is not None:
        # As the DOM has it: the drawing keeps boxes on the page.
        sides = (box.left, box.top, box.right, box.bottom)
        facts.append(("bbox", ", ".join(f"{side:.6g}" for side in sides)))
    if element.table is not None:
        size = f"{element.table.num_rows} x {element.table.num_cols}"
        facts.append(("table", size))
    if element.audio_fields is not None:
        audio = element.audio_fields
        facts.append(("speaker", audio.speaker_label or audio.speaker_id))
        times = (audio.start_ms, audio.end_ms)
        if times != (None, None):
            start, end = ("?" if time is None else time for time in times)
            facts.append(("ms", f"{start} to {end}"))
    lines += [
        f"{name}: {str(value)[:400]}"
        for name, value in facts
        if value is not None and value != ""
    ]
    text = element.text[:_MAX_TOOLTIP_TEXT]
    if len(element.text) > _MAX_TOOLTIP_TEXT:
        text += "..."
    return "\n".join([line for line in lines if line] + ["", text])


def _definitions(root: ET.Element, unit: float) -> None:
    """Define the hatching of furniture and the arrow heads.

    Args:
        root (ET.Element): The SVG.
        unit (float): Length unit of the page.
    """
    defs = _add(root, "defs", {})
    size = 6 * unit
    pattern = _add(
        defs,
        "pattern",
        {
            "id": "hatch",
            "width": size,
            "height": size,
            "patternUnits": "userSpaceOnUse",
            "patternTransform": "rotate(45)",
        },
    )
    _add(
        pattern,
        "line",
        {
            "x1": 0,
            "y1": 0,
            "x2": 0,
            "y2": size,
            "stroke": _PARASITIC_COLOUR,
            "stroke-width": unit,
            "stroke-opacity": 0.35,
        },
    )
    for name, colour in (("path-arrow", _PATH_COLOUR), ("link-arrow", _LINK_COLOUR)):
        marker = _add(
            defs,
            "marker",
            {
                "id": name,
                "viewBox": "0 0 10 10",
                "refX": 5,
                "refY": 5,
                "markerWidth": 9 * unit,
                "markerHeight": 9 * unit,
                "markerUnits": "userSpaceOnUse",
                "orient": "auto",
            },
        )
        _add(marker, "path", {"d": "M 0 2 L 10 5 L 0 8 z", "fill": colour})


def _draw_page(root: ET.Element, canvas: Canvas, image: str | None) -> None:
    """Draw the sheet and, behind everything else, the page image.

    Args:
        root (ET.Element): The SVG.
        canvas (Canvas): The page's drawing area.
        image (str | None): The page image as a data URI.
    """
    area: dict[str, str | float] = {
        "x": 0,
        "y": 0,
        "width": canvas.width,
        "height": canvas.height,
    }
    _add(root, "rect", {**area, "fill": "#ffffff"})
    if image is not None:
        # #ASSUME: data-integrity: the image shows exactly the page the boxes were
        # measured on. A deskewed or turned copy of the original will not line up.
        # #VERIFY: look at the overlay.
        # Without the page's size the image cannot be scaled to the boxes, so it
        # keeps its own shape.
        fit = "none" if canvas.size_known else "xMidYMid meet"
        _add(root, "image", {**area, "preserveAspectRatio": fit, "href": image})
    border: dict[str, str | float] = {
        "fill": "none",
        "stroke": "#9ca3af",
        "stroke-width": canvas.unit,
    }
    if not canvas.size_known:
        border["stroke-dasharray"] = f"{6 * canvas.unit:.6g}"
    _add(root, "rect", {**area, **border})


def _draw_boxes(root: ET.Element, items: Iterable[Item], unit: float) -> None:
    """Draw the boxes, large ones first so that small ones stay reachable.

    Args:
        root (ET.Element): The SVG.
        items (Iterable[Item]): Elements of the page.
        unit (float): Length unit of the page.
    """
    boxed = [(item, item.box) for item in items if item.box is not None]
    boxed.sort(key=lambda pair: pair[1].area, reverse=True)
    for item, box in boxed:
        group = _add(root, "g", {"class": "element"})
        _add(group, "title", {}, _tooltip(item))
        area: dict[str, str | float] = {
            "x": box.left,
            "y": box.top,
            "width": max(box.right - box.left, unit),
            "height": max(box.bottom - box.top, unit),
            "stroke": item.colour,
            "stroke-width": 1.2 * unit,
        }
        if item.parasitic:
            area["class"] = "parasitic"
            area["fill"] = "url(#hatch)"
            area["stroke-dasharray"] = f"{4 * unit:.6g} {3 * unit:.6g}"
        else:
            area["class"] = "body"
            area["fill"] = item.colour
            area["fill-opacity"] = 0.06
        _add(group, "rect", area)


def _badge_label(item: Item) -> str:
    """The words on the tag of a box.

    Args:
        item (Item): The element.

    Returns:
        str: Title and links on one short line.
    """
    label = f"{item.title} | {item.notes}" if item.notes else item.title
    return _shorten(label, 70)


def _between(start: Point, end: Point, aside: float = 0.0) -> Point:
    """The middle of a line, moved to one side of it.

    Args:
        start (Point): One end.
        end (Point): The other end.
        aside (float): How far to step to the side; the side depends on the direction.

    Returns:
        Point: The middle itself when the ends coincide or ``aside`` is 0.
    """
    x, y = (start[0] + end[0]) / 2, (start[1] + end[1]) / 2
    across, down = end[0] - start[0], end[1] - start[1]
    length = math.hypot(across, down)
    if not length:
        return x, y
    return x - down / length * aside, y + across / length * aside


def _segments(items: Sequence[Item], unit: float) -> list[Segment]:
    """Join the body elements in reading order, then the links on this page.

    Every line runs from the centre of a box to the centre of a box, so that what it
    says does not depend on where the tags found room.

    Args:
        items (Sequence[Item]): Elements of the page in reading order.
        unit (float): Length unit of the page.

    Returns:
        list[Segment]: The reading order first, then the links.
    """
    boxed = [(item, item.box) for item in items if item.box is not None]
    body = [box.center for item, box in boxed if not item.parasitic]
    segments = [
        Segment("path", start, _between(start, end), end)
        for start, end in pairwise(body)
    ]
    boxes = {item.element.element_id: box for item, box in boxed}
    for item, box in boxed:
        for target in (item.element.continues_from, item.element.linked_to):
            other = boxes.get(target or "")
            if other is not None:
                middle = _between(box.center, other.center, _BOW * unit)
                segments.append(Segment("link", box.center, middle, other.center))
    return segments


def _square(center: Point, side: float) -> Rect:
    """A square round a point.

    Args:
        center (Point): Its middle.
        side (float): Length of a side.

    Returns:
        Rect: The square.
    """
    x, y = center
    return Rect(x - side / 2, y - side / 2, x + side / 2, y + side / 2)


def _clamp(value: float, low: float, high: float) -> float:
    """Keep a value within bounds.

    Args:
        value (float): The value.
        low (float): Lower bound.
        high (float): Upper bound.

    Returns:
        float: The value, or the bound it passed.
    """
    return min(max(value, low), high)


def _is_against(badge: Rect, box: Rect) -> bool:
    """Tell whether a tag rests on an edge of its box.

    Args:
        badge (Rect): Where the tag is.
        box (Rect): The box it belongs to.

    Returns:
        bool: True when tag and box meet along an edge for at least half the length
            of the shorter of the two.
    """
    across = min(badge.right, box.right) - max(badge.left, box.left)
    down = min(badge.bottom, box.bottom) - max(badge.top, box.top)
    width = min(badge.right - badge.left, box.right - box.left)
    height = min(badge.bottom - badge.top, box.bottom - box.top)
    on_a_level_edge = down >= -_SLACK and across >= width / 2
    on_an_upright_edge = across >= -_SLACK and down >= height / 2
    return on_a_level_edge or on_an_upright_edge


def _needs_tie(badge: Rect, box: Rect, others: Sequence[Rect] | None) -> bool:
    """Tell whether a tag could be read as belonging to something else.

    Args:
        badge (Rect): Where the tag is.
        box (Rect): The box it belongs to.
        others (Sequence[Rect] | None): The other boxes of the page, or None when
            there are too many to compare.

    Returns:
        bool: False when at least half of the tag lies on its box, so that the dot of
            a tie would only cover the tag's words, and when the tag rests against
            its box without reaching over another one.
    """
    if 2 * box.overlap(badge) >= badge.area:
        return False
    if others is None or not _is_against(badge, box):
        return True
    return any(10 * other.overlap(badge) > badge.area for other in others)


def _other_boxes(boxes: Sequence[Rect], index: int) -> list[Rect] | None:
    """The boxes a tag could be mistaken for.

    Args:
        boxes (Sequence[Rect]): Every box of the page.
        index (int): Position of the tag's own box in them.

    Returns:
        list[Rect] | None: All the others, or None on a page too crowded to compare.
    """
    if len(boxes) > _MAX_PLACED:
        return None
    return [box for position, box in enumerate(boxes) if position != index]


def _tie(badge: Rect, box: Rect, inset: float) -> tuple[Point, Point]:
    """Work out the short line that ties a tag to its box.

    Args:
        badge (Rect): Where the tag is.
        box (Rect): The box it belongs to.
        inset (float): How far into the box the line reaches.

    Returns:
        tuple[Point, Point]: A start on the tag and an end just inside the box, at the
            place of the box nearest to the tag.
    """
    x, y = badge.center
    across = min(inset, (box.right - box.left) / 2)
    down = min(inset, (box.bottom - box.top) / 2)
    tip = (
        _clamp(x, box.left + across, box.right - across),
        _clamp(y, box.top + down, box.bottom - down),
    )
    start = (
        _clamp(tip[0], badge.left, badge.right),
        _clamp(tip[1], badge.top, badge.bottom),
    )
    return start, tip


def _best_place(
    candidates: Sequence[Rect],
    box: Rect,
    obstacles: Iterable[tuple[float, Sequence[Rect]]],
) -> Rect:
    """Pick the place where a tag covers least.

    Args:
        candidates (Sequence[Rect]): Places the tag could go.
        box (Rect): The box the tag belongs to.
        obstacles (Iterable[tuple[float, Sequence[Rect]]]): Rectangles to stay off,
            each group with the cost of a covered unit of area.

    Returns:
        Rect: The cheapest place; the first of them when several cost the same.
    """
    # Only what lies within reach of some candidate can tell them apart.
    lefts, tops, rights, bottoms = zip(*candidates, strict=True)
    reach = Rect(min(lefts), min(tops), max(rights), max(bottoms))
    near = [
        (weight, [rect for rect in rects if reach.overlap(rect)])
        for weight, rects in obstacles
    ]
    return min(
        candidates,
        # Covering its own box costs half of covering another's.
        key=lambda c: (
            sum(weight * sum(map(c.overlap, rects)) for weight, rects in near)
            - 0.5 * c.overlap(box)
        ),
    )


def _place_badges(
    items: Sequence[Item], canvas: Canvas, keep_clear: Iterable[Point]
) -> list[tuple[Item, Rect]]:
    """Find a place for the tag of every box, away from other tags, lines and boxes.

    Args:
        items (Sequence[Item]): Elements of the page in reading order.
        canvas (Canvas): The page's drawing area.
        keep_clear (Iterable[Point]): Corners and arrow heads of the lines.

    Returns:
        list[tuple[Item, Rect]]: Each element with a box, and where its tag goes.
    """
    boxed = [(item, item.box) for item in items if item.box is not None]
    crowded = len(boxed) > _MAX_PLACED
    others = [other for _, other in boxed]
    mark = _MARK * canvas.unit
    marks = [_square(point, mark) for point in keep_clear]
    placed: list[tuple[Item, Rect]] = []
    for index, (item, box) in enumerate(boxed):
        width = (len(_badge_label(item)) * _CHAR + 6) * canvas.unit
        height = _BADGE_HEIGHT * canvas.unit
        corners = (
            (box.left, box.top - height),
            (box.left - width, box.top),
            (box.right, box.top),
            (box.right - width, box.top - height),
            (box.left, box.bottom),
            (box.left, box.top),
        )
        candidates = [
            Rect(x, y, x + width, y + height)
            for x, y in (
                (
                    _clamp(cx, 0, max(canvas.width - width, 0)),
                    _clamp(cy, 0, max(canvas.height - height, 0)),
                )
                for cx, cy in corners
            )
        ]
        if crowded:
            placed.append((item, candidates[0]))
            continue
        badges = [badge for _, badge in placed]
        best = _best_place(candidates, box, ((10, badges), (6, marks), (1, others)))
        placed.append((item, best))
        if _needs_tie(best, box, _other_boxes(others, index)):
            marks.append(_square(_tie(best, box, _INSET * canvas.unit)[1], mark))
    return placed


def _draw_lines(root: ET.Element, segments: Iterable[Segment], unit: float) -> None:
    """Draw the lines of the reading order and of the links, under the tags.

    Args:
        root (ET.Element): The SVG.
        segments (Iterable[Segment]): The lines.
        unit (float): Length unit of the page.
    """
    for segment in segments:
        path = segment.kind == "path"
        attributes: dict[str, str | float] = {
            "class": segment.kind,
            "d": segment.outline,
            "fill": "none",
            "stroke": _PATH_COLOUR if path else _LINK_COLOUR,
            "stroke-width": (1.0 if path else 1.8) * unit,
            "stroke-opacity": 0.55 if path else 0.9,
        }
        if not path:
            attributes["stroke-dasharray"] = f"{5 * unit:.6g} {3 * unit:.6g}"
        _add(root, "path", attributes)


def _draw_heads(root: ET.Element, segments: Iterable[Segment], unit: float) -> None:
    """Put an arrow head on each line, above the tags so that none is hidden.

    Args:
        root (ET.Element): The SVG.
        segments (Iterable[Segment]): The lines.
        unit (float): Length unit of the page.
    """
    for segment in segments:
        # Boxes that share a centre, or nearly so, have no direction to show.
        if math.dist(segment.start, segment.end) >= _SHORTEST_HEADED * unit:
            attributes = {
                "class": f"{segment.kind}-head",
                "d": segment.outline,
                "fill": "none",
                "stroke": "none",
                "marker-mid": f"url(#{segment.kind}-arrow)",
            }
            _add(root, "path", attributes)


def _draw_ties(
    root: ET.Element, placed: Sequence[tuple[Item, Rect]], unit: float
) -> None:
    """Tie every tag that could be read as another box's to its own, above all.

    Args:
        root (ET.Element): The SVG.
        placed (Sequence[tuple[Item, Rect]]): Elements and where their tags are.
        unit (float): Length unit of the page.
    """
    boxed = [(item, badge, item.box) for item, badge in placed if item.box]
    boxes = [box for _, _, box in boxed]
    for index, (item, badge, box) in enumerate(boxed):
        if not _needs_tie(badge, box, _other_boxes(boxes, index)):
            continue
        (x1, y1), (x2, y2) = _tie(badge, box, _INSET * unit)
        group = _add(root, "g", {"class": "tie"})
        line: dict[str, str | float] = {"x1": x1, "y1": y1, "x2": x2, "y2": y2}
        line |= {"stroke": item.colour, "stroke-width": 1.2 * unit}
        _add(group, "line", line)
        dot: dict[str, str | float] = {"cx": x2, "cy": y2, "r": 2 * unit}
        dot |= {"fill": item.colour, "stroke": "#ffffff", "stroke-width": 0.6 * unit}
        _add(group, "circle", dot)


def _draw_badges(
    root: ET.Element, placed: Sequence[tuple[Item, Rect]], unit: float
) -> None:
    """Draw the tags: white on colour for text, outlined for furniture.

    Args:
        root (ET.Element): The SVG.
        placed (Sequence[tuple[Item, Rect]]): Elements and where their tags go.
        unit (float): Length unit of the page.
    """
    for item, badge in placed:
        group = _add(root, "g", {"class": "badge"})
        _add(group, "title", {}, _tooltip(item))
        _add(
            group,
            "rect",
            {
                "x": badge.left,
                "y": badge.top,
                "width": badge.right - badge.left,
                "height": badge.bottom - badge.top,
                "rx": 2 * unit,
                "fill": "#ffffff" if item.parasitic else item.colour,
                "stroke": item.colour,
                "stroke-width": 0.8 * unit,
            },
        )
        _add(
            group,
            "text",
            {
                "x": badge.left + 3 * unit,
                "y": badge.top + 9 * unit,
                "font-size": _FONT * unit,
                "fill": item.colour if item.parasitic else "#ffffff",
            },
            _badge_label(item),
        )


def _header_lines(
    page: PageDOM, items: Sequence[Item], facts: DocumentFacts
) -> list[str]:
    """Summarize a page above the list of its elements.

    Args:
        page (PageDOM): The page.
        items (Sequence[Item]): Its elements.
        facts (DocumentFacts): Facts about the document.

    Returns:
        list[str]: Lines of text.
    """
    order = page.reading_order_confidence
    confidence = "not measured" if order is None else f"{order:.2f}"
    size = (
        f"{page.width:.6g} x {page.height:.6g} pt"
        if page.width is not None and page.height is not None
        else "size unknown"
    )
    total = f"{facts.page_total} in the DOM"
    lines = [
        f"Page {page.page_number} ({total}), status {page.status.value}",
        f"{size}, reading order confidence {confidence}",
        (
            f"{len(items)} elements, {sum(i.parasitic for i in items)} parasitic, "
            f"{sum(i.box is None for i in items)} without a box"
        ),
    ]
    warnings = [
        warning
        for warning in facts.warnings
        if warning.page_number in {None, page.page_number}
    ]
    for warning in warnings[:_MAX_WARNINGS]:
        message = _shorten(warning.message, 3 * _PANEL_COLUMNS)
        lines += wrap(
            f"! {warning.code.value}: {message}",
            _PANEL_COLUMNS,
            subsequent_indent="  ",
        )
    if len(warnings) > _MAX_WARNINGS:
        lines.append(f"! {len(warnings) - _MAX_WARNINGS} more warnings")
    if any(item.box is not None for item in items):
        lines += [
            "grey, hatched, dashed: parasitic",
            "orange arrows: reading order of the other elements, box to box",
            "purple arrows: linked_to or continues_from on this page",
            "short line with a dot: the box a tag belongs to",
        ]
    return lines


def _draw_panel(
    root: ET.Element,
    header: Sequence[str],
    items: Sequence[Item],
    canvas: Canvas,
) -> float:
    """List the elements in reading order beside the page.

    Args:
        root (ET.Element): The SVG.
        header (Sequence[str]): Lines above the list.
        items (Sequence[Item]): Elements in reading order.
        canvas (Canvas): The page's drawing area.

    Returns:
        float: Height the list takes.
    """
    unit = canvas.unit
    left = canvas.width + 12 * unit
    y = 4 * unit

    def line(parent: ET.Element, text: str, colour: str, indent: int = 0) -> None:
        """Write the next line of the list.

        Args:
            parent (ET.Element): Element to append to.
            text (str): The words; cut to the width of the list.
            colour (str): Their colour.
            indent (int): Columns left free before them.
        """
        nonlocal y
        y += _LINE * unit
        place = {
            "x": left + indent * _CHAR * unit,
            "y": y,
            "font-size": _FONT * unit,
            "fill": colour,
        }
        _add(parent, "text", place, _shorten(text, _PANEL_COLUMNS - indent))

    for text in header:
        line(root, text, _INK, len(text) - len(text.lstrip()))
    for item in items:
        y += 4 * unit
        group = _add(root, "g", {"class": "row"})
        _add(group, "title", {}, _tooltip(item))
        element = item.element
        missing = "(no box)" if item.box is None else ""
        facts = [item.title, missing, _shorten(element.element_id, _MAX_ID)]
        line(group, "  ".join(filter(None, facts)), item.colour)
        for note in wrap(item.notes, _PANEL_COLUMNS - 4):
            line(group, note, item.colour, 4)
        line(group, element.text, "#4b5563", 4)
    return y + 8 * unit


def render_page(page: PageDOM, facts: DocumentFacts, image: str | None = None) -> str:
    """Draw one page.

    Args:
        page (PageDOM): The page.
        facts (DocumentFacts): Facts about the document.
        image (str | None): The page image as a data URI.

    Returns:
        str: The SVG document.
    """
    canvas = _canvas(page, 0.0 if image is None else _DEFAULT_SIDE)
    items = _items(page, facts, canvas)
    unit = canvas.unit
    root = ET.Element(
        "svg", {"xmlns": "http://www.w3.org/2000/svg", "font-family": "monospace"}
    )
    _definitions(root, unit)
    background = _add(root, "rect", {"x": 0, "y": 0, "fill": "#f3f4f6"})
    if canvas.width:
        _draw_page(root, canvas, image)
        _draw_boxes(root, items, unit)
        segments = _segments(items, unit)
        points = [p for s in segments for p in (s.start, s.middle, s.end)]
        placed = _place_badges(items, canvas, dict.fromkeys(points))
        _draw_lines(root, segments, unit)
        _draw_badges(root, placed, unit)
        _draw_ties(root, placed, unit)
        _draw_heads(root, segments, unit)
    listed = _draw_panel(root, _header_lines(page, items, facts), items, canvas)
    width = canvas.width + (_PANEL_WIDTH + 24) * unit
    height = max(canvas.height, listed)
    background.set("width", f"{width:.6g}")
    background.set("height", f"{height:.6g}")
    root.set("viewBox", f"0 0 {width:.6g} {height:.6g}")
    root.set("width", f"{width / unit * _PIXELS_PER_UNIT:.0f}")
    root.set("height", f"{height / unit * _PIXELS_PER_UNIT:.0f}")
    return ET.tostring(root, encoding="unicode") + "\n"


def _page_images(dom: DoclingDOM, directory: Path) -> dict[int, Path]:
    """Find the page images of a document and say how many pages have none.

    Args:
        dom (DoclingDOM): The document.
        directory (Path): Directory holding the images.

    Returns:
        dict[int, Path]: Image per page number.

    Raises:
        ResourceNotFoundError: If the directory cannot be read.
    """
    numbers = [page.page_number for page in dom.pages]
    images = find_page_images(directory, dom.document_id, numbers)
    if missing := len(numbers) - len(images):
        logger.warning("page_images_missing", missing=missing, pages=len(numbers))
    return images


def render_overlay(
    dom_path: Path, out_dir: Path, images_dir: Path | None = None
) -> list[Path]:
    """Write ``page_NNNN.svg`` for every page of a DoclingDOM.json.

    Args:
        dom_path (Path): The DoclingDOM.json.
        out_dir (Path): Directory for the SVG files, created when missing. Files of
            the same names are overwritten; others are left alone.
        images_dir (Path | None): Directory of page images to draw behind the boxes.

    Returns:
        list[Path]: The files written, in page order.

    Raises:
        ResourceNotFoundError: If the DOM or the image directory cannot be read.
        ValidationError: If the file is not a usable DoclingDOM.
        ConfigurationError: If the output cannot be written.
    """
    dom = load_dom(dom_path)
    if not dom.pages:
        # Status and codes are the models' own words; messages are not logged.
        logger.warning(
            "dom_has_no_pages",
            processing_status=dom.processing_status.value,
            warning_codes=sorted({warning.code.value for warning in dom.warnings}),
        )
    images = {} if images_dir is None else _page_images(dom, images_dir)
    continued_by: defaultdict[str, list[str]] = defaultdict(list)
    for page in dom.pages:
        for element in page.elements:
            if element.continues_from is not None:
                continued_by[element.continues_from].append(element.element_id)
    facts = DocumentFacts(len(dom.pages), continued_by, dom.warnings)
    written: list[Path] = []
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        for page in sorted(dom.pages, key=lambda p: p.page_number):
            path = images.get(page.page_number)
            image = None if path is None else _data_uri(path)
            if path is not None and image is None:
                logger.warning("page_image_skipped", page_number=page.page_number)
            target = out_dir / f"page_{page.page_number:04d}.svg"
            target.write_text(render_page(page, facts, image), encoding="utf-8")
            written.append(target)
    except OSError as exc:
        msg = f"The overlay cannot be written: {exc.strerror}"
        raise ConfigurationError(msg, details={"directory": str(out_dir)}) from exc
    return written


def main(argv: Sequence[str] | None = None) -> int:
    """Run the tool from the command line.

    Args:
        argv (Sequence[str] | None): Arguments, by default those of the process.

    Returns:
        int: 0 when the overlay was written, 1 when it could not be.
    """
    parser = argparse.ArgumentParser(
        description="Draw one SVG per page of a DoclingDOM.json."
    )
    parser.add_argument("dom", type=Path, help="DoclingDOM.json to draw")
    parser.add_argument("--out", type=Path, required=True, help="output directory")
    parser.add_argument(
        "--images", type=Path, help="directory of page_0000.png and so on"
    )
    options = vars(parser.parse_args(argv))
    dom, out = cast("Path", options["dom"]), cast("Path", options["out"])
    images = cast("Path | None", options["images"])
    setup_logging()
    try:
        written = render_overlay(dom, out, images)
    except ProjectBaseError as exc:
        logger.error("overlay_failed", reason=exc.message, **exc.details)
        return 1
    logger.info("overlay_written", pages=len(written), directory=str(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
