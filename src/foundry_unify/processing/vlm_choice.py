"""Chooses between the VLM pipeline's result and the standard pipeline's.

The VLM result is the one that was asked for, so it stays unless a standard run is
better without giving up text. Readable text is text that is not furniture.

1. The standard pipeline runs as well if the VLM run lost a page, or if at least half
   of the pages have no readable text.
2. Its result is used only if it loses no more pages than the VLM result, keeps on
   every page at least half the readable characters the VLM result has there, and has
   readable text on more pages, or on as many while converting more pages.
3. If the standard run fails, the VLM result is written in two cases: no VLM page
   failed and the standard task failed or was lost; or the failure is about the
   document and the VLM run converted at least one page. Any other failure is raised,
   so that nothing is written and a later attempt can do better.

Known limitations: the two results are never mixed, so a page that only the discarded
run read is lost; lost pages are counted, not matched; pictures are not compared.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Literal

from foundry_unify.contracts.output import PageStatus
from foundry_unify.core.errors import ErrorCode, policy_for
from foundry_unify.core.exceptions import ConversionTaskError
from foundry_unify.processing.docling_parser import readable_length
from foundry_unify.processing.parasitic import mark_furniture
from foundry_unify.processing.upstream_marks import apply_marks

if TYPE_CHECKING:
    from foundry_unify.core.exceptions import ProjectBaseError
    from foundry_unify.processing.parsed import ParsedDocument
    from foundry_unify.processing.upstream_marks import Mark

# Failures that the same file will meet again. A rejected request is not one: a
# gateway during a redeploy or a rotated key answers like that too.
_ABOUT_THE_DOCUMENT: Final = frozenset(
    {ErrorCode.CONVERSION_FAILED, ErrorCode.ARTIFACT_TOO_LARGE}
)


def reason_to_compare(
    vlm: ParsedDocument, marks: dict[int, list[Mark]]
) -> Literal["failed_pages", "textless_pages"] | None:
    """Say why the standard pipeline should run as well, if it should.

    Args:
        vlm (ParsedDocument): The merged VLM result. Its furniture is marked in place.
        marks (dict[int, list[Mark]]): Furniture that Prepare-Doc detected.

    Returns:
        Literal["failed_pages", "textless_pages"] | None: The reason, or None when the
            VLM result stands on its own.
    """
    readable = _readable(vlm, marks)
    if _lost(vlm):
        return "failed_pages"
    textless = sum(not count for count in readable.values())
    return "textless_pages" if 2 * textless >= len(readable) else None


def prefer_standard(
    standard: ParsedDocument, vlm: ParsedDocument, marks: dict[int, list[Mark]]
) -> bool:
    """Tell whether the standard result should replace the VLM result.

    Args:
        standard (ParsedDocument): The merged standard result.
        vlm (ParsedDocument): The merged VLM result.
        marks (dict[int, list[Mark]]): Furniture that Prepare-Doc detected.

    Returns:
        bool: True when it gets more of the document and gives up no text.
    """
    theirs, ours = _readable(standard, marks), _readable(vlm, marks)
    if _lost(standard) > _lost(vlm):
        return False
    if any(2 * theirs.get(number, 0) < count for number, count in ours.items()):
        return False
    return _reach(standard, theirs) > _reach(vlm, ours)


def vlm_stands_in(vlm: ParsedDocument, error: ProjectBaseError) -> bool:
    """Tell whether to write the VLM result after the standard run failed.

    Args:
        vlm (ParsedDocument): The merged VLM result.
        error (ProjectBaseError): What the standard run raised.

    Returns:
        bool: False when the error should be raised instead.
    """
    # #CRITICAL: data-integrity: writing ends the retries and may replace a fuller
    # DOM of an earlier attempt.
    # #VERIFY: with a page lost, only a failure the file would meet again counts.
    if not _lost(vlm) and isinstance(error, ConversionTaskError):
        return True
    converted = any(page.status is PageStatus.OK for page in vlm.pages)
    return converted and policy_for(error.error_code)[0] in _ABOUT_THE_DOCUMENT


def _readable(parsed: ParsedDocument, marks: dict[int, list[Mark]]) -> dict[int, int]:
    """Count the readable characters of each page, marking furniture first."""
    # #ASSUME: data-integrity: both passes start over from docling's labels, so
    # analyse_layout may repeat them on the result that is used.
    # #VERIFY: tests compare the flags after one and two rounds.
    mark_furniture(parsed.pages)
    apply_marks(parsed.pages, marks)
    return {page.page_number: readable_length(page) for page in parsed.pages}


def _lost(parsed: ParsedDocument) -> int:
    """Count the pages a conversion did not get."""
    return sum(page.status is PageStatus.FAILED for page in parsed.pages)


def _reach(parsed: ParsedDocument, readable: dict[int, int]) -> tuple[int, int]:
    """Measure how much of a document a conversion got; larger is better.

    Args:
        parsed (ParsedDocument): A merged conversion.
        readable (dict[int, int]): Its readable characters by page number.

    Returns:
        tuple[int, int]: Pages with readable text, then pages neither blank nor lost.
    """
    with_text = sum(count > 0 for count in readable.values())
    return with_text, sum(page.status is PageStatus.OK for page in parsed.pages)
