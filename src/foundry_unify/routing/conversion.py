"""What to ask docling-serve for, independent of how the request is sent."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from foundry_unify.adapters.storage import ArtifactPath
    from foundry_unify.contracts.docling import ConvertResponse
    from foundry_unify.contracts.output import ProcessingTier, ProcessingWarning


@dataclass(frozen=True, slots=True)
class ConversionOptions:
    """docling-serve conversion options Unify controls.

    Attributes:
        do_ocr (bool): Run OCR on areas without a text layer.
        force_ocr (bool): Replace the text layer with OCR output.
        ocr_preset (str): OCR engine preset.
        ocr_lang (tuple[str, ...]): BCP-47 language tags; empty for the default.
        do_table_structure (bool): Recover table grids.
        table_mode (Literal["fast", "accurate"]): Table model variant.
        do_code_enrichment (bool): Run the code model on code blocks.
        do_formula_enrichment (bool): Run the formula model on equations.
        pipeline (Literal["standard", "vlm"]): docling-serve pipeline. The VLM one
            ignores the OCR, table and enrichment options.
        vlm_preset (str | None): VLM model preset; the server's default when None.
        page_range (tuple[int, int] | None): First and last page of a PDF to convert,
            starting at 1; None for the whole file.
        max_result_bytes (int | None): Largest result to accept, where that is less
            than the converter's own limit. Not sent to docling-serve.
    """

    do_ocr: bool = True
    force_ocr: bool = False
    ocr_preset: str = "auto"
    ocr_lang: tuple[str, ...] = ()
    do_table_structure: bool = True
    table_mode: Literal["fast", "accurate"] = "accurate"
    do_code_enrichment: bool = False
    do_formula_enrichment: bool = False
    pipeline: Literal["standard", "vlm"] = "standard"
    vlm_preset: str | None = None
    page_range: tuple[int, int] | None = None
    max_result_bytes: int | None = None


@dataclass(frozen=True, slots=True)
class ConversionUnit:
    """One file to convert.

    Attributes:
        source (ArtifactPath): Where the file is stored.
        options (ConversionOptions): How to convert it.
        page_number (int | None): For a page image, the page it shows in the original
            document, starting at 1. None when the file is the whole document.
        page_ranges (tuple[tuple[int, int], ...]): For a long PDF, the page ranges it
            is converted in, one request each; empty to convert the file whole.
    """

    source: ArtifactPath
    options: ConversionOptions
    page_number: int | None = None
    page_ranges: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True, slots=True)
class ConversionPlan:
    """Every conversion a document needs.

    Units run independently. When a page image and a whole document both cover a page,
    the page image wins, because Prepare-Doc has deskewed it.

    Attributes:
        units (tuple[ConversionUnit, ...]): Files to convert.
        requested_tier (ProcessingTier): Tier Prepare-Doc asked for.
        tier (ProcessingTier): Tier that will really run.
        ocr_applied (bool | None): Whether OCR runs; None when docling decides.
        warnings (tuple[ProcessingWarning, ...]): Conditions met while planning.
    """

    units: tuple[ConversionUnit, ...]
    requested_tier: ProcessingTier
    tier: ProcessingTier
    ocr_applied: bool | None = None
    warnings: tuple[ProcessingWarning, ...] = field(default=())


class DocumentConverter(Protocol):
    """Converts one file into a DoclingDocument.

    Implementations are synchronous and must be safe to call from several threads.
    """

    def convert(
        self, file_name: str, content: bytes, options: ConversionOptions
    ) -> ConvertResponse:
        """Convert one file and wait for the result.

        A ``failure`` status is returned, not raised, so that one bad page does not
        cost the rest of the document. Raising is reserved for the service itself
        failing: :class:`~foundry_unify.core.exceptions.APIError` with one of the
        ``DOCLING_*`` codes.

        Args:
            file_name (str): Name including the extension, which selects the format.
            content (bytes): File content.
            options (ConversionOptions): How to convert it.

        Returns:
            ConvertResponse: The validated response.
        """
        ...

    def check(self) -> None:
        """Raise if the service is unreachable or not ready."""
        ...
