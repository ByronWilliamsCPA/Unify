"""Builds the DoclingDOM from pages that are already parsed.

Decides what the contract says about each element: its id and type, whether it is page
furniture, and what is honestly known about where its text came from.

Text on hidden layers is kept and flagged, never dropped. Furniture and backgrounds
are decoration. Invisible text is something no reader of the document saw, which also
makes it a way to plant instructions in a search index. Comments are flagged too: they
are remarks about a document. Speaker notes of a presentation are authored content, so
they count as body text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from itertools import islice
from statistics import fmean
from typing import TYPE_CHECKING, Final

from foundry_unify import __version__
from foundry_unify.contracts.output import (
    BoundingBox,
    DoclingDOM,
    DocumentQuality,
    ElementType,
    LayoutElement,
    PageDOM,
    PageStatus,
    ProcessingMetadata,
    ProcessingStatus,
    ProcessingTier,
    ProcessingWarning,
    SourceInfo,
    WarningCode,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from foundry_unify.contracts.output import SourceTrack
    from foundry_unify.processing.parsed import (
        ParsedDocument,
        ParsedElement,
        ParsedPage,
    )

_ELEMENT_TYPES: Final = {
    "title": ElementType.TITLE,
    "section_header": ElementType.SECTION_HEADER,
    "field_heading": ElementType.SECTION_HEADER,
    "text": ElementType.TEXT,
    "paragraph": ElementType.TEXT,
    "reference": ElementType.TEXT,
    "field_hint": ElementType.TEXT,
    "empty_value": ElementType.TEXT,
    "grading_scale": ElementType.TEXT,
    "marker": ElementType.TEXT,
    "list_item": ElementType.LIST_ITEM,
    "checkbox_selected": ElementType.LIST_ITEM,
    "checkbox_unselected": ElementType.LIST_ITEM,
    "table": ElementType.TABLE,
    "document_index": ElementType.TABLE,
    "picture": ElementType.PICTURE,
    "chart": ElementType.PICTURE,
    "formula": ElementType.FORMULA,
    "code": ElementType.CODE,
    "caption": ElementType.CAPTION,
    "footnote": ElementType.FOOTNOTE,
    "page_header": ElementType.PAGE_HEADER,
    "page_footer": ElementType.PAGE_FOOTER,
    "handwritten_text": ElementType.HANDWRITING,
    "form": ElementType.FORM,
    "field_region": ElementType.FORM,
    "key_value_region": ElementType.KEY_VALUE,
    "field_item": ElementType.KEY_VALUE,
    "field_key": ElementType.KEY_VALUE,
    "field_value": ElementType.KEY_VALUE,
}
# Labels come from outside and end up in a message, so only plain ones are repeated.
_PLAIN_LABEL = re.compile(r"[a-z0-9_]{1,40}")
_MAX_LABEL_WARNINGS = 20
_LOW_ORDER_CONFIDENCE = 0.5


@dataclass(frozen=True, slots=True)
class DocumentContext:
    """What the DOM says about a document that its pages cannot tell.

    Attributes:
        document_id (str): Document within the trace.
        trace_id (str): Pipeline trace.
        created_at (datetime): When the DOM is built, timezone aware.
        requested_tier (ProcessingTier): Tier Prepare-Doc asked for.
        tier (ProcessingTier): Tier that really ran.
        ocr_applied (bool | None): Whether OCR ran; None when docling decided.
            Recorded as False for audio and halted documents.
        source (SourceInfo): Where the content came from.
        quality (DocumentQuality): Upstream quality signals.
        engine_options (dict[str, str | list[str]]): Form fields sent to
            docling-serve. ``ocr_preset`` names the engine in element provenance.
        halt_reason (str | None): Why upstream gave up on the document.
    """

    document_id: str
    trace_id: str
    created_at: datetime
    requested_tier: ProcessingTier = ProcessingTier.STANDARD
    tier: ProcessingTier = ProcessingTier.STANDARD
    ocr_applied: bool | None = None
    source: SourceInfo = field(default_factory=SourceInfo)
    quality: DocumentQuality = field(default_factory=DocumentQuality)
    engine_options: dict[str, str | list[str]] = field(default_factory=dict)
    halt_reason: str | None = None


def assemble_document(
    parsed: ParsedDocument,
    context: DocumentContext,
    warnings: Sequence[ProcessingWarning] = (),
) -> DoclingDOM:
    """Build the DOM of a document from its converted pages.

    Args:
        parsed (ParsedDocument): Pages in ascending order, each number used once.
        context (DocumentContext): Facts about the document and the run.
        warnings (Sequence[ProcessingWarning]): Conditions met before parsing.

    Returns:
        DoclingDOM: Complete when every page was converted, otherwise partial. A
            document without any page is partial too.
    """
    unknown: dict[str, None] = {}  # a set that keeps its order
    # Links point at objects, because references repeat from one conversion to the next.
    ids = {
        id(element): f"p{page.page_number}-e{order}"
        for page in parsed.pages
        for order, element in enumerate(page.elements, 1)
    }
    pages = [
        _page(
            page,
            _provenance(page, page.engine_options or context.engine_options),
            unknown,
            ids,
        )
        for page in parsed.pages
    ]
    order_warnings = [
        ProcessingWarning(
            code=WarningCode.LOW_READING_ORDER_CONFIDENCE,
            message="The reading order of this page may be wrong",
            page_number=page.page_number,
        )
        for page in pages
        if page.reading_order_confidence is not None
        and page.reading_order_confidence < _LOW_ORDER_CONFIDENCE
    ]
    label_warnings = [
        ProcessingWarning(
            code=WarningCode.UNKNOWN_ELEMENT_TYPE,
            message=f"Elements labelled '{label}' are reported as Text",
        )
        for label in islice(unknown, _MAX_LABEL_WARNINGS)
    ]
    everything = [*warnings, *parsed.warnings, *order_warnings, *label_warnings]
    return _dom(context, "document", pages, everything)


def assemble_audio(
    page: PageDOM,
    context: DocumentContext,
    warnings: Sequence[ProcessingWarning] = (),
) -> DoclingDOM:
    """Build the DOM of a transcript.

    Args:
        page (PageDOM): The normalized transcript.
        context (DocumentContext): Facts about the recording and the run.
        warnings (Sequence[ProcessingWarning]): Conditions met while normalizing.

    Returns:
        DoclingDOM: The transcript as a one page document.
    """
    return _dom(replace(context, ocr_applied=False), "audio", [page], list(warnings))


def assemble_halted(
    context: DocumentContext, warnings: Sequence[ProcessingWarning] = ()
) -> DoclingDOM:
    """Build the DOM of a document that was not processed at all.

    Only Prepare-Doc halts documents, so this is always the document track.

    Args:
        context (DocumentContext): Facts about the document, with its halt reason.
        warnings (Sequence[ProcessingWarning]): Conditions met before halting.

    Returns:
        DoclingDOM: A halted DOM without pages.
    """
    context = replace(context, ocr_applied=False)
    dom = _dom(context, "document", [], list(warnings))
    dom.processing_status = ProcessingStatus.HALTED
    return dom


def _dom(
    context: DocumentContext,
    source_track: SourceTrack,
    pages: list[PageDOM],
    warnings: list[ProcessingWarning],
) -> DoclingDOM:
    converted = bool(pages) and all(
        page.status is not PageStatus.FAILED for page in pages
    )
    scores = [
        page.layout_confidence for page in pages if page.layout_confidence is not None
    ]
    return DoclingDOM(
        document_id=context.document_id,
        trace_id=context.trace_id,
        source_track=source_track,
        processing_status=ProcessingStatus.COMPLETE
        if converted
        else ProcessingStatus.PARTIAL,
        created_at=context.created_at,
        metadata=ProcessingMetadata(
            processing_tier=context.tier,
            requested_tier=context.requested_tier,
            page_count=len(pages),
            layout_confidence=fmean(scores) if scores else None,
            ocr_applied=context.ocr_applied,
            source=context.source,
            quality=context.quality,
            engine_options=context.engine_options,
            halt_reason=context.halt_reason,
            unify_version=__version__,
        ),
        pages=pages,
        warnings=warnings,
    )


def _provenance(page: ParsedPage, options: dict[str, str | list[str]]) -> str | None:
    """Say how a page's text was obtained, as far as docling's scores tell.

    docling does not say which engine read an element. It scores the text layer of a
    page only when it used one, and OCR only when OCR ran, so the answer holds for the
    page as a whole. With both, any element may come from either.

    Args:
        page (ParsedPage): The page.
        options (dict[str, str | list[str]]): What docling-serve was asked for.

    Returns:
        str | None: ``vlm`` or ``vlm:<preset>`` for the VLM pipeline. Otherwise
            ``text-layer``, ``ocr``, ``ocr:<preset>``, both joined by ``+``, or None
            when there is no score to go by.
    """
    if options.get("pipeline") == "vlm":
        model = options.get("vlm_pipeline_preset")
        return f"vlm:{model}" if isinstance(model, str) else "vlm"
    preset = options.get("ocr_preset")
    sources: list[str] = []
    if page.parse_confidence is not None:
        sources.append("text-layer")
    if page.ocr_confidence is not None:
        sources.append(f"ocr:{preset}" if isinstance(preset, str) else "ocr")
    return "+".join(sources) or None


def _page(
    page: ParsedPage,
    provenance: str | None,
    unknown: dict[str, None],
    ids: dict[int, str],
) -> PageDOM:
    elements: list[LayoutElement] = []
    for order, parsed in enumerate(page.elements, 1):
        element = _element(parsed, page.page_number, order, unknown)
        element.continues_from = ids.get(id(parsed.continues_from))
        element.linked_to = ids.get(id(parsed.linked_to))
        if element.text:
            element.ocr_engine_provenance = provenance
        elements.append(element)
    return PageDOM(
        page_number=page.page_number,
        status=page.status,
        width=page.width,
        height=page.height,
        elements=elements,
        layout_confidence=page.layout_confidence,
        ocr_confidence=page.ocr_confidence,
        parse_confidence=page.parse_confidence,
        reading_order_confidence=page.reading_order_confidence,
    )


def _element(
    element: ParsedElement, page_number: int, order: int, unknown: dict[str, None]
) -> LayoutElement:
    element_type = _ELEMENT_TYPES.get(element.label)
    if element_type is None:
        plain = _PLAIN_LABEL.fullmatch(element.label)
        unknown[element.label if plain else "unrecognised"] = None
        element_type = ElementType.TEXT
    box = element.box
    # The layout passes set the type; without them docling's labels still apply.
    furniture = element.parasitic_type or element.own_furniture
    return LayoutElement(
        element_id=f"p{page_number}-e{order}",
        element_type=element_type,
        source_label=element.label or None,
        text=element.text,
        bbox=None if box is None else BoundingBox.model_validate(box._asdict()),
        reading_order=order,
        heading_level=element.heading_level,
        is_parasitic=furniture is not None,
        parasitic_type=furniture,
        heading_path=list(element.heading_path),
        table=element.table,
        docling_ref=element.ref,
    )
