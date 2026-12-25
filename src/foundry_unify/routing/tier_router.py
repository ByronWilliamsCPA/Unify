"""Chooses how deeply a document is processed."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from foundry_unify.contracts.output import (
    ProcessingTier,
    ProcessingWarning,
    WarningCode,
)

if TYPE_CHECKING:
    from foundry_unify.contracts.document import DocumentMetadata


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
