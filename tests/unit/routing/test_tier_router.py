"""Tests for the choice of processing tier."""

from __future__ import annotations

import pytest

from foundry_unify.adapters.storage import ArtifactPath, Stage
from foundry_unify.contracts.document import DocumentMetadata
from foundry_unify.contracts.output import (
    ProcessingTier,
    ProcessingWarning,
    WarningCode,
)
from foundry_unify.routing.conversion import (
    ConversionOptions,
    ConversionPlan,
    ConversionUnit,
)
from foundry_unify.routing.tier_router import partly_standard, select_tier, use_vlm
from tests.support.fixtures import load_json


def _plan(*names: str) -> ConversionPlan:
    units = tuple(
        ConversionUnit(
            source=ArtifactPath("dev", "trace-1", Stage.SOURCE, name),
            options=ConversionOptions(),
        )
        for name in names
    )
    return ConversionPlan(
        units=units,
        requested_tier=ProcessingTier.VLM_ASSISTED,
        tier=ProcessingTier.STANDARD,
        warnings=(ProcessingWarning(code=WarningCode.TIER_FALLBACK, message="x"),),
    )


@pytest.mark.parametrize(
    "name", ["a.pdf", "a.PDF", "page_0000.png", "a.jpg", "a.jpeg", "a.tiff"]
)
def test_pdf_and_image_files_get_the_vlm_pipeline(name: str) -> None:
    plan = use_vlm(_plan(name), None)

    assert plan.tier is ProcessingTier.VLM_ASSISTED
    assert [unit.options.pipeline for unit in plan.units] == ["vlm"]
    assert plan.warnings == ()


@pytest.mark.parametrize(
    "names",
    [
        ("a.docx",),
        ("a.pptx",),
        ("a.xlsx",),
        ("a.html",),
        ("a.odt",),
        ("a",),
        ("a.docx", "page_0000.png"),
    ],
)
def test_a_format_without_a_vlm_pipeline_keeps_the_standard_plan(
    names: tuple[str, ...],
) -> None:
    standard = _plan(*names)

    plan = use_vlm(standard, "model-x")

    assert plan.units == standard.units
    assert plan.tier is ProcessingTier.STANDARD
    message = (
        "Tier vlm_assisted has no VLM pipeline for this file format; the standard "
        "tier ran."
    )
    assert [(w.code, w.message) for w in plan.warnings] == [
        (WarningCode.TIER_FALLBACK, message)
    ]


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


@pytest.mark.parametrize(
    ("pages", "subject"),
    [
        ([3], "Page 3 was"),
        ([2, 3, 4, 7, 9, 10], "Pages 2-4, 7, 9-10 were"),
        (list(range(1, 40, 2)), "Pages (20 of them) were"),
    ],
)
def test_the_pages_the_standard_pipeline_supplied_are_named(
    pages: list[int], subject: str
) -> None:
    vlm = use_vlm(_plan("a.pdf"), None)

    plan = partly_standard(vlm, pages)

    assert plan.tier is ProcessingTier.VLM_ASSISTED
    assert [(w.code, w.message.startswith(subject)) for w in plan.warnings] == [
        (WarningCode.TIER_FALLBACK, True)
    ]
