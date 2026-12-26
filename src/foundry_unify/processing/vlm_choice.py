"""Combines the VLM pipeline's result with the standard pipeline's.

The VLM result is the one that was asked for, so its pages stay unless the standard
pipeline clearly read them better. Readable text is text that is not furniture.

1. The standard pipeline runs as well if the VLM run lost a page, or if at least half
   of the pages have no readable text.
2. The two are combined page by page. The standard page is used if it was converted
   and the VLM page was not, or it has more than twice the readable characters of the
   VLM page, or neither has any and only the VLM page is blank.
3. If the standard run fails, the VLM result is written only if the failure is about
   the document and the VLM run converted at least one page. Any other failure is
   raised, so that nothing is written and a later attempt can do better.

Known limitations: a VLM page that is wrong but long enough is kept, pictures are not
compared, and a document that the VLM pipeline read as pictures only is not written
while the standard pipeline keeps failing for another reason.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Literal

from foundry_unify.contracts.output import PageStatus
from foundry_unify.core.errors import ErrorCode, policy_for
from foundry_unify.processing.docling_parser import combine_pages, readable_length
from foundry_unify.processing.parasitic import mark_furniture
from foundry_unify.processing.upstream_marks import apply_marks

if TYPE_CHECKING:
    from foundry_unify.core.exceptions import ProjectBaseError
    from foundry_unify.processing.parsed import ParsedDocument, ParsedPage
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
    _mark(vlm, marks)
    if any(page.status is PageStatus.FAILED for page in vlm.pages):
        return "failed_pages"
    textless = sum(not readable_length(page) for page in vlm.pages)
    return "textless_pages" if 2 * textless >= len(vlm.pages) else None


def combine(
    vlm: ParsedDocument, standard: ParsedDocument, marks: dict[int, list[Mark]]
) -> tuple[ParsedDocument, list[int]]:
    """Take the standard conversion of each page that it read better.

    Args:
        vlm (ParsedDocument): The merged VLM result.
        standard (ParsedDocument): The merged standard result. Its furniture is marked
            in place.
        marks (dict[int, list[Mark]]): Furniture that Prepare-Doc detected.

    Returns:
        tuple[ParsedDocument, list[int]]: The document, and the numbers of the pages
            that came from the standard result.
    """
    _mark(standard, marks)
    return combine_pages(vlm, standard, _read_better)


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
    # #VERIFY: only a failure that the same file would meet again counts.
    converted = any(page.status is PageStatus.OK for page in vlm.pages)
    return converted and policy_for(error.error_code)[0] in _ABOUT_THE_DOCUMENT


def _mark(parsed: ParsedDocument, marks: dict[int, list[Mark]]) -> None:
    """Flag the furniture, so that it is not counted as readable text."""
    # #ASSUME: data-integrity: both passes start over from docling's labels, so
    # analyse_layout may repeat them on the pages that are used.
    # #VERIFY: tests compare the flags after one and two rounds.
    mark_furniture(parsed.pages)
    apply_marks(parsed.pages, marks)


def _read_better(standard: ParsedPage, vlm: ParsedPage) -> bool:
    """Tell whether the standard conversion of a page should replace the VLM one."""
    if standard.status is PageStatus.FAILED:
        return False
    if vlm.status is PageStatus.FAILED:
        return True
    theirs, ours = readable_length(standard), readable_length(vlm)
    if theirs or ours:
        return theirs > 2 * ours
    return vlm.status is PageStatus.BLANK and standard.status is PageStatus.OK
