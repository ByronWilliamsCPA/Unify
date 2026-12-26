"""The unified output artifact, ``DoclingDOM.json``.

Both source tracks produce this one shape, so Chunk never needs to know whether a
document was scanned, born digital or spoken. The base shape comes from the approved
design spec, section 5.3. Fields beyond it are additive and optional, and exist
because the Chunk contract asks for data the spec has no place for.

Two rules hold everywhere:

* ``None`` means "not measured". A score is never invented, because a made-up 1.0
  would tell Chunk to trust text nobody checked.
* Boxes are top-left origin PDF points (1/72 inch), and page numbers start at 1.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "1.1.0"
"""Semver of the artifact. Optional additions bump minor; anything else bumps major."""

Score = Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]
"""A unitless score between 0 and 1."""

SourceTrack = Literal["document", "audio"]


class ProcessingTier(StrEnum):
    """Processing depth chosen for a document."""

    STANDARD = "standard"
    VLM_ASSISTED = "vlm_assisted"
    VLM_VALIDATED = "vlm_validated"


class ProcessingStatus(StrEnum):
    """Outcome for the whole document."""

    COMPLETE = "complete"
    PARTIAL = "partial"
    HALTED = "halted"


class PageStatus(StrEnum):
    """Outcome for one page."""

    OK = "ok"
    BLANK = "blank"
    FAILED = "failed"


class ElementType(StrEnum):
    """Layout element classes, using the spec's spelling."""

    TITLE = "Title"
    SECTION_HEADER = "SectionHeader"
    TEXT = "Text"
    LIST_ITEM = "ListItem"
    TABLE = "Table"
    PICTURE = "Picture"
    FORMULA = "Formula"
    CODE = "Code"
    CAPTION = "Caption"
    FOOTNOTE = "Footnote"
    PAGE_HEADER = "PageHeader"
    PAGE_FOOTER = "PageFooter"
    HANDWRITING = "Handwriting"
    FORM = "Form"
    KEY_VALUE = "KeyValue"


class ParasiticType(StrEnum):
    """Why an element is no part of what the document says."""

    PAGE_HEADER = "page_header"
    PAGE_FOOTER = "page_footer"
    PAGE_NUMBER = "page_number"
    WATERMARK = "watermark"
    STAMP = "stamp"
    SIGNATURE = "signature"
    COMMENT = "comment"
    HIDDEN = "hidden"
    OTHER = "other_furniture"


class WarningCode(StrEnum):
    """Conditions a consumer may want to act on without failing the document."""

    AUDIO_QUALITY_LOW = "AUDIO_QUALITY_LOW"
    AUDIO_QUALITY_UNKNOWN = "AUDIO_QUALITY_UNKNOWN"
    BLANK_ELEMENTS_DROPPED = "BLANK_ELEMENTS_DROPPED"
    CONVERSION_ERROR = "CONVERSION_ERROR"
    DOCUMENT_ID_MISMATCH = "DOCUMENT_ID_MISMATCH"
    LOW_READING_ORDER_CONFIDENCE = "LOW_READING_ORDER_CONFIDENCE"
    PAGE_COUNT_MISMATCH = "PAGE_COUNT_MISMATCH"
    PAGE_FAILED = "PAGE_FAILED"
    PAGE_IMAGES_INCOMPLETE = "PAGE_IMAGES_INCOMPLETE"
    PAGE_TEXT_REDUCED = "PAGE_TEXT_REDUCED"
    READING_ORDER_UNRELIABLE = "READING_ORDER_UNRELIABLE"
    ROUTING_PARAM_NOT_APPLIED = "ROUTING_PARAM_NOT_APPLIED"
    TABLE_MAY_BE_TEXT_COLUMNS = "TABLE_MAY_BE_TEXT_COLUMNS"
    TIER_FALLBACK = "TIER_FALLBACK"
    TIMING_MISSING = "TIMING_MISSING"
    UNKNOWN_ELEMENT_TYPE = "UNKNOWN_ELEMENT_TYPE"


class OutputModel(BaseModel):
    """Base for output models: a typo in a field name must fail, not vanish."""

    model_config = ConfigDict(extra="forbid")


class BoundingBox(OutputModel):
    """Element position in PDF points, measured from the page's top-left corner."""

    left: float = Field(allow_inf_nan=False)
    top: float = Field(allow_inf_nan=False)
    right: float = Field(allow_inf_nan=False)
    bottom: float = Field(allow_inf_nan=False)


class ProcessingWarning(OutputModel):
    """A non-fatal condition found while building the DOM."""

    code: WarningCode
    message: str
    page_number: int | None = Field(default=None, ge=1)
    element_id: str | None = None


class TableCell(OutputModel):
    """One logical table cell, listed once even when it spans rows or columns."""

    row: int = Field(ge=0)
    col: int = Field(ge=0)
    row_span: int = Field(default=1, ge=1)
    col_span: int = Field(default=1, ge=1)
    text: str
    is_header: bool = False


class TableStructure(OutputModel):
    """Recovered table grid. The element's ``text`` holds a Markdown rendering."""

    num_rows: int = Field(ge=0)
    num_cols: int = Field(ge=0)
    cells: list[TableCell] = Field(default_factory=list)


class AudioFields(OutputModel):
    """Timing and speaker data, present only on the audio track."""

    start_ms: int | None = Field(default=None, ge=0)
    end_ms: int | None = Field(default=None, ge=0)
    speaker_id: str | None = None
    confidence: Score | None = None
    speaker_label: str | None = None
    playback_url: str | None = Field(
        default=None,
        description="As produced upstream; today a relative media fragment.",
    )
    utterance_id: str | None = None
    is_summary: bool = False


class LayoutElement(OutputModel):
    """One element on a page."""

    element_id: str = Field(description="Unique within the document.")
    element_type: ElementType
    source_label: str | None = Field(
        default=None, description="The label the producing engine used."
    )
    text: str
    bbox: BoundingBox | None = Field(
        default=None, description="Null when no position exists, as for audio."
    )
    reading_order: int = Field(ge=1, description="1..n within the page.")
    heading_level: int | None = Field(default=None, ge=1)
    is_parasitic: bool = Field(
        default=False,
        description=(
            "Page furniture, hidden content or a comment. Kept for provenance; "
            "not for RAG chunks."
        ),
    )
    parasitic_type: ParasiticType | None = Field(
        default=None,
        description="Why the element is parasitic. Null when it is not.",
    )
    heading_path: list[str] = Field(
        default_factory=list,
        description=(
            "Texts of the headings above the element, outermost first: at most 8, "
            "with 400 characters in all. A heading over 200 characters is cut and "
            "ends with an ellipsis. Documents only; see audio_fields for a "
            "transcript."
        ),
    )
    continues_from: str | None = Field(
        default=None,
        description="element_id of the paragraph this one finishes.",
    )
    linked_to: str | None = Field(
        default=None,
        description="For a caption or footnote: element_id of its table or picture.",
    )
    ocr_engine_provenance: str | None = Field(
        default=None, description="Engine that produced ``text``."
    )
    confidence: Score | None = None
    table: TableStructure | None = None
    audio_fields: AudioFields | None = None
    docling_ref: str | None = Field(
        default=None, description="JSON pointer into the source DoclingDocument."
    )


class PageDOM(OutputModel):
    """One page. A failed page stays in the list so page numbers remain true."""

    page_number: int = Field(ge=1)
    status: PageStatus = PageStatus.OK
    width: float | None = Field(default=None, gt=0, description="PDF points.")
    height: float | None = Field(default=None, gt=0, description="PDF points.")
    elements: list[LayoutElement] = Field(default_factory=list)
    reading_order_confidence: Score | None = Field(
        default=None,
        description="Low values tell Chunk to use its fallback chunking.",
    )
    layout_confidence: Score | None = None
    ocr_confidence: Score | None = None
    parse_confidence: Score | None = None


class SourceInfo(OutputModel):
    """Where the content came from."""

    file_name: str | None = None
    mime_type: str | None = None
    uri: str | None = None


class DocumentQuality(OutputModel):
    """Upstream quality signals, carried so Chunk can score trust from one file.

    Prepare-Doc's two degradation scales disagree about which end is good, so
    ``degradation_score`` is passed through for inspection and never routed on.
    """

    pre_ocr_risk: Score | None = Field(default=None, description="1.0 is hardest.")
    degradation_score: Score | None = None
    structural_complexity_score: Score | None = None
    text_layer_quality: Score | None = None
    audio_snr_db: float | None = Field(default=None, allow_inf_nan=False)


class ProcessingMetadata(OutputModel):
    """How the DOM was produced."""

    processing_tier: ProcessingTier = Field(description="The tier that really ran.")
    requested_tier: ProcessingTier
    page_count: int = Field(ge=0)
    layout_confidence: Score | None = None
    ocr_applied: bool | None = Field(
        default=None, description="Null when the engine was free to decide."
    )
    source: SourceInfo = Field(default_factory=SourceInfo)
    quality: DocumentQuality = Field(default_factory=DocumentQuality)
    engine_options: dict[str, str | list[str]] = Field(
        default_factory=dict,
        description="Options sent to docling-serve, for audit and replay.",
    )
    halt_reason: str | None = None
    unify_version: str


class DoclingDOM(OutputModel):
    """The document written to ``03-docling-dom/DoclingDOM.json``."""

    schema_version: str = SCHEMA_VERSION
    document_id: str
    trace_id: str
    source_track: SourceTrack
    processing_status: ProcessingStatus
    created_at: datetime
    metadata: ProcessingMetadata
    pages: list[PageDOM] = Field(default_factory=list)
    warnings: list[ProcessingWarning] = Field(default_factory=list)
