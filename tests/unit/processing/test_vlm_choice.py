"""The comparison of two conversions counts only what is not furniture."""

from __future__ import annotations

from foundry_unify.contracts.output import ParasiticType
from foundry_unify.processing.layout import analyse_layout
from foundry_unify.processing.parsed import (
    Box,
    ParsedDocument,
    ParsedElement,
    ParsedPage,
)
from foundry_unify.processing.upstream_marks import Mark
from foundry_unify.processing.vlm_choice import reason_to_compare

# A watermark that Prepare-Doc found in the middle of each page.
WATERMARK = Mark(ParasiticType.WATERMARK, 0.2, 0.4, 0.8, 0.5)


def _document(*texts: str) -> ParsedDocument:
    """Two or more pages, each with one short text where the watermark lies."""
    return ParsedDocument(
        [
            ParsedPage(
                number,
                width=600,
                height=800,
                elements=[
                    ParsedElement(
                        f"#/texts/{number}", "text", text, Box(120, 320, 480, 400)
                    )
                ],
            )
            for number, text in enumerate(texts, 1)
        ]
    )


def test_text_that_prepare_doc_marked_is_not_readable():
    marks = {1: [WATERMARK], 2: [WATERMARK]}

    assert reason_to_compare(_document("DRAFT", "DRAFT"), {}) is None
    assert reason_to_compare(_document("DRAFT", "DRAFT"), marks) == "textless_pages"


def test_layout_analysis_may_repeat_the_marking():
    marks = {1: [WATERMARK]}
    compared, alone = (_document("DRAFT", "Body.", "Body.") for _ in range(2))

    reason_to_compare(compared, marks)
    analyse_layout(compared.pages, marks=marks)
    analyse_layout(alone.pages, marks=marks)

    assert compared == alone
    assert compared.pages[0].elements[0].parasitic_type is ParasiticType.WATERMARK
