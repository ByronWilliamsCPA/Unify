"""Unify's own share of the time must stay small next to docling's."""

from __future__ import annotations

import time
from datetime import UTC, datetime

from foundry_unify.processing.dom_assembler import DocumentContext, assemble_document
from foundry_unify.processing.layout import analyse_layout
from foundry_unify.processing.parsed import (
    Box,
    ParsedDocument,
    ParsedElement,
    ParsedPage,
)

PAGES, PER_PAGE = 100, 50
# The plan's target is 5 seconds; a shared CI runner is given room above it.
BUDGET_SECONDS = 10.0


def _page(number: int) -> ParsedPage:
    elements = [
        ParsedElement(
            ref=f"#/texts/{number}-{n}",
            label="text",
            text=f"Paragraph {n} of page {number} goes on for a while.",
            box=Box(
                50 + 260 * (n % 2),
                20 + 15 * (n // 2),
                290 + 260 * (n % 2),
                33 + 15 * (n // 2),
            ),
        )
        for n in range(PER_PAGE)
    ]
    return ParsedPage(number, width=600, height=800, elements=elements)


def test_a_large_document_is_laid_out_and_assembled_in_time():
    parsed = ParsedDocument(pages=[_page(n) for n in range(1, PAGES + 1)])
    context = DocumentContext(
        document_id="d", trace_id="t", created_at=datetime(2026, 1, 1, tzinfo=UTC)
    )
    started = time.perf_counter()

    warnings = analyse_layout(parsed.pages)
    dom = assemble_document(parsed, context, warnings)

    assert time.perf_counter() - started < BUDGET_SECONDS
    assert sum(len(page.elements) for page in dom.pages) == PAGES * PER_PAGE
