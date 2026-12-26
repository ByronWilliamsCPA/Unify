"""Chooses how deeply a document is processed."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Final

from foundry_unify.contracts.output import (
    ProcessingTier,
    ProcessingWarning,
    WarningCode,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from foundry_unify.contracts.document import DocumentMetadata
    from foundry_unify.routing.conversion import ConversionPlan

IMAGE_SUFFIXES: Final = frozenset(
    {".bmp", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".webp"}
)
"""Suffixes of the raster images that can be converted."""
# #ASSUME: external resources: docling-serve runs its VLM pipeline for PDF and image
# input only. Office and web formats keep their own parser whatever is asked for.
# The format is told by the suffix, so a PDF stored without one runs standard.
# #VERIFY: recheck when docling-serve is upgraded.
_VLM_SUFFIXES: Final = IMAGE_SUFFIXES | {".pdf"}
_VLM_FAILED: Final = "The VLM pipeline failed; the standard tier ran."
_MAX_LISTED_RANGES: Final = 10


@dataclass(frozen=True, slots=True)
class TierSelection:
    """The tier a document asked for and the one it gets.

    Attributes:
        requested (ProcessingTier): Tier Prepare-Doc asked for.
        effective (ProcessingTier): Tier that will really run.
        warnings (tuple[ProcessingWarning, ...]): Set when the two differ.
    """

    requested: ProcessingTier
    effective: ProcessingTier
    warnings: tuple[ProcessingWarning, ...] = ()


def select_tier(metadata: DocumentMetadata) -> TierSelection:
    """Pick the processing tier. Only the standard tier is available so far.

    Only an explicit tier counts. ``docling_params.pipeline`` and
    ``degradation_score`` are not consulted, because Prepare-Doc's router reads that
    score upside down: pristine documents ask for the VLM and unreadable ones do not.

    Args:
        metadata (DocumentMetadata): Prepare-Doc's description of the document.

    Returns:
        TierSelection: The requested and the effective tier.
    """
    requested = metadata.tier or ProcessingTier.STANDARD
    if requested is ProcessingTier.STANDARD:
        return TierSelection(requested=requested, effective=requested)
    warning = ProcessingWarning(
        code=WarningCode.TIER_FALLBACK,
        message=f"Tier {requested.value} is not available; the standard tier ran.",
    )
    return TierSelection(
        requested=requested,
        effective=ProcessingTier.STANDARD,
        warnings=(warning,),
    )


def use_vlm(plan: ConversionPlan, preset: str | None) -> ConversionPlan:
    """Turn a plan for the standard tier into one for ``vlm_assisted``.

    ``vlm_validated`` also gets this tier, with a warning, because comparing two
    pipelines is not built.

    Args:
        plan (ConversionPlan): A plan whose requested tier is above standard.
        preset (str | None): VLM preset of the deployment.

    Returns:
        ConversionPlan: The same files, converted with the VLM pipeline. When one of
            them has a format without that pipeline, the standard plan with a warning
            that says so.
    """
    # The options of a plan are recorded once for the whole document, so either every
    # file gets the VLM pipeline or none does.
    suffixes = {PurePosixPath(unit.source.name).suffix.lower() for unit in plan.units}
    if not suffixes <= _VLM_SUFFIXES:
        message = (
            f"Tier {plan.requested_tier.value} has no VLM pipeline for this file "
            "format; the standard tier ran."
        )
        return _with_fallback(plan, message)
    warnings = tuple(
        w for w in plan.warnings if w.code is not WarningCode.TIER_FALLBACK
    )
    if plan.requested_tier is ProcessingTier.VLM_VALIDATED:
        message = "Tier vlm_validated is not available; vlm_assisted ran."
        warnings = (*warnings, _fallback(message))
    # The VLM pipeline gets each file whole: it has not been tried with page ranges.
    units = tuple(
        replace(
            unit,
            options=replace(unit.options, pipeline="vlm", vlm_preset=preset),
            page_ranges=(),
        )
        for unit in plan.units
    )
    return replace(
        plan,
        units=units,
        tier=ProcessingTier.VLM_ASSISTED,
        ocr_applied=None,
        warnings=warnings,
    )


def vlm_failed(plan: ConversionPlan, message: str = _VLM_FAILED) -> ConversionPlan:
    """Say in a standard plan why it stands in for the VLM pipeline.

    Args:
        plan (ConversionPlan): The standard plan whose result is used.
        message (str): What happened to the VLM run.

    Returns:
        ConversionPlan: The plan with the reason for the fallback.
    """
    return _with_fallback(plan, message)


def keep_vlm(plan: ConversionPlan) -> ConversionPlan:
    """Say in a VLM plan that the standard pipeline could not improve on it.

    Args:
        plan (ConversionPlan): The VLM plan whose result is used.

    Returns:
        ConversionPlan: The plan with a warning about the failed standard run.
    """
    warning = ProcessingWarning(
        code=WarningCode.CONVERSION_ERROR,
        message="The standard pipeline failed; the VLM result was kept as it is.",
    )
    return replace(plan, warnings=(*plan.warnings, warning))


def partly_standard(plan: ConversionPlan, pages: Sequence[int]) -> ConversionPlan:
    """Say in a VLM plan which pages the standard pipeline supplied.

    Args:
        plan (ConversionPlan): The VLM plan, whose result supplies the other pages.
        pages (Sequence[int]): Numbers of the pages taken from the standard result,
            ascending and not empty.

    Returns:
        ConversionPlan: The plan with a warning that names those pages.
    """
    subject = "Page" if len(pages) == 1 else "Pages"
    verb = "was" if len(pages) == 1 else "were"
    message = (
        f"{subject} {_page_ranges(pages)} {verb} read by the standard pipeline, which "
        "got more than the VLM pipeline there."
    )
    return replace(plan, warnings=(*plan.warnings, _fallback(message)))


def _page_ranges(pages: Sequence[int]) -> str:
    """Write ascending page numbers as ranges, such as ``2-4, 7``."""
    ranges: list[list[int]] = []
    for number in pages:
        if ranges and number == ranges[-1][1] + 1:
            ranges[-1][1] = number
        else:
            ranges.append([number, number])
    if len(ranges) > _MAX_LISTED_RANGES:
        return f"({len(pages)} of them)"
    return ", ".join(
        str(first) if first == last else f"{first}-{last}" for first, last in ranges
    )


def _with_fallback(plan: ConversionPlan, message: str) -> ConversionPlan:
    """Replace a plan's tier warnings with one that gives this reason."""
    warnings = tuple(
        w for w in plan.warnings if w.code is not WarningCode.TIER_FALLBACK
    )
    return replace(plan, warnings=(*warnings, _fallback(message)))


def _fallback(message: str) -> ProcessingWarning:
    """Build a tier warning."""
    return ProcessingWarning(code=WarningCode.TIER_FALLBACK, message=message)
