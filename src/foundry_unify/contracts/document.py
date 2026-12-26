"""Input contract for the document track, ``DocumentMetadata.json``.

Three different shapes share this name upstream: the Pydantic class Prepare-Doc really
serializes, the prose contract the design spec was written against, and two JSON
schemas that match neither. The models below accept the first two and require only
``document_id``, because the real producer omits nearly everything else.

Values that decide routing are normalized here. A value nobody can interpret safely
takes its field's default rather than failing the document. The exceptions are the
identity fields, ``processing_status`` and lists longer than any real document's,
where a default would skip a check. A routing parameter that took its default this
way is remembered, so that the output can say it was not applied.
"""

from __future__ import annotations

from enum import StrEnum
from functools import cached_property
from typing import TYPE_CHECKING, Annotated, Final, Literal, cast

from pydantic import (
    AliasChoices,
    AliasPath,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    field_validator,
    model_validator,
)

from foundry_unify.contracts.output import ProcessingTier
from foundry_unify.contracts.values import valid_unicode

if TYPE_CHECKING:
    from pydantic import (
        ModelWrapValidatorHandler,
        ValidationInfo,
        ValidatorFunctionWrapHandler,
    )

MAX_PAGES: Final = 10_000
"""Largest document this service takes. Longer page lists are refused."""

HALTED_STATUSES = frozenset({"halted", "failed"})

_MAX_PAGE_KEY_LENGTH = 9
# Far more than a page of furniture boxes; the rest is ignored.
_MAX_DETECTED_ELEMENTS: Final = 500
# Far more than a scan of the largest page; a far larger number cannot be divided by.
_MAX_PIXELS: Final = 1_000_000
# A default would skip the identity or halted check, or hide a list past its limit.
_STRICT_FIELDS: Final = frozenset(
    {
        "document_id",
        "trace_id",
        "source_track",
        "processing_status",
        "pages",
        "page_type_map",
    }
)


class PdfType(StrEnum):
    """Prepare-Doc's classification of the whole PDF."""

    BORN_DIGITAL = "born_digital"
    IMAGE_ONLY = "image_only"
    HYBRID = "hybrid"


class PageKind(StrEnum):
    """Whether one page carries a usable text layer."""

    BORN_DIGITAL = "born_digital"
    SCANNED = "scanned"
    UNKNOWN = "unknown"


def _normalized(value: object) -> object:
    return value.strip().lower() if isinstance(value, str) else value


def _pdf_type_or_none(value: object) -> object:
    candidate = _normalized(value)
    return candidate if candidate in set(PdfType) else None


def _tier_or_none(value: object) -> object:
    candidate = _normalized(value)
    return candidate if candidate in set(ProcessingTier) else None


def _score_or_none(value: object) -> object:
    """Drop anything that is not a number between 0 and 1.

    Args:
        value (object): The raw JSON value.

    Returns:
        object: The value when it is a usable score, otherwise None.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    # Comparisons alone reject NaN and infinity, and unlike math.isfinite they also
    # take an integer that no float can hold.
    return value if 0.0 <= value <= 1.0 else None


def _within_page_limit(value: object) -> object:
    """Refuse a page map too long for any document this service takes.

    Pydantic checks every value of a dictionary before its length and keeps an error
    for each bad one, so the length is checked here first.

    Args:
        value (object): The raw JSON value.

    Returns:
        object: The value, unchanged.

    Raises:
        ValueError: If it is a list or object with more than MAX_PAGES entries.
    """
    if (
        isinstance(value, list | dict)
        and len(cast("list[object] | dict[str, object]", value)) > MAX_PAGES
    ):
        msg = f"more than {MAX_PAGES} entries"
        raise ValueError(msg)
    return cast("object", value)


def _page_map_or_none(value: object) -> object:
    """Keep the usable entries of ``page_type_map``.

    Args:
        value (object): The raw JSON value.

    Returns:
        object: The map or list with unusable entries dropped or blanked, or None
            when it is neither.
    """
    _within_page_limit(value)
    if isinstance(value, dict):
        entries = cast("dict[str, object]", value)
        return {key: kind for key, kind in entries.items() if isinstance(kind, str)}
    if isinstance(value, list):
        # A list's positions are page indexes, so an unusable entry keeps its place.
        return [
            kind if isinstance(kind, str) else ""
            for kind in cast("list[object]", value)
        ]
    return None


def _page_list(value: object) -> object:
    """Keep one entry per page, blank where the entry is unusable.

    Args:
        value (object): The raw JSON value.

    Returns:
        object: A list of objects, empty when the value is not a list.
    """
    if not isinstance(value, list):
        return []
    entries = cast("list[object]", _within_page_limit(cast("object", value)))
    pages: list[object] = [e if isinstance(e, dict) else {} for e in entries]
    return pages


OptionalScore = Annotated[float | None, BeforeValidator(_score_or_none)]


class DocumentInputModel(BaseModel):
    """Base for document input models.

    Unknown fields are ignored. A null is treated like an absent field, since the
    producer omits nulls while its published examples spell them out. Text is made
    safe to write back, because some of it ends up in the output.
    """

    model_config = ConfigDict(
        extra="ignore", populate_by_name=True, hide_input_in_errors=True
    )

    @model_validator(mode="before")
    @classmethod
    def _clean(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        fields = cast("dict[str, object]", data)
        return {
            key: valid_unicode(value) if isinstance(value, str) else value
            for key, value in fields.items()
            if value is not None
        }


class TolerantInputModel(DocumentInputModel):
    """An input model whose unusable optional values take their defaults."""

    @field_validator("*", mode="wrap")
    @classmethod
    def _default_when_unusable(
        cls,
        value: object,
        handler: ValidatorFunctionWrapHandler,
        info: ValidationInfo,
    ) -> object:
        try:
            return cast("object", handler(value))
        except ValueError:  # pydantic's ValidationError is one
            name = info.field_name or ""
            if name in _STRICT_FIELDS:
                raise
            return cast(
                "object", cls.model_fields[name].get_default(call_default_factory=True)
            )


class DoclingRoutingParams(DocumentInputModel):
    """Docling settings pre-computed by Prepare-Doc.

    :mod:`foundry_unify.routing.docling_options` maps these to docling-serve options.
    An unusable value takes its default, as in a :class:`TolerantInputModel`, and its
    field is named in ``unreadable``. A null or absent value is not unusable.
    """

    pipeline: Annotated[str, BeforeValidator(_normalized)] = "standard"
    vlm_model: str | None = None
    ocr_enabled: bool = True
    ocr_force: bool = False
    ocr_engine: str = "auto"
    ocr_lang: str | None = None
    psm: int | None = None
    tables_enabled: bool = True
    table_mode: Annotated[Literal["fast", "accurate"], BeforeValidator(_normalized)] = (
        "accurate"
    )
    enrich_code: bool = False
    enrich_formula: bool = False
    page_batch_size: int | None = None

    _unreadable: tuple[str, ...] = PrivateAttr(default=())

    @model_validator(mode="wrap")
    @classmethod
    def _default_when_unusable(
        cls,
        data: object,
        handler: ModelWrapValidatorHandler[DoclingRoutingParams],
    ) -> DoclingRoutingParams:
        try:
            return handler(data)
        except ValidationError as exc:
            # Only the names of the fields are taken from the error, never a value.
            unusable = {str(error["loc"][0]) for error in exc.errors() if error["loc"]}
            if not unusable or not isinstance(data, dict):
                raise
        fields = cast("dict[str, object]", data)
        kept = {name: value for name, value in fields.items() if name not in unusable}
        params: DoclingRoutingParams = handler(kept)
        params._unreadable = tuple(n for n in cls.model_fields if n in unusable)
        return params

    @property
    def unreadable(self) -> tuple[str, ...]:
        """Fields whose values could not be read and took their defaults.

        Returns:
            tuple[str, ...]: Field names, in the order the model declares them.
        """
        return self._unreadable


class DetectedElement(DocumentInputModel):
    """One element Prepare-Doc found on a page image.

    Only what marks page furniture is read. ``bbox`` is ``[x, y, width, height]`` in
    pixels of that image.
    """

    element_type: str = Field(
        default="", validation_alias=AliasChoices("element_type", "category")
    )
    bbox: tuple[float, float, float, float] | None = None
    is_parasitic: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            AliasPath("classifications", "is_parasitic"), "is_parasitic"
        ),
    )
    parasitic_type: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            AliasPath("classifications", "parasitic_type"), "parasitic_type"
        ),
    )


def _detected_elements(value: object) -> list[DetectedElement]:
    """Keep the entries that can be read. They only refine the output."""
    if not isinstance(value, list):
        return []
    elements: list[DetectedElement] = []
    for entry in cast("list[object]", value)[:_MAX_DETECTED_ELEMENTS]:
        try:
            elements.append(DetectedElement.model_validate(entry))
        except ValidationError:
            continue
    return elements


class PageMetadata(TolerantInputModel):
    """One page as Prepare-Doc saw it. ``page_index`` starts at 0."""

    page_index: int | None = Field(default=None, ge=0)
    width_px: int | None = Field(
        default=None,
        gt=0,
        le=_MAX_PIXELS,
        validation_alias=AliasChoices("width_px", AliasPath("dimensions", "width_px")),
    )
    height_px: int | None = Field(
        default=None,
        gt=0,
        le=_MAX_PIXELS,
        validation_alias=AliasChoices(
            "height_px", AliasPath("dimensions", "height_px")
        ),
    )
    corrected_image_path: str | None = None
    detected_elements: Annotated[
        list[DetectedElement], BeforeValidator(_detected_elements)
    ] = Field(
        default_factory=list,
        validation_alias=AliasChoices("detected_elements", "elements"),
    )


class DocumentMetadata(TolerantInputModel):
    """The document track envelope."""

    document_id: str
    trace_id: str | None = None
    source_track: str | None = None
    file_name: str | None = None
    source_mime: str | None = Field(
        default=None, validation_alias=AliasChoices("source_mime", "source_mime_type")
    )
    num_pages: int | None = Field(
        default=None, ge=0, validation_alias=AliasChoices("num_pages", "page_count")
    )
    pdf_type: Annotated[PdfType | None, BeforeValidator(_pdf_type_or_none)] = None
    page_type_map: Annotated[
        dict[str, str] | list[str] | None, BeforeValidator(_page_map_or_none)
    ] = None

    tier: Annotated[ProcessingTier | None, BeforeValidator(_tier_or_none)] = Field(
        default=None,
        validation_alias=AliasChoices(
            AliasPath("processing_recommendation", "tier"), "tier"
        ),
    )
    docling_params: DoclingRoutingParams | None = None

    pre_ocr_risk: OptionalScore = Field(
        default=None,
        validation_alias=AliasChoices(
            "pre_ocr_risk", AliasPath("quality_assessment", "pre_ocr_risk")
        ),
    )
    degradation_score: OptionalScore = Field(
        default=None,
        validation_alias=AliasChoices(
            AliasPath("quality_assessment", "degradation_score"),
            AliasPath("dqs", "degradation_score"),
        ),
    )
    structural_complexity_score: OptionalScore = Field(
        default=None,
        validation_alias=AliasChoices(
            AliasPath("quality_assessment", "structural_complexity_score"),
            AliasPath("dqs", "structural_complexity_score"),
        ),
    )
    text_layer_quality: OptionalScore = None

    processing_status: Annotated[str, BeforeValidator(_normalized)] = "completed"
    failure_reason: str | None = None
    pages: Annotated[list[PageMetadata], BeforeValidator(_page_list)] = Field(
        default_factory=list, max_length=MAX_PAGES
    )

    _routing_unreadable: bool = PrivateAttr(default=False)

    @model_validator(mode="wrap")
    @classmethod
    def _note_unreadable_routing(
        cls,
        data: object,
        handler: ModelWrapValidatorHandler[DocumentMetadata],
    ) -> DocumentMetadata:
        document: DocumentMetadata = handler(data)
        if isinstance(data, dict):
            sent = cast("dict[str, object]", data).get("docling_params")
            document._routing_unreadable = (
                sent is not None and document.docling_params is None
            )
        return document

    @property
    def routing_unreadable(self) -> bool:
        """Whether ``docling_params`` was sent but could not be read at all.

        Returns:
            bool: True when ``docling_params`` is None although a value was there.
        """
        return self._routing_unreadable

    @property
    def is_halted(self) -> bool:
        """Whether Prepare-Doc gave up on the document, as it does when encrypted.

        Returns:
            bool: True when no content can be expected.
        """
        return self.processing_status in HALTED_STATUSES

    @property
    def page_total(self) -> int | None:
        """Number of pages the producer reported.

        Returns:
            int | None: The count, or None when the producer gave no hint.
        """
        if self.num_pages is not None:
            return self.num_pages
        return len(self.pages) or None

    def page_kind(self, page_number: int) -> PageKind:
        """Classify one page, preferring the per-page map over the PDF type.

        Args:
            page_number (int): Page number starting at 1.

        Returns:
            PageKind: The page's kind, or UNKNOWN when nothing describes it.
        """
        mapped = self._mapped_kind(page_number - 1)
        if mapped is not None:
            return mapped
        if self.pdf_type is PdfType.BORN_DIGITAL:
            return PageKind.BORN_DIGITAL
        if self.pdf_type is PdfType.IMAGE_ONLY:
            return PageKind.SCANNED
        return PageKind.UNKNOWN

    @cached_property
    def _page_entries(self) -> dict[int, str]:
        """``page_type_map`` keyed by number, parsed once per document.

        Returns:
            dict[int, str]: Entries whose key is a plausible page number.
        """
        if isinstance(self.page_type_map, list):
            return dict(enumerate(self.page_type_map))
        # int() refuses very long digit strings, so the length is checked first.
        return {
            int(key): value
            for key, value in (self.page_type_map or {}).items()
            if len(key) <= _MAX_PAGE_KEY_LENGTH and key.strip().isdecimal()
        }

    @cached_property
    def _page_map_is_one_based(self) -> bool:
        """Whether the map's keys can only count from 1. Decided once per document.

        No upstream document defines the map's key base, so 0-based is assumed unless
        the keys rule it out.

        Returns:
            bool: True when key 0 is missing and the highest key is the page count.
        """
        # #ASSUME: data-integrity: page_type_map keys are 0-based unless key 0 is
        # missing and the highest key equals the page count.
        # #VERIFY: confirm the base with Prepare-Doc once its Stage 0 router ships.
        entries = self._page_entries
        return bool(entries) and 0 not in entries and max(entries) == self.page_total

    def _mapped_kind(self, page_index: int) -> PageKind | None:
        """Look a page up in ``page_type_map``.

        Args:
            page_index (int): Page index starting at 0.

        Returns:
            PageKind | None: The mapped kind, or None when the map says nothing.
        """
        if self._page_map_is_one_based:
            page_index += 1
        value = self._page_entries.get(page_index)
        if value is None:
            return None
        normalized = value.strip().lower()
        if normalized in {PageKind.SCANNED, PdfType.IMAGE_ONLY}:
            return PageKind.SCANNED
        if normalized == PageKind.BORN_DIGITAL:
            return PageKind.BORN_DIGITAL
        return PageKind.UNKNOWN
