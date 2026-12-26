"""Working model between docling's output and the DoclingDOM.

The DOM is a contract and carries only what consumers need. Assembly also needs
docling's own references and layers, so it runs on these mutable classes and maps to
the contract at the end.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple

from foundry_unify.contracts.output import PageStatus, ParasiticType

if TYPE_CHECKING:
    from foundry_unify.contracts.output import ProcessingWarning, TableStructure

_PARASITIC_LAYERS = {
    "furniture": ParasiticType.OTHER,
    "background": ParasiticType.WATERMARK,
    "invisible": ParasiticType.HIDDEN,
}
_PARASITIC_LABELS = {
    "page_header": ParasiticType.PAGE_HEADER,
    "page_footer": ParasiticType.PAGE_FOOTER,
}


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
        parasitic_type (ParasiticType | None): Set when the element is page furniture.
        heading_path (tuple[str, ...]): Texts of the headings the element sits under.
        continues_from (ParsedElement | None): The paragraph this one continues.
        linked_ref (str | None): For a caption or footnote, docling's reference of the
            table or picture it belongs to.
        linked_to (ParsedElement | None): That table or picture, once found.
        is_comment (bool): A remark about the document, such as a reviewer's comment,
            rather than part of it.
        repeats_in_margin (bool): A line in a margin that stands there on a nearby page
            too, so it is not taken to begin or end a paragraph.
        split_from (ParsedElement | None): The part of the same docling item on an
            earlier page, when docling had joined the text across the page break.
            Across the end of a page range, where docling could not join, the
            paragraph it would have joined this one to.
    """

    ref: str
    label: str
    text: str
    box: Box | None = None
    layer: str = "body"
    heading_level: int | None = None
    table: TableStructure | None = None
    parasitic_type: ParasiticType | None = None
    heading_path: tuple[str, ...] = ()
    continues_from: ParsedElement | None = None
    linked_ref: str | None = None
    linked_to: ParsedElement | None = None
    is_comment: bool = False
    repeats_in_margin: bool = False
    split_from: ParsedElement | None = None

    @property
    def own_furniture(self) -> ParasiticType | None:
        """What docling's labels and layers alone say about the element.

        Returns:
            ParasiticType | None: The kind of furniture, hidden content or comment, or
                None when the element is part of the document.
        """
        if self.label in _PARASITIC_LABELS:
            return _PARASITIC_LABELS[self.label]
        if self.is_comment:
            return ParasiticType.COMMENT
        # #ASSUME: data-integrity: docling's Word backend files footnotes and
        # endnotes, which the author wrote, with the headers and footers.
        # #VERIFY: recheck when docling-serve is upgraded.
        if self.label == "footnote" and self.layer == "furniture":
            return None
        return _PARASITIC_LAYERS.get(self.layer)

    @property
    def is_parasitic(self) -> bool:
        """Whether the element is no part of what the document says.

        Returns:
            bool: True for page furniture, hidden content and comments.
        """
        return self.parasitic_type is not None or self.own_furniture is not None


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
        reading_order_confidence (float | None): How far the order can be trusted.
        engine_options (dict[str, str | list[str]] | None): What docling-serve was
            asked for, when this page's request differs from the document's.
    """

    page_number: int
    width: float | None = None
    height: float | None = None
    status: PageStatus = PageStatus.OK
    elements: list[ParsedElement] = field(default_factory=list)
    layout_confidence: float | None = None
    ocr_confidence: float | None = None
    parse_confidence: float | None = None
    reading_order_confidence: float | None = None
    engine_options: dict[str, str | list[str]] | None = None


@dataclass(slots=True)
class ParsedDocument:
    """All pages recovered for a document, possibly from several conversions.

    Attributes:
        pages (list[ParsedPage]): Pages in ascending order.
        warnings (list[ProcessingWarning]): Conditions met while parsing.
    """

    pages: list[ParsedPage] = field(default_factory=list)
    warnings: list[ProcessingWarning] = field(default_factory=list)
