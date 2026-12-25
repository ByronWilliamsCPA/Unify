"""Mapping parsed pages to the DoclingDOM contract."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from foundry_unify import __version__
from foundry_unify.contracts.docling import ConvertResponse
from foundry_unify.contracts.output import (
    BoundingBox,
    DoclingDOM,
    ElementType,
    LayoutElement,
    PageDOM,
    PageStatus,
    ProcessingStatus,
    ProcessingTier,
    ProcessingWarning,
    SourceInfo,
    TableStructure,
    WarningCode,
)
from foundry_unify.processing.docling_parser import parse_conversion
from foundry_unify.processing.dom_assembler import (
    DocumentContext,
    assemble_audio,
    assemble_document,
    assemble_halted,
)
from foundry_unify.processing.parsed import (
    Box,
    ParsedDocument,
    ParsedElement,
    ParsedPage,
)
from tests.support.fixtures import FIXTURES, load_json

CREATED = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
CONVERSIONS = sorted(
    path.stem
    for path in (FIXTURES / "docling").glob("*.json")
    if "document" in load_json(f"docling/{path.name}")
)
WARNING = ProcessingWarning(code=WarningCode.TIER_FALLBACK, message="fallback")


def context(**fields: Any) -> DocumentContext:
    return DocumentContext(
        document_id="doc", trace_id="trace", created_at=CREATED, **fields
    )


def element(label: str = "text", text: str = "words", **fields: Any) -> ParsedElement:
    return ParsedElement(ref="#/texts/0", label=label, text=text, **fields)


def assemble(*elements: ParsedElement, **page: Any) -> DoclingDOM:
    parsed = ParsedDocument([ParsedPage(1, elements=list(elements), **page)])
    return assemble_document(parsed, context())


def only_element(dom: DoclingDOM) -> LayoutElement:
    return dom.pages[0].elements[0]


@pytest.mark.parametrize("name", CONVERSIONS)
def test_every_conversion_gives_a_consistent_dom(name: str) -> None:
    response = ConvertResponse.model_validate(load_json(f"docling/{name}.json"))

    dom = assemble_document(parse_conversion(response), context())

    ids = [e.element_id for page in dom.pages for e in page.elements]
    assert len(ids) == len(set(ids))
    for page in dom.pages:
        order = [e.reading_order for e in page.elements]
        assert order == list(range(1, len(order) + 1))
    assert dom.metadata.page_count == len(dom.pages)
    assert DoclingDOM.model_validate_json(dom.model_dump_json()) == dom


def test_element_carries_position_structure_and_origin() -> None:
    grid = TableStructure(num_rows=1, num_cols=1)
    found = element("table", "| a |", box=Box(1, 2, 3, 4), table=grid, heading_level=2)

    result = only_element(assemble(found, width=600, height=800))

    assert result.element_id == "p1-e1"
    assert result.bbox == BoundingBox(left=1, top=2, right=3, bottom=4)
    assert (result.table, result.heading_level) == (grid, 2)
    assert (result.source_label, result.docling_ref) == ("table", "#/texts/0")
    assert (result.confidence, result.audio_fields) == (None, None)


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("title", ElementType.TITLE),
        ("section_header", ElementType.SECTION_HEADER),
        ("paragraph", ElementType.TEXT),
        ("list_item", ElementType.LIST_ITEM),
        ("checkbox_selected", ElementType.LIST_ITEM),
        ("document_index", ElementType.TABLE),
        ("chart", ElementType.PICTURE),
        ("formula", ElementType.FORMULA),
        ("code", ElementType.CODE),
        ("caption", ElementType.CAPTION),
        ("footnote", ElementType.FOOTNOTE),
        ("handwritten_text", ElementType.HANDWRITING),
        ("form", ElementType.FORM),
        ("key_value_region", ElementType.KEY_VALUE),
    ],
)
def test_docling_labels_map_to_element_types(label: str, expected: ElementType) -> None:
    dom = assemble(element(label))

    assert only_element(dom).element_type is expected
    assert dom.warnings == []


def test_unknown_label_becomes_text_and_is_reported_once() -> None:
    dom = assemble(element("hologram"), element("hologram"))

    assert {e.element_type for e in dom.pages[0].elements} == {ElementType.TEXT}
    assert [(w.code, w.message) for w in dom.warnings] == [
        (
            WarningCode.UNKNOWN_ELEMENT_TYPE,
            "Elements labelled 'hologram' are reported as Text",
        )
    ]


@pytest.mark.parametrize("label", ["", "see http://host/x", "a" * 41])
def test_unsafe_label_is_not_repeated_in_the_warning(label: str) -> None:
    dom = assemble(element(label))

    assert dom.warnings[0].message == (
        "Elements labelled 'unrecognised' are reported as Text"
    )


def test_label_warnings_are_limited() -> None:
    dom = assemble(*(element(f"label_{n}") for n in range(50)))

    assert len(dom.warnings) == 20


@pytest.mark.parametrize(
    ("label", "layer", "parasitic"),
    [
        ("text", "body", False),
        ("text", "notes", False),
        ("text", "furniture", True),
        ("text", "background", True),
        ("text", "invisible", True),
        ("page_header", "body", True),
        ("page_footer", "body", True),
    ],
)
def test_furniture_and_hidden_text_are_flagged(
    label: str, layer: str, parasitic: bool
) -> None:
    result = only_element(assemble(element(label, layer=layer)))

    assert (result.is_parasitic, result.text) == (parasitic, "words")


@pytest.mark.parametrize(
    ("parse_score", "ocr_score", "preset", "expected"),
    [
        (1.0, None, "auto", "text-layer"),
        (None, 0.8, "tesseract", "ocr:tesseract"),
        (None, 0.8, None, "ocr"),
        (1.0, 0.8, "auto", "text-layer+ocr:auto"),
        (None, None, "auto", None),
    ],
    ids=["text layer", "ocr", "ocr unnamed", "both", "unknown"],
)
def test_provenance_says_only_what_the_scores_show(
    parse_score: float | None,
    ocr_score: float | None,
    preset: str | None,
    expected: str | None,
) -> None:
    page = ParsedPage(
        1,
        elements=[element()],
        parse_confidence=parse_score,
        ocr_confidence=ocr_score,
    )
    options: dict[str, str | list[str]] = {"ocr_preset": preset} if preset else {}

    dom = assemble_document(ParsedDocument([page]), context(engine_options=options))

    assert only_element(dom).ocr_engine_provenance == expected


def test_element_without_text_has_no_provenance() -> None:
    result = only_element(assemble(element("picture", ""), parse_confidence=1.0))

    assert result.ocr_engine_provenance is None


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        ([PageStatus.OK, PageStatus.BLANK], ProcessingStatus.COMPLETE),
        ([PageStatus.OK, PageStatus.FAILED], ProcessingStatus.PARTIAL),
        ([], ProcessingStatus.PARTIAL),
    ],
    ids=["all converted", "one lost", "no pages"],
)
def test_status_follows_the_pages(
    statuses: list[PageStatus], expected: ProcessingStatus
) -> None:
    pages = [ParsedPage(n, status=status) for n, status in enumerate(statuses, 1)]

    dom = assemble_document(ParsedDocument(pages), context())

    assert dom.processing_status is expected
    assert [page.status for page in dom.pages] == statuses


@pytest.mark.parametrize(
    ("scores", "expected"),
    [([0.4, None, 0.8], 0.6), ([None], None)],
    ids=["mean of measured", "nothing measured"],
)
def test_document_layout_score_covers_measured_pages_only(
    scores: list[float | None], expected: float | None
) -> None:
    pages = [
        ParsedPage(n, layout_confidence=score) for n, score in enumerate(scores, 1)
    ]

    dom = assemble_document(ParsedDocument(pages), context())

    assert dom.metadata.layout_confidence == pytest.approx(expected)
    assert all(page.reading_order_confidence is None for page in dom.pages)


def test_context_is_recorded() -> None:
    facts = context(
        requested_tier=ProcessingTier.VLM_ASSISTED,
        ocr_applied=True,
        source=SourceInfo(file_name="a.pdf"),
        engine_options={"ocr_preset": "auto"},
    )

    dom = assemble_document(ParsedDocument(), facts)

    assert (dom.document_id, dom.trace_id, dom.created_at) == ("doc", "trace", CREATED)
    assert dom.source_track == "document"
    assert dom.metadata.requested_tier is ProcessingTier.VLM_ASSISTED
    assert dom.metadata.processing_tier is ProcessingTier.STANDARD
    assert dom.metadata.ocr_applied is True
    assert dom.metadata.source.file_name == "a.pdf"
    assert dom.metadata.engine_options == {"ocr_preset": "auto"}
    assert dom.metadata.unify_version == __version__


def test_warnings_from_every_stage_are_kept_in_order() -> None:
    lost = ProcessingWarning(code=WarningCode.PAGE_FAILED, message="lost")
    parsed = ParsedDocument(
        [ParsedPage(1, elements=[element("hologram")])], warnings=[lost]
    )

    dom = assemble_document(parsed, context(), [WARNING])

    assert [w.code for w in dom.warnings] == [
        WarningCode.TIER_FALLBACK,
        WarningCode.PAGE_FAILED,
        WarningCode.UNKNOWN_ELEMENT_TYPE,
    ]


def test_transcript_page_becomes_an_audio_document() -> None:
    page = PageDOM(page_number=1, reading_order_confidence=1.0)

    dom = assemble_audio(page, context(ocr_applied=True), [WARNING])

    assert dom.source_track == "audio"
    assert dom.processing_status is ProcessingStatus.COMPLETE
    assert (dom.pages, dom.warnings) == ([page], [WARNING])
    assert dom.metadata.ocr_applied is False
    assert dom.metadata.layout_confidence is None


def test_halted_document_has_no_pages_and_says_why() -> None:
    dom = assemble_halted(context(halt_reason="encrypted"), [WARNING])

    assert dom.processing_status is ProcessingStatus.HALTED
    assert (dom.source_track, dom.pages, dom.warnings) == ("document", [], [WARNING])
    assert dom.metadata.page_count == 0
    assert dom.metadata.ocr_applied is False
    assert dom.metadata.halt_reason == "encrypted"


@pytest.mark.parametrize(
    ("name", "parasitic", "kept"),
    [
        (
            "real_docx_formatted",
            ["Internal: we will miss this date.", "planted remark"],
            [],
        ),
        (
            "real_pptx_deck",
            ["Internal review remark."],
            ["Speaker note: mention the depot."],
        ),
        ("real_xlsx_workbook", ["Cell remark, internal.", "secret"], []),
    ],
    ids=["word", "slides", "workbook"],
)
def test_comments_and_hidden_content_are_flagged_in_recorded_files(
    name: str, parasitic: list[str], kept: list[str]
) -> None:
    response = ConvertResponse.model_validate(load_json(f"docling/{name}.json"))

    dom = assemble_document(parse_conversion(response), context())

    elements = [e for page in dom.pages for e in page.elements]
    flagged = [e.text for e in elements if e.is_parasitic]
    assert len(flagged) == len(parasitic)
    assert all(part in text for part, text in zip(parasitic, flagged, strict=True))
    assert set(kept) <= {e.text for e in elements if not e.is_parasitic}
