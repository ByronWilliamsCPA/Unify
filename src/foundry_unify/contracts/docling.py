"""The parts of a docling-serve response Unify reads.

Checked against genuine docling-serve 1.43 responses. ``json_content`` is a
serialized ``DoclingDocument`` and stays a plain mapping here:
:mod:`foundry_unify.processing.docling_parser` walks it. Parsing it with
``docling-core`` instead would reject any document written by a newer server than the
installed library, so a server upgrade could stop the pipeline.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class DoclingResponseModel(BaseModel):
    """Base for response models: unknown fields are ignored."""

    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)


class ExportedDocument(DoclingResponseModel):
    """The converted document in the formats that were requested."""

    json_content: dict[str, object] | None = None


class ConversionIssue(DoclingResponseModel):
    """One entry of the response's ``errors`` list."""

    component_type: str | None = None
    module_name: str | None = None
    error_message: str = ""
    category: str | None = None
    page_no: int | None = None


class PageScores(DoclingResponseModel):
    """docling's own quality scores for a page. All are null when unmeasured."""

    parse_score: float | None = None
    layout_score: float | None = None
    ocr_score: float | None = None


class ConfidenceReport(DoclingResponseModel):
    """Quality scores, keyed by page number as a string."""

    pages: dict[str, PageScores] = Field(default_factory=dict)


class ConvertResponse(DoclingResponseModel):
    """Body of ``GET /v1/result/{task_id}`` for a single JSON conversion.

    ``wire_bytes`` is not part of the body: the client sets it to the body's size.
    """

    document: ExportedDocument = Field(default_factory=ExportedDocument)
    status: str
    errors: list[ConversionIssue] = Field(default_factory=list)
    confidence: ConfidenceReport | None = None
    wire_bytes: int = 0


class JoinedResponse(ConvertResponse):
    """The results of consecutive page ranges, joined into one.

    :mod:`foundry_unify.routing.page_ranges` builds it. A response read from
    docling-serve is never one, so nothing the server sends can set
    ``continuations``.

    Attributes:
        continuations (dict[str, str]): For each paragraph that opens a range and that
            docling would have joined to an earlier one, had both been converted
            together: its reference, and the reference of that earlier paragraph.
    """

    continuations: dict[str, str] = Field(default_factory=dict)
