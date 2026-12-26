"""Reads docling's JSON into Unify's working model.

``json_content`` is a serialized ``DoclingDocument``: flat lists of items that point at
each other with ``$ref``, where the reading order is a walk of ``body``. A value of an
unexpected type counts as absent, so a change in a newer server costs at most one item
and never the document.

Text is kept unless it is blank. Items the walk cannot reach are added at the end, and
hidden layers are passed on with their layer name for the assembler to flag. Positions
are turned into PDF points, or left out where the source format has no such unit.

Everything here comes from a remote service, so each pass is iterative and linear: a
cycle, a dangling pointer or a very deep tree must not stop the document.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections import defaultdict
from dataclasses import replace
from itertools import accumulate, islice
from typing import TYPE_CHECKING, Final, NamedTuple, cast

from foundry_unify.contracts.docling import JoinedResponse
from foundry_unify.contracts.output import (
    PageStatus,
    ProcessingWarning,
    TableCell,
    WarningCode,
)
from foundry_unify.contracts.values import text_or_none, valid_unicode
from foundry_unify.processing.parsed import (
    Box,
    ParsedDocument,
    ParsedElement,
    ParsedPage,
)
from foundry_unify.processing.tables import build_table, render_table

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence

    from foundry_unify.contracts.docling import (
        ConversionIssue,
        ConvertResponse,
        PageScores,
    )
    from foundry_unify.contracts.output import TableStructure

JsonObject = dict[str, object]

_TABLE_LABELS = frozenset({"table", "document_index"})
_PICTURE_LABELS = frozenset({"picture", "chart"})
_HEADING_LABELS = frozenset({"title", "section_header"})
# Sources where the first inline group below an empty heading holds its own words.
_OWN_WORDS_BELOW: Final = (
    "markdown",
    "wordprocessingml",
    "msword",
    "presentationml",
    "opendocument",
)
_HTML_TYPES: Final = frozenset({"text/html", "application/xhtml+xml"})
_MARKDOWN_SUFFIXES: Final = (".md", ".markdown")
_CHECKBOX_MARKS: Final = {"checkbox_selected": "[x]", "checkbox_unselected": "[ ]"}
_COMPONENTS = frozenset(
    {"document_backend", "model", "doc_assembler", "user_input", "pipeline"}
)

_MAX_PAGE_NUMBER = 1_000_000
_MAX_PLACEHOLDER_PAGES = 5_000
_MAX_HEADING_LEVEL = 100  # docling's own upper bound
_HYPHEN_SHIFT = 2  # the space and the hyphen that docling removes at a join
_EMU_PER_POINT: Final = 12_700  # English Metric Units, PowerPoint's unit

_STATUS_RANK: Final = {PageStatus.FAILED: 0, PageStatus.BLANK: 1, PageStatus.OK: 2}


def parse_conversion(
    response: ConvertResponse, *, page_number: int | None = None
) -> ParsedDocument:
    """Turn one docling-serve response into pages of elements.

    Args:
        response (ConvertResponse): The validated response.
        page_number (int | None): Set when the input was an image of a single page.
            docling calls that page 1; it is renumbered to this.

    Returns:
        ParsedDocument: Pages in ascending order. A conversion that produced nothing
            has no pages, or one failed page when ``page_number`` is set.
    """
    content = response.document.json_content
    if response.status == "failure" or content is None:
        return _failed_conversion(response.errors, page_number)
    continuations = (
        response.continuations if isinstance(response, JoinedResponse) else {}
    )
    reader = _DocumentReader(content, page_number, continuations)
    reader.read()
    # Settled first: a page that only an error mentions is added on the way.
    warnings = [*_settle_pages(reader, response), *reader.warnings()]
    return ParsedDocument(reader.sorted_pages(), warnings)


def merge_documents(
    parts: Sequence[ParsedDocument], *, page_total: int | None
) -> ParsedDocument:
    """Combine several conversions of one document.

    A later part replaces an earlier one page by page, unless its version of the page
    is worse: a failed page never replaces a converted one, and a page without readable
    text never replaces one that has some. A replacement takes the unit of the page it
    replaces, and is reported when it has much less text.

    Args:
        parts (Sequence[ParsedDocument]): Conversions, the most trusted last.
        page_total (int | None): Number of pages the upstream metadata reports.

    Returns:
        ParsedDocument: One entry per page, in ascending order. Pages that
            ``page_total`` promises and no part has are added as failed.
    """
    pages: dict[int, ParsedPage] = {}
    sources: dict[int, int] = {}  # which part each page was taken from
    reduced: list[ProcessingWarning] = []
    for index, part in enumerate(parts):
        for page in part.pages:
            number = page.page_number
            current = pages.get(number)
            if current is None:
                pages[number], sources[number] = page, index
            elif _rank(page) >= _rank(current):
                if 2 * readable_length(page) < readable_length(current):
                    message = (
                        f"Page {number} was taken from its page image, which has less "
                        "than half the text of the original file"
                    )
                    code = WarningCode.PAGE_TEXT_REDUCED
                    reduced.append(_warning(code, message, number))
                pages[number], sources[number] = _in_unit_of(page, current), index
    warnings = [*_merged_warnings(parts, pages, sources), *reduced]
    if page_total is not None:
        warnings += _reconcile_page_total(pages, page_total)
    return ParsedDocument([pages[number] for number in sorted(pages)], warnings)


def combine_pages(
    preferred: ParsedDocument,
    other: ParsedDocument,
    replaces: Callable[[ParsedPage, ParsedPage], bool],
) -> tuple[ParsedDocument, list[int]]:
    """Take each page from one conversion unless the other's version is picked.

    Unlike :func:`merge_documents`, the two are conversions of the same files by
    different pipelines, and the caller says which version of a page is better.

    Args:
        preferred (ParsedDocument): Conversion whose pages are used by default.
        other (ParsedDocument): The second conversion.
        replaces (Callable[[ParsedPage, ParsedPage], bool]): Given the other's page
            and the preferred one, tells whether to take the other's.

    Returns:
        tuple[ParsedDocument, list[int]]: The pages in ascending order with the
            warnings that belong to them, and the numbers of the converted pages that
            came from ``other``.
    """
    pages = {page.page_number: page for page in preferred.pages}
    sources = dict.fromkeys(pages, 0)
    for page in other.pages:
        number = page.page_number
        if number not in pages or replaces(page, pages[number]):
            pages[number], sources[number] = page, 1
    warnings: dict[tuple[WarningCode, int | None, str], ProcessingWarning] = {}
    for index, part in enumerate((preferred, other)):
        for warning in part.warnings:
            number = warning.page_number
            if number is None or sources.get(number, index) == index:
                key = (warning.code, number, warning.message)
                warnings.setdefault(key, warning)
    taken = sorted(
        number
        for number, index in sources.items()
        if index and pages[number].status is not PageStatus.FAILED
    )
    combined = [pages[number] for number in sorted(pages)]
    return ParsedDocument(combined, list(warnings.values())), taken


def readable_length(page: ParsedPage) -> int:
    """Count the characters of a page that are part of what the document says.

    A table counts by its cells: the bars and rules of its Markdown are not text.

    Args:
        page (ParsedPage): The page.

    Returns:
        int: Characters other than white space in elements that are not parasitic.
    """
    total = 0
    for element in page.elements:
        if not element.is_parasitic:
            cells = element.table.cells if element.table else []
            text = " ".join(cell.text for cell in cells).strip() or element.text
            total += len("".join(text.split()))
    return total


def _rank(page: ParsedPage) -> tuple[int, int]:
    """Order two conversions of a page by what they offer a reader.

    A page with only furniture and elements without text, such as a lone page number
    or picture, offers no more than a blank one. It still ranks just above a blank
    page, so that its elements are not lost to one.

    Args:
        page (ParsedPage): One conversion of the page.

    Returns:
        tuple[int, int]: Larger is better.
    """
    status = _STATUS_RANK[page.status]
    if page.status is PageStatus.OK and not readable_length(page):
        return _STATUS_RANK[PageStatus.BLANK], status
    return status, status


def _in_unit_of(page: ParsedPage, earlier: ParsedPage) -> ParsedPage:
    """Measure a replacing page in the unit of the page it replaces.

    docling turns an image into points with the resolution stored in the file, and
    takes 72 dpi without one, so an untagged page image is measured in pixels. The
    original file knows the real size of the page.

    Args:
        page (ParsedPage): The page that replaces.
        earlier (ParsedPage): The page it replaces.

    Returns:
        ParsedPage: The page, scaled so that the longer sides of both agree.
    """
    if page.width is None or page.height is None:
        return page
    if earlier.width is None or earlier.height is None:
        return page
    # #ASSUME: data-integrity: the image shows the whole page, perhaps turned or
    # slightly enlarged by deskewing, so one factor taken from the longer sides fits.
    # #VERIFY: check with Prepare-Doc that corrected images are never cropped.
    factor = max(earlier.width, earlier.height) / max(page.width, page.height)
    return replace(
        page,
        width=page.width * factor,
        height=page.height * factor,
        elements=[
            replace(element, box=Box(*[edge * factor for edge in element.box]))
            if element.box
            else element
            for element in page.elements
        ],
    )


def _merged_warnings(
    parts: Sequence[ParsedDocument],
    pages: dict[int, ParsedPage],
    sources: dict[int, int],
) -> list[ProcessingWarning]:
    """Keep the parts' warnings that are still true of the merged document.

    A lost page is reported once, and only if still lost. Doubtful reading order is
    reported only for the version of a page that was kept.

    Args:
        parts (Sequence[ParsedDocument]): Conversions, the most trusted last.
        pages (dict[int, ParsedPage]): The pages chosen from them.
        sources (dict[int, int]): Index of the part each page was taken from.

    Returns:
        list[ProcessingWarning]: The warnings that still hold.
    """
    settled: set[int | None] = {
        number for number, page in pages.items() if page.status is not PageStatus.FAILED
    }
    warnings: list[ProcessingWarning] = []
    for index, part in enumerate(parts):
        for warning in part.warnings:
            if warning.code is WarningCode.PAGE_FAILED:
                if warning.page_number in settled:
                    continue
                settled.add(warning.page_number)
            elif (
                warning.code is WarningCode.READING_ORDER_UNRELIABLE
                and sources.get(warning.page_number or 0) != index
            ):
                continue
            warnings.append(warning)
    return warnings


def _reconcile_page_total(
    pages: dict[int, ParsedPage], page_total: int
) -> list[ProcessingWarning]:
    """Add the pages nobody converted, and report a total that cannot be right.

    Args:
        pages (dict[int, ParsedPage]): Pages by number; missing ones are added.
        page_total (int): Number of pages the upstream metadata reports.

    Returns:
        list[ProcessingWarning]: What was added or did not match.
    """
    warnings: list[ProcessingWarning] = []
    highest = max(pages, default=0)
    if highest > page_total:
        message = f"Metadata reports {page_total} pages, but page {highest} exists"
        warnings.append(_warning(WarningCode.PAGE_COUNT_MISMATCH, message))
    # #CRITICAL: security: page_total is upstream input and may be absurdly large.
    # #VERIFY: stop at a fixed number of placeholders instead of building the range.
    absent = (number for number in range(1, page_total + 1) if number not in pages)
    missing = list(islice(absent, _MAX_PLACEHOLDER_PAGES + 1))
    if len(missing) > _MAX_PLACEHOLDER_PAGES:
        message = (
            f"Metadata reports {page_total} pages; only the first "
            f"{_MAX_PLACEHOLDER_PAGES} missing ones are listed"
        )
        warnings.append(_warning(WarningCode.PAGE_COUNT_MISMATCH, message))
        missing.pop()
    for number in missing:
        pages[number] = ParsedPage(number, status=PageStatus.FAILED)
        message = f"Page {number} is missing from the conversion"
        warnings.append(_warning(WarningCode.PAGE_FAILED, message, number))
    return warnings


def _warning(
    code: WarningCode, message: str, page_number: int | None = None
) -> ProcessingWarning:
    return ProcessingWarning(code=code, message=message, page_number=page_number)


def _columns_warning(page_number: int) -> ProcessingWarning:
    message = (
        f"Text recovered from a table region on page {page_number} stands in "
        "side-by-side columns; its reading order may be wrong"
    )
    return _warning(WarningCode.READING_ORDER_UNRELIABLE, message, page_number)


def _origin(issues: Iterable[ConversionIssue]) -> str:
    """Name the docling components behind some errors.

    docling's own messages may quote paths, URLs or document text, so only component
    names from its fixed vocabulary are repeated.

    Args:
        issues (Iterable[ConversionIssue]): Errors from the response.

    Returns:
        str: A suffix such as `` (pipeline)``, or an empty string.
    """
    found = {issue.component_type or "" for issue in issues} & _COMPONENTS
    return f" ({', '.join(sorted(found))})" if found else ""


def _failed_conversion(
    issues: Sequence[ConversionIssue], page_number: int | None
) -> ParsedDocument:
    message = f"docling-serve could not convert the file{_origin(issues)}"
    warnings = [_warning(WarningCode.CONVERSION_ERROR, message, page_number)]
    if page_number is None:
        return ParsedDocument(warnings=warnings)
    page = ParsedPage(page_number, status=PageStatus.FAILED)
    warnings.append(_page_failed(page_number, issues))
    return ParsedDocument([page], warnings)


def _page_failed(
    page_number: int, issues: Iterable[ConversionIssue]
) -> ProcessingWarning:
    message = f"Page {page_number} could not be converted{_origin(issues)}"
    return _warning(WarningCode.PAGE_FAILED, message, page_number)


def _settle_pages(
    reader: _DocumentReader, response: ConvertResponse
) -> list[ProcessingWarning]:
    """Give every page its status and scores, once all elements are placed.

    docling lists lost pages next to good ones, may name them in no error at all, and
    still grades the document as excellent. A blank page gets a layout score of 0.0,
    the mean of no elements, which says nothing about the layout and is dropped.

    Args:
        reader (_DocumentReader): The reader, after :meth:`_DocumentReader.read`.
        response (ConvertResponse): The response it read.

    Returns:
        list[ProcessingWarning]: One warning per failed page, and one for all errors
            that name no page.
    """
    issues, general = _issues_by_page(reader, response.errors)
    measured = _scores_by_page(reader, response)
    warnings: list[ProcessingWarning] = []
    if general:
        message = f"docling-serve reported a problem{_origin(general)}"
        warnings.append(
            _warning(WarningCode.CONVERSION_ERROR, message, reader.page_number)
        )
    for page in reader.sorted_pages():
        number = page.page_number
        scores = measured.get(number)
        if not page.elements:
            # A lost page has no scores, or a size of zero.
            unread = response.status != "success" and (
                scores is None or page.width is None
            )
            if unread or number in issues:
                page.status = PageStatus.FAILED
                warnings.append(_page_failed(number, issues.get(number, [])))
                continue
            page.status = PageStatus.BLANK
        elif number in issues:
            message = f"Page {number} may be incomplete{_origin(issues[number])}"
            warnings.append(_warning(WarningCode.CONVERSION_ERROR, message, number))
        if scores is not None:
            if page.elements:
                page.layout_confidence = _score(scores.layout_score)
            page.ocr_confidence = _score(scores.ocr_score)
            page.parse_confidence = _score(scores.parse_score)
    return warnings


def _issues_by_page(
    reader: _DocumentReader, errors: Iterable[ConversionIssue]
) -> tuple[dict[int, list[ConversionIssue]], list[ConversionIssue]]:
    """Sort errors by the page they name, creating pages only an error mentions.

    Args:
        reader (_DocumentReader): The reader.
        errors (Iterable[ConversionIssue]): Errors from the response.

    Returns:
        tuple[dict[int, list[ConversionIssue]], list[ConversionIssue]]: Errors by
            page number, and errors that name no page.
    """
    by_page: defaultdict[int, list[ConversionIssue]] = defaultdict(list)
    general: list[ConversionIssue] = []
    for issue in errors:
        source = _page_number(issue.page_no)
        if source is None:
            general.append(issue)
        else:
            by_page[reader.page_for(source).page_number].append(issue)
    return dict(by_page), general


def _scores_by_page(
    reader: _DocumentReader, response: ConvertResponse
) -> dict[int, PageScores]:
    measured: dict[int, PageScores] = {}
    if response.confidence is not None:
        for key, scores in response.confidence.pages.items():
            source = _page_number(key)
            if source is not None:
                measured.setdefault(reader.renumbered(source), scores)
    return measured


def _score(value: float | None) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return min(max(value, 0.0), 1.0)


def _object(value: object) -> JsonObject:
    return cast("JsonObject", value) if isinstance(value, dict) else {}


def _list(value: object) -> list[object]:
    return cast("list[object]", value) if isinstance(value, list) else []


def _string(value: object) -> str:
    """Read a string, taking anything else and blank strings as empty.

    JSON may escape half of a surrogate pair. It cannot be written as UTF-8 and would
    fail the finished document, so it is replaced.

    Args:
        value (object): The raw JSON value.

    Returns:
        str: The text.
    """
    return text_or_none(value) or ""


def _target(link: object) -> str:
    return _string(_object(link).get("$ref"))


def _natural(value: object) -> int:
    """Read a count or an index, taking anything unusable as 0.

    Args:
        value (object): The raw JSON value.

    Returns:
        int: The value when it is a positive integer, otherwise 0.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(value, 0)


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _page_number(value: object) -> int | None:
    """Read a page number, which docling writes as an integer or as an object key.

    Args:
        value (object): The raw JSON value or key.

    Returns:
        int | None: The number, or None when it cannot be a page of a document.
    """
    if isinstance(value, str) and value.isdecimal() and len(value) < 10:
        value = int(value)
    number = _natural(value)
    return number if 0 < number <= _MAX_PAGE_NUMBER else None


class _Size(NamedTuple):
    width: float
    height: float


def _is_presentation(mimetype: str) -> bool:
    """Tell whether the source is a slide deck, whose notes the speaker wrote.

    Args:
        mimetype (str): Media type of the source file, or an empty string.

    Returns:
        bool: True for PowerPoint and OpenDocument presentations. Keynote is left
            out: docling files reviewer comments there with the speaker's notes.
    """
    # "presentation" is missing from the type of .ppt files.
    return any(part in mimetype for part in ("presentation", "powerpoint"))


def _units_per_point(mimetype: str) -> int | None:
    """Tell how many of docling's page units make a PDF point, by the source format.

    docling gives PDF and image pages in points already, slides in EMU, and
    spreadsheets as a count of columns and rows.

    Args:
        mimetype (str): Media type of the source file, or an empty string.

    Returns:
        int | None: The divisor, or None when the unit has no size in points.
    """
    if "spreadsheet" in mimetype or mimetype == "application/vnd.ms-excel":
        return None
    slides = "presentationml" in mimetype or mimetype.endswith("ms-powerpoint")
    return _EMU_PER_POINT if slides else 1


def _page_size(raw: object, units: int | None) -> _Size | None:
    size = _object(_object(raw).get("size"))
    width, height = _finite(size.get("width")), _finite(size.get("height"))
    if units is None or width is None or height is None or width <= 0 or height <= 0:
        return None
    return _Size(width / units, height / units)


def _to_box(raw: object, size: _Size | None, units: int | None) -> Box | None:
    """Convert a docling box to top-left origin points inside the page.

    docling mixes two origins in one document, so each box says which one it uses.

    Args:
        raw (object): docling's ``bbox`` value.
        size (_Size | None): Size of the page in points.
        units (int | None): docling's page units per point; None gives no box.

    Returns:
        Box | None: The box, or None when it is unusable. That includes boxes without
            an area, which docling's VLM pipeline writes when it has no position.
    """
    bbox = _object(raw)
    left, right = _finite(bbox.get("l")), _finite(bbox.get("r"))
    top, bottom = _finite(bbox.get("t")), _finite(bbox.get("b"))
    origin = bbox.get("coord_origin")
    if left is None or right is None or top is None or bottom is None:
        return None
    if size is None or units is None:
        return None
    left, right = left / units, right / units
    top, bottom = top / units, bottom / units
    if origin == "BOTTOMLEFT":
        top, bottom = size.height - top, size.height - bottom
    elif origin != "TOPLEFT":
        return None
    left, right = sorted(min(max(x, 0.0), size.width) for x in (left, right))
    top, bottom = sorted(min(max(y, 0.0), size.height) for y in (top, bottom))
    return Box(left, top, right, bottom) if left < right and top < bottom else None


def _in_columns(boxes: Sequence[Box]) -> bool:
    """Tell whether boxes stand in two columns next to each other.

    Args:
        boxes (Sequence[Box]): Boxes on one page.

    Returns:
        bool: True when a vertical line has two or more boxes wholly on each side, at
            overlapping heights.
    """
    by_right = sorted(boxes, key=lambda box: box.right)
    rights = [box.right for box in by_right]
    tops = list(accumulate((box.top for box in by_right), min))
    bottoms = list(accumulate((box.bottom for box in by_right), max))
    # Every left edge, from the rightmost, is tried as the line.
    top, bottom = math.inf, -math.inf
    by_left = sorted(boxes, key=lambda box: box.left, reverse=True)
    for count, box in enumerate(by_left, 1):
        top, bottom = min(top, box.top), max(bottom, box.bottom)
        left = bisect_right(rights, box.left)
        if (
            min(count, left) >= 2
            and tops[left - 1] < bottom
            and top < bottoms[left - 1]
        ):
            return True
    return False


def _union(boxes: Sequence[Box]) -> Box | None:
    if not boxes:
        return None
    return Box(
        min(box.left for box in boxes),
        min(box.top for box in boxes),
        max(box.right for box in boxes),
        max(box.bottom for box in boxes),
    )


class _Position(NamedTuple):
    """Where part of an item is: a page, a box on it, and the characters it holds."""

    page_number: int
    box: Box | None
    start: int
    end: int


def _split_by_page(text: str, positions: Sequence[_Position]) -> dict[int, str]:
    """Divide the text of an item that docling joined across pages.

    docling computes each character range as if the parts were joined by a space, and
    keeps the ranges when it then joins a word that a hyphen split. That word stays on
    the page where it starts. With ranges that do not line up otherwise, a word could
    be cut in half, so all text stays on the first page.

    Args:
        text (str): Text of the whole item.
        positions (Sequence[_Position]): At least one position, in text order.

    Returns:
        dict[int, str]: Text by page number, in order of appearance.
    """
    unsplit = {positions[0].page_number: text}
    if (
        len({position.page_number for position in positions}) == 1
        or positions[0].start != 0
        or positions[0].end >= positions[1].start
        or positions[-1].end < len(text)
        or any(position.start >= position.end for position in positions)
    ):
        return unsplit
    starts = [0]
    joined_at = 0  # where the part before was joined on
    # Where each later part ends: before the space of the next join, or with the text.
    limits = [position.start - 1 for position in positions[2:]] + [len(text)]
    for position, limit in zip(positions[1:], limits, strict=True):
        # docling removes the space, and often the hyphen, of a split word.
        shift = max(position.end - limit, 0)
        start = position.start - shift
        if shift > _HYPHEN_SHIFT or not joined_at < start < len(text):
            return unsplit
        joined_at = start
        if shift:
            start = next(
                (i + 1 for i in range(start, len(text)) if text[i].isspace()),
                len(text),
            )
        elif not text[start - 1].isspace():
            return unsplit
        starts.append(start)
    parts: defaultdict[int, list[str]] = defaultdict(list)
    ends = [*starts[1:], len(text)]
    for position, start, end in zip(positions, starts, ends, strict=True):
        parts[position.page_number].append(text[start:end])
    joined = {number: "".join(part).strip() for number, part in parts.items()}
    return {number: part for number, part in joined.items() if part}


class _Node(NamedTuple):
    """An item of the document tree: its JSON pointer and its raw fields."""

    ref: str
    data: JsonObject

    @property
    def label(self) -> str:
        return _string(self.data.get("label"))

    @property
    def layer(self) -> str:
        return _string(self.data.get("content_layer")) or "body"

    @property
    def is_floating(self) -> bool:
        """Whether the item means something without text of its own."""
        return self.label in _TABLE_LABELS or self.label in _PICTURE_LABELS

    @property
    def is_container(self) -> bool:
        """Whether the item only groups others, as lists and form regions do."""
        return not self.is_floating and self.data.keys().isdisjoint(
            ("text", "orig", "graph")
        )

    @property
    def text(self) -> str:
        """The item's text, wherever docling put it.

        A formula that no model has decoded has its raw text in ``orig`` only. Form
        and key-value regions keep theirs in the cells of a graph.
        """
        for field in ("text", "orig"):
            text = _string(self.data.get(field))
            if text.strip():
                return text
        cells = _list(_object(self.data.get("graph")).get("cells"))
        texts = [_string(_object(cell).get("text")) for cell in cells]
        return "\n".join(text for text in texts if text.strip())

    @property
    def mark(self) -> str:
        """What the page shows before the text and docling moved to another field.

        Without it, "4. Termination" would lose its number, and a ticked box would
        read the same as an empty one. Bullets carry no meaning and are left out.
        """
        if self.label in _CHECKBOX_MARKS:
            return _CHECKBOX_MARKS[self.label]
        numbered = self.data.get("enumerated") is True
        return _string(self.data.get("marker")).strip() if numbered else ""

    @property
    def is_blank(self) -> bool:
        return not self.mark and not self.text.strip()

    def links(self, *fields: str) -> list[str]:
        return [
            _target(link) for field in fields for link in _list(self.data.get(field))
        ]


def _index_nodes(content: JsonObject) -> dict[str, _Node]:
    """Index every item by its JSON pointer.

    Containers come before texts. Items the walk misses are read in this order, so a
    table still finds its own text in the table instead of loose on the page.

    Args:
        content (JsonObject): The serialized DoclingDocument.

    Returns:
        dict[str, _Node]: Items by pointer, such as ``#/texts/3``.
    """
    names = sorted(
        (name for name, value in content.items() if isinstance(value, list)),
        key=lambda name: (name == "texts", name != "tables"),
    )
    return {
        ref: _Node(ref, _object(item))
        for name in names
        for index, item in enumerate(_list(content[name]))
        for ref in (f"#/{_string(name)}/{index}",)
    }


def _walk(
    nodes: dict[str, _Node], refs: Sequence[str], visited: set[str]
) -> Iterator[_Node]:
    """Yield items depth first, parents before children, each item once.

    Args:
        nodes (dict[str, _Node]): Items by pointer.
        refs (Sequence[str]): Pointers to start from.
        visited (set[str]): Pointers already read; the ones read here are added.

    Yields:
        _Node: The next item that has not been read before.
    """
    # #CRITICAL: security: the tree comes from outside; it may contain cycles,
    # dangling pointers, or be deep enough to exhaust the call stack.
    # #VERIFY: explicit stack, and a visited set.
    stack = list(reversed(refs))
    while stack:
        ref = stack.pop()
        node = nodes.get(ref)
        if node is None or ref in visited:
            continue
        visited.add(ref)
        yield node
        stack.extend(reversed(node.links("children", "captions", "footnotes")))


def _run_text(run: _Node, *, in_prose: bool) -> str:
    """Read one run of an inline group, keeping the spaces at its ends.

    Args:
        run (_Node): The run.
        in_prose (bool): Whether the joined text is more than formulas, so that the
            LaTeX of a formula has to be told apart from the words around it.

    Returns:
        str: The text of the run.
    """
    raw = run.data.get("text")
    text = valid_unicode(raw) if isinstance(raw, str) and raw else run.text
    if in_prose and run.label == "formula" and text.strip():
        return f"${text}$"
    return text


def _heading_takes(parent: _Node, group_ref: str, mimetype: str) -> bool:
    """Tell whether an empty heading's own words are in this inline group below it.

    Args:
        parent (_Node): The heading or title.
        group_ref (str): Pointer of the inline group.
        mimetype (str): Media type of the source file, or an empty string.

    Returns:
        bool: True when the group is the heading's first child in a format that keeps
            a heading's words there.
    """
    # #ASSUME: data-integrity: HTML files the whole section below its heading, and an
    # empty Word "Title" takes the paragraphs after it, so there the first group can
    # be body text. docling drops other empty Word headings.
    # #VERIFY: recheck with formatted headings when docling-serve is upgraded.
    if not any(kind in mimetype for kind in _OWN_WORDS_BELOW):
        return False
    if parent.label == "title" and (
        "wordprocessingml" in mimetype or "msword" in mimetype
    ):
        return False
    return parent.links("children")[:1] == [group_ref]


def _join_inline_groups(
    nodes: dict[str, _Node], *, mimetype: str, file_name: str
) -> None:
    """Join the runs docling splits a formatted paragraph into.

    docling stores such a paragraph as a group labelled ``inline`` with one item per
    run of formatting, and a list item or heading of that kind has no text of its own.
    The runs carry their own spacing. Their joined text goes to the empty parent, which
    keeps its label, number and level; without one, the group becomes an item itself.
    Runs on another content layer stay separate, so that hidden text does not slip
    into visible text.

    Args:
        nodes (dict[str, _Node]): Items by pointer. Changed in place: the text is
            added, and the joined runs are removed.
        mimetype (str): Media type of the source file, or an empty string.
        file_name (str): Name of the source file, or an empty string.
    """
    # #EDGE: data-integrity: Markdown holding raw HTML goes through docling's HTML
    # backend, which files separate paragraphs into one group. Joining them would run
    # their words together, so their runs stay separate.
    # #VERIFY: recheck when docling-serve is upgraded.
    if mimetype in _HTML_TYPES and file_name.lower().endswith(_MARKDOWN_SUFFIXES):
        return
    parents = {
        child: node.ref for node in nodes.values() for child in node.links("children")
    }
    for group in [node for node in nodes.values() if node.label == "inline"]:
        runs = [
            run
            for ref in dict.fromkeys(group.links("children"))
            if (run := nodes.get(ref)) is not None
            and not run.is_floating
            and not run.is_container
            and run.layer == group.layer
        ]
        if not runs:
            continue
        target, labels = group, {run.label for run in runs}
        label = labels.pop() if len(labels) == 1 else "text"
        parent = nodes.get(parents.get(group.ref, ""))
        if (
            parent is not None
            and not parent.is_floating
            and parent.layer == group.layer
            and (
                parent.label not in _HEADING_LABELS
                or _heading_takes(parent, group.ref, mimetype)
            )
        ):
            own = parent.data.get("text")
            if isinstance(own, str) and not own.strip():
                target, label = parent, parent.label
        text = "".join(_run_text(run, in_prose=label != "formula") for run in runs)
        positions = [entry for run in runs for entry in _list(run.data.get("prov"))]
        nodes[target.ref] = _Node(
            target.ref,
            {
                **target.data,
                "label": label,
                "text": text,
                "prov": target.data.get("prov") or positions,
            },
        )
        for run in runs:
            del nodes[run.ref]


class _DocumentReader:
    """Walks one DoclingDocument and places its items on pages."""

    def __init__(
        self,
        content: JsonObject,
        page_number: int | None,
        continuations: Mapping[str, str],
    ) -> None:
        self.page_number = page_number
        # Paragraphs that continue an earlier one across the end of a page range.
        self._continuations = continuations
        self._continued = frozenset(continuations.values())
        self._ends: dict[str, ParsedElement] = {}  # last part of each of those
        self._body = _Node("#/body", _object(content.get("body")))
        self._nodes = _index_nodes(content)
        origin = _object(content.get("origin"))
        mimetype = _string(origin.get("mimetype"))
        _join_inline_groups(
            self._nodes,
            mimetype=mimetype,
            file_name=_string(origin.get("filename")),
        )
        self._units = _units_per_point(mimetype)
        self._has_speaker_notes = _is_presentation(mimetype)
        sections = [
            ref for ref, node in self._nodes.items() if node.label == "comment_section"
        ]
        self._comments = {node.ref for node in _walk(self._nodes, sections, set())}
        # docling may list a caption before its table, so the links are read first.
        self._owners = {
            ref: owner.ref
            for owner in self._nodes.values()
            if owner.label in _TABLE_LABELS | _PICTURE_LABELS
            for ref in owner.links("captions", "footnotes")
        }
        self._visited: set[str] = set()
        self._blank_count = 0
        self._column_pages: set[int] = set()
        self._sizes: dict[int, _Size | None] = {}
        self._pages: dict[int, ParsedPage] = {}
        for key, raw in _object(content.get("pages")).items():
            source = _page_number(key)
            if source is None:
                continue
            size = self._sizes[source] = _page_size(raw, self._units)
            page = self.page_for(source)
            if size is not None and page.width is None:
                page.width, page.height = size
        if page_number is not None:
            self._page(page_number)  # the input page exists even if docling lost it
        self._current_page = min(self._pages, default=1)

    def read(self) -> None:
        """Place every item, in reading order."""
        for node in self._walk([*self._body.links("children"), *self._nodes]):
            # Tables hand back what was inside them; a stack avoids recursion.
            pending = [node]
            while pending:
                pending.extend(reversed(self._emit(pending.pop())))

    def renumbered(self, source: int) -> int:
        """Translate docling's page number to the original document's.

        Args:
            source (int): Page number in docling's output.

        Returns:
            int: Page number in the original document.
        """
        return self.page_number or source

    def page_for(self, source: int) -> ParsedPage:
        """Find or create the page for one of docling's page numbers.

        Args:
            source (int): Page number in docling's output.

        Returns:
            ParsedPage: The page.
        """
        return self._page(self.renumbered(source))

    def sorted_pages(self) -> list[ParsedPage]:
        """List the pages found so far.

        Returns:
            list[ParsedPage]: Pages in ascending order.
        """
        return [self._pages[number] for number in sorted(self._pages)]

    def warnings(self) -> list[ProcessingWarning]:
        """Report what was left out or may be wrong.

        Returns:
            list[ProcessingWarning]: One per page with doubtful reading order, and one
                for all elements dropped.
        """
        warnings = [_columns_warning(number) for number in sorted(self._column_pages)]
        if self._blank_count:
            message = f"Dropped {self._blank_count} elements without text"
            code = WarningCode.BLANK_ELEMENTS_DROPPED
            warnings.append(_warning(code, message, self.page_number))
        return warnings

    def _page(self, number: int) -> ParsedPage:
        return self._pages.setdefault(number, ParsedPage(number))

    def _walk(self, refs: Sequence[str]) -> Iterator[_Node]:
        return _walk(self._nodes, refs, self._visited)

    def _emit(self, node: _Node) -> list[_Node]:
        """Place one item.

        Args:
            node (_Node): The item.

        Returns:
            list[_Node]: Items found inside it, to be placed next.
        """
        if node.label in _TABLE_LABELS:
            return self._emit_table(node)
        if node.label in _PICTURE_LABELS:
            return self._emit_picture(node)
        if not node.is_container:
            if node.is_blank:
                self._blank_count += 1
            else:
                self._place(node, node.text)
        return []

    def _emit_picture(self, node: _Node) -> list[_Node]:
        """Place a picture, with the numbers of a chart as its text and grid.

        A caption is an element of its own and is not repeated here.

        Args:
            node (_Node): The picture or chart.

        Returns:
            list[_Node]: Items that do not fit in the grid's cells.
        """
        meta = _object(node.data.get("meta"))
        data = _object(_object(meta.get("tabular_chart")).get("chart_data"))
        loose: list[_Node] = []
        text, table = self._read_grid(data, loose)
        self._place(node, text or node.text, table)
        return loose

    def _read_grid(
        self, data: JsonObject, loose: list[_Node]
    ) -> tuple[str, TableStructure | None]:
        """Read the cells of a table or of a chart's data.

        Args:
            data (JsonObject): docling's table data.
            loose (list[_Node]): Receives items that do not fit in a cell's text.

        Returns:
            tuple[str, TableStructure | None]: Markdown and grid. Without a usable
                grid, the text of the cells, one per line, and None.
        """
        cells = [
            self._read_cell(_object(cell), loose)
            for cell in _list(data.get("table_cells"))
        ]
        num_rows = _natural(data.get("num_rows"))
        table = build_table(num_rows, _natural(data.get("num_cols")), cells)
        if table is not None:
            return render_table(table), table
        return "\n".join(cell.text for cell in cells if cell.text.strip()), None

    def _emit_table(self, node: _Node) -> list[_Node]:
        """Place a table, or the text docling mistook for one.

        When docling finds no grid in a table region, it returns a single empty cell
        that points to the text it found there (KI-002). That text goes back on the
        page and the table is dropped. A table without grid and without text stays, so
        that the region is not lost.

        Args:
            node (_Node): The table.

        Returns:
            list[_Node]: Items that belong next to or instead of the table.
        """
        data = _object(node.data.get("data"))
        raw_cells = [_object(cell) for cell in _list(data.get("table_cells"))]
        is_text_region = _is_text_region(raw_cells)
        loose: list[_Node] = []
        table: TableStructure | None = None
        text = node.text
        if not is_text_region:
            rendered, table = self._read_grid(data, loose)
            text = rendered or text

        attached = ("captions", "footnotes")
        inside = node.links("children", *attached)
        inside += [_target(cell.get("ref")) for cell in raw_cells]
        nested = [*loose, *self._walk(inside)]
        notes = set(node.links(*attached))
        if is_text_region:
            self._note_columns([child for child in nested if child.ref not in notes])
        swallowed = any(
            child.ref not in notes
            and not child.is_container
            and (child.is_floating or not child.is_blank)
            for child in nested
        )
        if table is not None or text or not swallowed:
            self._place(node, text, table)
        return nested

    def _note_columns(self, recovered: Sequence[_Node]) -> None:
        """Remember the pages where recovered text stands in side-by-side columns.

        docling hands such text over in the order it grouped it, which may run across
        the columns line by line. That order is kept: label and value pairs have the
        same shape, and reading those column by column would part them.

        Args:
            recovered (Sequence[_Node]): Items taken out of a false table.
        """
        boxes: defaultdict[int, list[Box]] = defaultdict(list)
        for node in recovered:
            for position in self._positions(node):
                if position.box is not None:
                    boxes[position.page_number].append(position.box)
        self._column_pages.update(
            number for number, found in boxes.items() if _in_columns(found)
        )

    def _read_cell(self, raw: JsonObject, loose: list[_Node]) -> TableCell:
        """Read a cell, including content docling stored outside the table.

        A cell with a picture or a form field points to a group of items. Their text
        belongs in the cell when the cell itself is empty. Otherwise an item is kept on
        its own only if it says something the cell does not.

        Args:
            raw (JsonObject): The raw cell.
            loose (list[_Node]): Receives items that do not fit in the cell's text.

        Returns:
            TableCell: The cell. An index that makes no sense counts as 0.
        """
        text = _string(raw.get("text"))
        words = set(text.split())
        letters = "".join(text.split())
        found: list[str] = []
        for node in self._walk([_target(raw.get("ref"))]):
            if node.is_floating:
                loose.append(node)
            elif not words:
                found.append(f"{node.mark} {node.text}".strip())
            elif not (
                words.issuperset(node.text.split())
                # A piece of a word, such as a number before its full stop.
                or "".join(node.text.split()) in letters
            ):
                loose.append(node)
        row = _natural(raw.get("start_row_offset_idx"))
        col = _natural(raw.get("start_col_offset_idx"))
        return TableCell(
            row=row,
            col=col,
            row_span=max(_natural(raw.get("end_row_offset_idx")) - row, 1),
            col_span=max(_natural(raw.get("end_col_offset_idx")) - col, 1),
            text=text or " ".join(filter(None, found)),
            is_header=raw.get("column_header") is True,
        )

    def _place(
        self, node: _Node, text: str, table: TableStructure | None = None
    ) -> None:
        """Add an item to the page it is on, or its parts to the pages they are on.

        An item without a position goes on the page of the item before it. An item
        that continues another across the end of a page range is tied to it as the
        parts of one item are to each other, since docling would have made them one.

        Args:
            node (_Node): The item.
            text (str): Its text.
            table (TableStructure | None): Its grid, for a table.
        """
        positions = self._positions(node)
        parts = (
            _split_by_page(text, positions) if positions else {self._current_page: text}
        )
        boxes: defaultdict[int, list[Box]] = defaultdict(list)
        for position in positions:
            if position.box is not None:
                boxes[position.page_number].append(position.box)
        mark = node.mark
        is_comment = node.ref in self._comments or (
            node.layer == "notes" and not self._has_speaker_notes
        )
        earlier = self._ends.get(self._continuations.get(node.ref, ""))
        for number, part in parts.items():
            # "2.5%" starts like the number "2." without carrying it.
            numbered = part == mark or (
                part.startswith(mark) and part[len(mark) :][:1].isspace()
            )
            if mark and not numbered:
                part = f"{mark} {part}".strip()
            mark = ""
            element = ParsedElement(
                ref=node.ref,
                label=node.label,
                text=part,
                box=_union(boxes[number]),
                layer=node.layer,
                heading_level=min(_natural(node.data.get("level")), _MAX_HEADING_LEVEL)
                or None,
                table=table,
                is_comment=is_comment,
                linked_ref=self._owners.get(node.ref),
                split_from=earlier,
            )
            self._page(number).elements.append(element)
            earlier = element
            self._current_page = number
        if earlier is not None and node.ref in self._continued:
            self._ends[node.ref] = earlier

    def _positions(self, node: _Node) -> list[_Position]:
        positions: list[_Position] = []
        for entry in _list(node.data.get("prov")):
            prov = _object(entry)
            source = _page_number(prov.get("page_no"))
            if source is None:
                continue
            start, end = [*map(_natural, _list(prov.get("charspan"))), 0, 0][:2]
            box = _to_box(prov.get("bbox"), self._sizes.get(source), self._units)
            positions.append(_Position(self.renumbered(source), box, start, end))
        return positions


def _is_text_region(raw_cells: Sequence[JsonObject]) -> bool:
    """Tell whether a table is only docling's wrapper around unstructured text.

    Args:
        raw_cells (Sequence[JsonObject]): The table's raw cells.

    Returns:
        bool: True for a single empty cell that points to other items.
    """
    if len(raw_cells) != 1:
        return False
    cell = raw_cells[0]
    return bool(cell.get("ref")) and not _string(cell.get("text")).strip()
