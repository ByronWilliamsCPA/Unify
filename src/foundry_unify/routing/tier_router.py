"""Chooses how deeply a document is processed."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from foundry_unify.contracts.output import (
    ProcessingTier,
    ProcessingWarning,
    WarningCode,
)

if TYPE_CHECKING:
    from foundry_unify.contracts.document import DocumentMetadata
    from foundry_unify.routing.conversion import ConversionPlan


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
        ConversionPlan: The same files, converted with the VLM pipeline.
    """
    warnings = tuple(
        w for w in plan.warnings if w.code is not WarningCode.TIER_FALLBACK
    )
    if plan.requested_tier is ProcessingTier.VLM_VALIDATED:
        message = "Tier vlm_validated is not available; vlm_assisted ran."
        warnings = (*warnings, _fallback(message))
    units = tuple(
        replace(unit, options=replace(unit.options, pipeline="vlm", vlm_preset=preset))
        for unit in plan.units
    )
    return replace(
        plan,
        units=units,
        tier=ProcessingTier.VLM_ASSISTED,
        ocr_applied=None,
        warnings=warnings,
    )


def vlm_failed(plan: ConversionPlan) -> ConversionPlan:
    """Say in a standard plan that the VLM pipeline was tried and failed.

    Args:
        plan (ConversionPlan): The standard plan about to run instead.

    Returns:
        ConversionPlan: The plan with the reason for the fallback.
    """
    warnings = tuple(
        w for w in plan.warnings if w.code is not WarningCode.TIER_FALLBACK
    )
    message = "The VLM pipeline failed; the standard tier ran."
    return replace(plan, warnings=(*warnings, _fallback(message)))


def _fallback(message: str) -> ProcessingWarning:
    """Build a tier warning."""
    return ProcessingWarning(code=WarningCode.TIER_FALLBACK, message=message)
