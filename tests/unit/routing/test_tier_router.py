"""Tests for the choice of processing tier."""

from __future__ import annotations

import pytest

from foundry_unify.contracts.document import DocumentMetadata
from foundry_unify.contracts.output import ProcessingTier, WarningCode
from foundry_unify.routing.tier_router import select_tier
from tests.support.fixtures import load_json


@pytest.mark.parametrize("tier", ["vlm_assisted", "vlm_validated"])
def test_unavailable_tier_falls_back_and_says_so(tier: str) -> None:
    metadata = DocumentMetadata.model_validate(
        {"document_id": "d", "processing_recommendation": {"tier": tier}}
    )

    selection = select_tier(metadata)

    assert selection.requested == tier
    assert selection.effective is ProcessingTier.STANDARD
    assert [warning.code for warning in selection.warnings] == [
        WarningCode.TIER_FALLBACK
    ]
    assert tier in selection.warnings[0].message


@pytest.mark.parametrize(
    "recommendation", [{}, {"tier": "standard"}, {"tier": "made_up"}]
)
def test_standard_runs_silently_unless_another_tier_was_named(
    recommendation: dict[str, str],
) -> None:
    metadata = DocumentMetadata.model_validate(
        {"document_id": "d", "processing_recommendation": recommendation}
    )

    selection = select_tier(metadata)

    assert selection.requested is ProcessingTier.STANDARD
    assert selection.effective is ProcessingTier.STANDARD
    assert selection.warnings == ()


def test_vlm_pipeline_from_the_inverted_upstream_score_is_not_a_request() -> None:
    metadata = DocumentMetadata.model_validate(load_json("document/born_digital.json"))
    assert metadata.docling_params is not None
    assert metadata.docling_params.pipeline == "vlm"

    selection = select_tier(metadata)

    assert selection.requested is ProcessingTier.STANDARD
    assert selection.warnings == ()
