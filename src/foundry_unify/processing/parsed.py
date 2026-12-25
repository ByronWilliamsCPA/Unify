"""Working model between docling's output and the DoclingDOM.

The DOM is a contract and carries only what consumers need. Assembly also needs
docling's own references and layers, so it runs on these mutable classes and maps to
the contract at the end.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple

from foundry_unify.contracts.output import PageStatus

if TYPE_CHECKING:
    from foundry_unify.contracts.output import ProcessingWarning, TableStructure

_PARASITIC_LAYERS = frozenset({"furniture", "background", "invisible"})
_PARASITIC_LABELS = frozenset({"page_header", "page_footer"})


class Box(NamedTuple):
    """A box in PDF points with a top-left origin, where left < right, top < bottom."""

    left: float
    top: float
    right: float
    bottom: float


@dataclass(slots=True)
class ParsedElement:
    """One docling item placed on one page.

    Attributes:
        ref (str): JSON pointer into the DoclingDocument, such as ``#/texts/3``.
        label (str): docling's label, such as ``section_header``.
        text (str): Text content; a Markdown rendering for tables.
        box (Box | None): Position, or None when docling gave none it could stand by.
        layer (str): docling's content layer: ``body``, ``furniture`` or another.
        heading_level (int | None): Level of a heading, starting at 1.
        table (TableStructure | None): Grid of a table or of a chart's data.
        is_comment (bool): A remark about the document, such as a reviewer's comment,
            rather than part of it.
    """

    ref: str
    label: str
    text: str
    box: Box | None = None
    layer: str = "body"
    heading_level: int | None = None
    table: TableStructure | None = None
    is_comment: bool = False

    @property
    def is_parasitic(self) -> bool:
        """Whether the element is no part of what the document says.

        Returns:
            bool: True for page furniture, hidden content and comments.
        """
        # #ASSUME: data-integrity: docling's Word backend files footnotes and
        # endnotes, which the author wrote, with the headers and footers.
        # #VERIFY: recheck when docling-serve is upgraded.
        footnote = self.label == "footnote" and self.layer == "furniture"
        return (
            self.is_comment
            or self.label in _PARASITIC_LABELS
            or (self.layer in _PARASITIC_LAYERS and not footnote)
        )


@dataclass(slots=True)
class ParsedPage:
    """One page, with elements in docling's reading order.

    Attributes:
        page_number (int): Page number in the original document, starting at 1.
        width (float | None): Page width in points.
        height (float | None): Page height in points.
        status (PageStatus): Whether the page was converted.
        elements (list[ParsedElement]): Elements in reading order.
        layout_confidence (float | None): docling's layout score.
        ocr_confidence (float | None): docling's OCR score.
        parse_confidence (float | None): docling's text layer score.
    """

    page_number: int
    width: float | None = None
    height: float | None = None
    status: PageStatus = PageStatus.OK
    elements: list[ParsedElement] = field(default_factory=list)
    layout_confidence: float | None = None
    ocr_confidence: float | None = None
    parse_confidence: float | None = None


@dataclass(slots=True)
class ParsedDocument:
    """All pages recovered for a document, possibly from several conversions.

    Attributes:
        pages (list[ParsedPage]): Pages in ascending order.
        warnings (list[ProcessingWarning]): Conditions met while parsing.
    """

    pages: list[ParsedPage] = field(default_factory=list)
    warnings: list[ProcessingWarning] = field(default_factory=list)
