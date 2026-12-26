"""Stand-ins for docling-serve."""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from threading import Lock
from typing import TYPE_CHECKING, Any

from foundry_unify.contracts.docling import ConvertResponse

if TYPE_CHECKING:
    from foundry_unify.routing.conversion import ConversionOptions


@dataclass
class FakeConverter:
    """Returns canned responses by file name, or raises canned exceptions.

    Attributes:
        responses (dict[str, dict[str, Any] | Exception]): Response body or exception
            per file name.
        calls (list[tuple[str, bytes, ConversionOptions]]): Every conversion asked for.
        check_error (Exception | None): Raised by ``check`` when set.
    """

    responses: dict[str, dict[str, Any] | Exception] = field(default_factory=dict)
    calls: list[tuple[str, bytes, ConversionOptions]] = field(default_factory=list)
    check_error: Exception | None = None
    _lock: Lock = field(default_factory=Lock)

    def convert(
        self, file_name: str, content: bytes, options: ConversionOptions
    ) -> ConvertResponse:
        with self._lock:
            self.calls.append((file_name, content, options))
        response = self.responses[file_name]
        if isinstance(response, Exception):
            raise response
        return ConvertResponse.model_validate(response)

    def check(self) -> None:
        if self.check_error is not None:
            raise self.check_error


def paged_answer(
    pages: int,
    page_range: tuple[int, int] | None = None,
    *,
    unreadable: frozenset[int] = frozenset(),
) -> dict[str, Any]:
    """Build the answer of docling-serve for a PDF, shaped as 1.43.0 gives it.

    Each page holds a heading, a sentence, a table with its caption and a footer.
    Item references start at 0 in every answer, and page numbers are the file's.

    Args:
        pages (int): Number of pages of the file.
        page_range (tuple[int, int] | None): Pages asked for; None for all.
        unreadable (frozenset[int]): Pages that cannot be parsed.

    Returns:
        dict[str, Any]: The response body.
    """
    first, last = page_range or (1, sys.maxsize)
    if first > pages:
        message = (
            f"Document has {pages} pages, fewer than the requested page_range "
            f"start {first}."
        )
        issue = {
            "component_type": "user_input",
            "category": "policy",
            "error_message": message,
            "page_no": None,
        }
        return {"status": "failure", "errors": [issue]}
    numbers = range(first, min(last, pages) + 1)
    errors = [
        {
            "component_type": "document_backend",
            "category": "backend_failure",
            "error_message": f"Page {number} failed to parse.",
            "page_no": number,
        }
        for number in numbers
        if number in unreadable
    ]
    readable = [number for number in numbers if number not in unreadable]
    if not readable:
        return {"status": "failure", "errors": errors}
    texts: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    children: list[dict[str, str]] = []

    def text(number: int, label: str, value: str, top: int) -> dict[str, str]:
        ref = f"#/texts/{len(texts)}"
        box = {"l": 72, "t": top, "r": 400, "b": top + 12, "coord_origin": "TOPLEFT"}
        texts.append(
            {
                "self_ref": ref,
                "label": label,
                "text": value,
                "prov": [{"page_no": number, "bbox": box}],
            }
        )
        return {"$ref": ref}

    for number in readable:
        children.append(text(number, "section_header", f"{number}. Part {number}", 60))
        children.append(text(number, "text", f"Sentence of page {number}.", 100))
        table = f"#/tables/{len(tables)}"
        children.append({"$ref": table})
        caption = text(number, "caption", f"Table of page {number}.", 140)
        cell = {
            "text": f"Cell {number}",
            "start_row_offset_idx": 0,
            "end_row_offset_idx": 1,
            "start_col_offset_idx": 0,
            "end_col_offset_idx": 1,
        }
        box = {"l": 72, "t": 160, "r": 200, "b": 200, "coord_origin": "TOPLEFT"}
        tables.append(
            {
                "self_ref": table,
                "label": "table",
                "captions": [caption],
                "prov": [{"page_no": number, "bbox": box}],
                "data": {"num_rows": 1, "num_cols": 1, "table_cells": [cell]},
            }
        )
        children.append(text(number, "page_footer", f"Page {number} of {pages}", 750))
    size = {"width": 612, "height": 792}
    scores = {"layout_score": 0.9, "parse_score": 1.0, "ocr_score": None}
    return {
        "status": "partial_success" if errors else "success",
        "errors": errors,
        "confidence": {"pages": {str(number): scores for number in readable}},
        "document": {
            "json_content": {
                "body": {"self_ref": "#/body", "children": children},
                "texts": texts,
                "tables": tables,
                "pages": {str(number): {"size": size} for number in numbers},
            }
        },
    }


@dataclass
class PagedPdfConverter(FakeConverter):
    """Converts a PDF of a given length, honouring ``page_range``.

    A file with a canned response in ``responses`` gets that instead.

    Attributes:
        pages (int): Number of pages of the PDF.
        unreadable (frozenset[int]): Pages that cannot be parsed.
    """

    pages: int = 6
    unreadable: frozenset[int] = frozenset()

    def convert(
        self, file_name: str, content: bytes, options: ConversionOptions
    ) -> ConvertResponse:
        if file_name in self.responses:
            return super().convert(file_name, content, options)
        with self._lock:
            self.calls.append((file_name, content, options))
        answer = paged_answer(
            self.pages, options.page_range, unreadable=self.unreadable
        )
        return ConvertResponse.model_validate(answer)

    @property
    def ranges(self) -> list[tuple[int, int] | None]:
        """The page range of every conversion, in the order they were asked for."""
        return [options.page_range for _, _, options in self.calls]


def docling_answer(pages: dict[int, list[tuple[str, str]]]) -> dict[str, Any]:
    """Build the answer of docling-serve for pages that hold the given items.

    Each item is a label and a text, placed directly in the body in the order given.
    A ``list_item`` and a ``form_area`` get the group around them that docling gives
    them.

    Args:
        pages (dict[int, list[tuple[str, str]]]): Items by page number.

    Returns:
        dict[str, Any]: The response body.
    """
    texts: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    pictures: list[dict[str, Any]] = []
    groups: list[dict[str, Any]] = []
    children: list[dict[str, str]] = []
    cell = {
        "text": "Cell",
        "start_row_offset_idx": 0,
        "end_row_offset_idx": 1,
        "start_col_offset_idx": 0,
        "end_col_offset_idx": 1,
    }
    for number, items in pages.items():
        for place, (label, value) in enumerate(items):
            top = 100 + 50 * place
            box = {
                "l": 72,
                "t": top,
                "r": 400,
                "b": top + 20,
                "coord_origin": "TOPLEFT",
            }
            item: dict[str, Any] = {"prov": [{"page_no": number, "bbox": box}]}
            if label == "table":
                name, kept = "tables", tables
                item["data"] = {"num_rows": 1, "num_cols": 1, "table_cells": [cell]}
            elif label == "picture":
                name, kept = "pictures", pictures
            else:
                name, kept = "texts", texts
                item["text"] = value
            ref = f"#/{name}/{len(kept)}"
            item["self_ref"] = ref
            item["label"] = "text" if label == "form_area" else label
            kept.append(item)
            if label in {"list_item", "form_area"}:
                group = f"#/groups/{len(groups)}"
                groups.append(
                    {
                        "self_ref": group,
                        "label": "list" if label == "list_item" else label,
                        "children": [{"$ref": ref}],
                    }
                )
                ref = group
            children.append({"$ref": ref})
    size = {"width": 612, "height": 792}
    return {
        "status": "success",
        "document": {
            "json_content": {
                "body": {"self_ref": "#/body", "children": children},
                "groups": groups,
                "texts": texts,
                "tables": tables,
                "pictures": pictures,
                "pages": {str(number): {"size": size} for number in pages},
            }
        },
    }
