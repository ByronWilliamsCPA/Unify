"""Converts a long PDF in page ranges and joins the results.

Each request to docling-serve has its own time limit, so a PDF too long for one limit
is converted a range at a time. The joined result has the shape of a conversion of the
whole file, so nothing downstream needs to know that the file was split.

Seen on docling-serve 1.43.0 with ``page_range``:

* Page numbers, in the pages, positions, scores and errors, stay those of the file.
* Item references such as ``#/texts/0`` start over in every result.
* A range that runs past the last page is cut there.
* A range that starts past it is a ``failure`` with a ``policy`` error.
* A range whose pages are all unreadable is a ``failure`` with one error per page.
* Word, HTML and Markdown input ignores the option.

docling infers some things from the whole of what it converts, and here it sees one
range at a time:

* A paragraph is not joined across the end of a range. :func:`join_responses` notes
  which two paragraphs docling would have joined there, by docling's own rule, so that
  they are linked. Their texts stay apart.
* Heading levels are ranked among the headings of the range, bookmarks included, so a
  range that starts inside a chapter can rank its sections as high as chapters.
"""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Final, NamedTuple, TypeVar, cast

from foundry_unify.contracts.docling import (
    ConfidenceReport,
    ExportedDocument,
    JoinedResponse,
)
from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import APIError
from foundry_unify.utils.logging import get_logger

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from threading import Event

    from foundry_unify.contracts.docling import ConvertResponse
    from foundry_unify.routing.conversion import (
        ConversionOptions,
        ConversionPlan,
        ConversionUnit,
    )

logger = get_logger(__name__)

OPEN_END: Final = 2**63 - 1
"""End of the last range, docling-serve's own value for the end of the file."""

# A range past the end is refused in a few hundred bytes, which are not kept. This
# much room is always left, so that the refusal arrives when the limit is nearly used.
_LEAST_ROOM: Final = 4096
# The header may follow a few stray bytes; readers look for it this far in.
_PDF_HEADER_WINDOW: Final = 1024
_ITEM_REF: Final = re.compile(r"#/([a-z_]+)/(\d{1,9})")
_MAX_PAGE_KEY_LENGTH: Final = 9
_SERVICE: Final = "docling-serve"
# Python 3.11, which the project supports, has no type parameter syntax.
_Container = TypeVar("_Container", list[object], dict[str, object])

# The rule by which docling joins the two parts of a paragraph that a page break cut,
# copied from ReadingOrderPredictor.predict_merges: what it looks past between them,
# how the first part ends and how the second begins.
# #ASSUME: external resources: this is the rule of docling 2.159.2, which
# docling-serve 1.43.0 runs. A newer one may link paragraphs differently.
# #VERIFY: compare with predict_merges when docling-serve is upgraded.
_LOOKED_PAST: Final = frozenset(
    {"page_header", "page_footer", "table", "picture", "caption", "footnote"}
)
_UNFINISHED_END: Final = re.compile(r".+([a-z,\-\u00AD])(\s*)")
_CARRIED_ON_START: Final = re.compile(r"(\s*[a-zA-Z\u00C0-\u024F])(.+)")


class _Item(NamedTuple):
    """An item of the joined document: its reference and its fields."""

    ref: str
    data: dict[str, object]


def page_ranges(page_total: int, size: int) -> tuple[tuple[int, int], ...]:
    """Cut a document into ranges of pages. The last one is open ended.

    Args:
        page_total (int): Number of pages the upstream metadata reports, more than
            ``size``.
        size (int): Pages per range, at least 1.

    Returns:
        tuple[tuple[int, int], ...]: First and last page of each range, in order. The
            last range runs to the end of the file, so that no page is lost when the
            reported number is too small.
    """
    starts = range(1, page_total + 1, size)
    bounded = tuple((start, start + size - 1) for start in starts[:-1])
    return (*bounded, (starts[-1], OPEN_END))


def in_page_ranges(
    plan: ConversionPlan, page_total: int | None, size: int
) -> ConversionPlan:
    """Mark the PDF of a plan for conversion in ranges, if it is long enough.

    Page images are one page each and are left as they are, as is every other format.

    Args:
        plan (ConversionPlan): A plan for the standard tier.
        page_total (int | None): Number of pages the upstream metadata reports.
            Planning has refused a number over ``MAX_PAGES``, so the ranges are few
            enough to list.
        size (int): Pages per range; 0 converts every file whole.

    Returns:
        ConversionPlan: The plan, with page ranges on the unit of a long PDF.
    """
    if not size or page_total is None or page_total <= size:
        return plan
    ranges = page_ranges(page_total, size)
    units = tuple(
        replace(unit, page_ranges=ranges)
        if unit.page_number is None
        and PurePosixPath(unit.source.name).suffix.lower() == ".pdf"
        else unit
        for unit in plan.units
    )
    return replace(plan, units=units)


def is_pdf(content: bytes) -> bool:
    """Tell by its header whether a file is a PDF.

    A format that ignores page ranges would otherwise be converted whole once per
    range, and its content would be joined as many times.

    Args:
        content (bytes): File content.

    Returns:
        bool: True when the PDF header stands near the start.
    """
    return b"%PDF-" in content[:_PDF_HEADER_WINDOW]


def convert_in_ranges(
    convert: Callable[[ConversionOptions], ConvertResponse],
    unit: ConversionUnit,
    *,
    max_bytes: int,
    stop: Event,
) -> ConvertResponse:
    """Convert a file one page range at a time and join the results.

    The ranges run one after another, so that none spends its time limit waiting
    behind another one in docling-serve's queue.

    A range that cannot be converted fails the file, as it would have failed had the
    file been sent whole. The exception is a range whose errors each name a page: those
    pages are unreadable and are reported as failed, as they are within a larger range.

    Args:
        convert (Callable[[ConversionOptions], ConvertResponse]): Converts the file
            with the given options.
        unit (ConversionUnit): The file, with at least one page range.
        max_bytes (int): Largest accepted size of all results together, so that
            splitting does not raise what a document can take up in memory. Each
            range is asked for with what is left of it, so that its download stops
            there.
        stop (Event): Set when the result is no longer wanted.

    Returns:
        ConvertResponse: The joined result, a ``JoinedResponse``, or the ``failure``
            of the first range that failed the file.

    Raises:
        APIError: As ``convert`` does. With ``ARTIFACT_TOO_LARGE`` when the results
            together are over ``max_bytes``, and ``DOCLING_BAD_RESPONSE`` when a
            result does not hold the pages that were asked for.
    """
    logger.info("converting_in_page_ranges", ranges=len(unit.page_ranges))
    parts: list[ConvertResponse] = []
    size = 0
    for number, pages in enumerate(unit.page_ranges, start=1):
        if stop.is_set():
            msg = "The conversion was abandoned"
            raise APIError(
                msg, error_code=ErrorCode.INTERNAL_ERROR, service_name=_SERVICE
            )
        # Numbers only: the last record before a failure names the range.
        logger.info("converting_page_range", range_number=number, first_page=pages[0])
        room = max(max_bytes - size, _LEAST_ROOM)
        part = convert(replace(unit.options, page_range=pages, max_result_bytes=room))
        if part.status == "failure":
            # #ASSUME: external resources: this is how docling-serve's local engine
            # refuses a range that starts past the last page, which happens when the
            # reported page count is too high. Another wording fails the file.
            # #VERIFY: recheck when docling-serve is upgraded or its engine changes.
            if pages[0] > 1 and _starts_past_the_end(part):
                break
            if not _names_only_pages(part):
                return part
        else:
            _require_range(part, pages)
        size += part.wire_bytes
        if size > max_bytes:
            msg = "The conversion result is larger than the configured limit"
            raise APIError(
                msg, error_code=ErrorCode.ARTIFACT_TOO_LARGE, service_name=_SERVICE
            )
        parts.append(part)
    return join_responses(parts)


def join_responses(parts: Sequence[ConvertResponse]) -> JoinedResponse:
    """Join the results of consecutive page ranges into one result.

    Item references are renumbered so that each stays unique. The documents inside
    ``parts`` are changed in place and must not be used again.

    Args:
        parts (Sequence[ConvertResponse]): Results in page order. A ``failure`` among
            them adds only its errors.

    Returns:
        JoinedResponse: ``success`` when every part is, otherwise ``partial_success``,
            with the paragraphs to link across the ends of the ranges.
    """
    content: dict[str, object] = {}
    runs: list[list[_Item]] = []  # per range, what a paragraph could begin or end with
    for part in parts:
        found = part.document.json_content
        if part.status != "failure" and found is not None:
            _append(content, found)
            runs.append(list(_running_items(content, found)))
    scores = {
        page: measured
        for part in parts
        if part.confidence is not None
        for page, measured in part.confidence.pages.items()
    }
    clean = all(part.status == "success" for part in parts)
    return JoinedResponse(
        status="success" if clean else "partial_success",
        errors=[issue for part in parts for issue in part.errors],
        confidence=ConfidenceReport(pages=scores),
        document=ExportedDocument(json_content=content),
        continuations=_continuations(runs),
    )


def _running_items(
    joined: dict[str, object], added: dict[str, object]
) -> Iterator[_Item]:
    """List the items of one range that docling would not look past.

    Only the items directly in the body count. What a list, a form or a picture holds
    is not a neighbour of a paragraph outside it.

    Args:
        joined (dict[str, object]): The joined document, which holds the range.
        added (dict[str, object]): The range's own document, its references renumbered.

    Yields:
        _Item: The next such item, in reading order.
    """
    # #CRITICAL: data-integrity: the document comes from outside; any value may be of
    # another type, and a reference may point nowhere.
    # #VERIFY: everything is checked for its type before it is used.
    body = added.get("body")
    children = (
        cast("dict[str, object]", body).get("children")
        if isinstance(body, dict)
        else None
    )
    if not isinstance(children, list):
        return
    for child in cast("list[object]", children):
        if not isinstance(child, dict):
            continue
        ref = cast("dict[str, object]", child).get("$ref")
        found = _ITEM_REF.fullmatch(ref) if isinstance(ref, str) else None
        if found is None:
            continue
        items = joined.get(found[1])
        index = int(found[2])
        if not isinstance(items, list) or index >= len(cast("list[object]", items)):
            continue
        item = cast("list[object]", items)[index]
        if not isinstance(item, dict):
            continue
        data = cast("dict[str, object]", item)
        label = data.get("label")
        if not (isinstance(label, str) and label in _LOOKED_PAST):
            yield _Item(found[0], data)


def _continuations(runs: Sequence[Sequence[_Item]]) -> dict[str, str]:
    """Find the paragraphs that docling would have joined across the ends of ranges.

    Args:
        runs (Sequence[Sequence[_Item]]): Per range, in page order, the items that
            docling would not look past.

    Returns:
        dict[str, str]: Reference of each paragraph that continues an earlier one, and
            the reference of that one.
    """
    found: dict[str, str] = {}
    before: _Item | None = None
    for items in runs:
        # A range with nothing but tables, say, is looked past like the tables.
        if not items:
            continue
        if before is not None and _carries_on(before.data, items[0].data):
            found[items[0].ref] = before.ref
        before = items[-1]
    return found


def _carries_on(before: dict[str, object], after: dict[str, object]) -> bool:
    """Apply docling's test for a paragraph that a page break cut in two."""
    first, second = before.get("text"), after.get("text")
    return (
        before.get("label") == after.get("label") == "text"
        and isinstance(first, str)
        and isinstance(second, str)
        and _UNFINISHED_END.fullmatch(first) is not None
        and _CARRIED_ON_START.fullmatch(second) is not None
    )


def _append(joined: dict[str, object], content: dict[str, object]) -> None:
    """Add the items of one range's document to the joined document.

    Args:
        joined (dict[str, object]): The document so far; changed in place.
        content (dict[str, object]): The next range's document; changed in place.
    """
    offsets = {
        name: len(cast("list[object]", items))
        for name, items in joined.items()
        if isinstance(items, list)
    }
    _shift_refs(content, offsets)
    for name, value in content.items():
        if isinstance(value, list):
            items = _slot(joined, name, list[object]())
            items.extend(cast("list[object]", value))
        elif name == "pages" and isinstance(value, dict):
            pages = _slot(joined, name, dict[str, object]())
            pages.update(cast("dict[str, object]", value))
        elif name in {"body", "furniture"} and isinstance(value, dict):
            root = cast("dict[str, object]", value)
            kept = _slot(joined, name, {**root, "children": list[object]()})
            children = root.get("children")
            if isinstance(children, list):
                cast("list[object]", kept["children"]).extend(
                    cast("list[object]", children)
                )
        elif value is not None:
            joined.setdefault(name, value)


def _slot(joined: dict[str, object], name: str, empty: _Container) -> _Container:
    """Find the container that collects a key, replacing anything of another type.

    Args:
        joined (dict[str, object]): The document so far; changed in place.
        name (str): Key of the document.
        empty (_Container): What to start with, a list or a dictionary.

    Returns:
        _Container: The container stored under ``name``.
    """
    found = joined.get(name)
    if isinstance(found, type(empty)):
        return found
    joined[name] = empty
    return empty


def _shift_refs(content: dict[str, object], offsets: dict[str, int]) -> None:
    """Renumber every reference to an item, in place.

    Args:
        content (dict[str, object]): A serialized DoclingDocument.
        offsets (dict[str, int]): Number of items already taken, by list name.
    """
    # #CRITICAL: security: the document comes from outside and may be very deep.
    # #VERIFY: an explicit stack, never recursion.
    pending: list[object] = [content]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(cast("list[object]", node))
        elif isinstance(node, dict):
            fields = cast("dict[str, object]", node)
            for key, value in fields.items():
                if key in {"$ref", "self_ref"} and isinstance(value, str):
                    if found := _ITEM_REF.fullmatch(value):
                        name, index = found[1], int(found[2])
                        fields[key] = f"#/{name}/{index + offsets.get(name, 0)}"
                else:
                    pending.append(value)


def _starts_past_the_end(part: ConvertResponse) -> bool:
    """Tell whether docling refused a range because the file ends before it."""
    return bool(part.errors) and all(
        issue.category == "policy" and "page_range start" in issue.error_message
        for issue in part.errors
    )


def _names_only_pages(part: ConvertResponse) -> bool:
    """Tell whether every error of a result blames a page, not the file."""
    return bool(part.errors) and all(issue.page_no is not None for issue in part.errors)


def _require_range(part: ConvertResponse, pages: tuple[int, int]) -> None:
    """Refuse a result that does not hold the pages that were asked for.

    Args:
        part (ConvertResponse): A converted range.
        pages (tuple[int, int]): First and last page asked for.

    Raises:
        APIError: With ``DOCLING_BAD_RESPONSE``.
    """
    # #CRITICAL: data-integrity: docling-serve drops fields it does not know without
    # an error. A server that ignored page_range would return the whole file for every
    # range, and joining those would repeat the document.
    # #VERIFY: every page of a result lies in its range, and there is at least one.
    listed = (part.document.json_content or {}).get("pages")
    keys = cast("dict[str, object]", listed) if isinstance(listed, dict) else {}
    numbers = [
        int(key) for key in keys if key.isdecimal() and len(key) <= _MAX_PAGE_KEY_LENGTH
    ]
    first, last = pages
    if not numbers or min(numbers) < first or max(numbers) > last:
        msg = "docling-serve did not return the pages that were asked for"
        raise APIError(
            msg, error_code=ErrorCode.DOCLING_BAD_RESPONSE, service_name=_SERVICE
        )
