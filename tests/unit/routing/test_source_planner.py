"""Tests for choosing which stored files cover a document."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from foundry_unify.adapters.storage import ArtifactPath, Stage
from foundry_unify.contracts.document import DocumentMetadata
from foundry_unify.contracts.output import ProcessingTier, WarningCode
from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import ResourceNotFoundError, ValidationError
from foundry_unify.routing.conversion import ConversionOptions
from foundry_unify.routing.source_planner import StageListing, plan_conversion

if TYPE_CHECKING:
    from foundry_unify.routing.conversion import ConversionPlan

OCR_OFF = ConversionOptions(do_ocr=False)
ORIGINAL = ("00-source/report.pdf", None)


def make_plan(
    fields: dict[str, Any],
    *,
    source: tuple[str, ...] = ("report.pdf",),
    preprocessed: tuple[str, ...] = (),
    options: ConversionOptions | None = None,
) -> ConversionPlan:
    return plan_conversion(
        DocumentMetadata.model_validate(
            {"document_id": "doc-1", "file_name": "report.pdf"} | fields
        ),
        StageListing(ArtifactPath("dev", "t-1", Stage.SOURCE), source),
        StageListing(ArtifactPath("dev", "t-1", Stage.PREPROCESSED), preprocessed),
        options or ConversionOptions(),
    )


def files(plan: ConversionPlan) -> list[tuple[str, int | None]]:
    return [
        (unit.source.key.removeprefix("t-1/"), unit.page_number) for unit in plan.units
    ]


def codes(plan: ConversionPlan) -> list[WarningCode]:
    return [warning.code for warning in plan.warnings]


def scan(*pages: str) -> dict[str, Any]:
    """Describe a scan whose pages name these corrected images."""
    return {
        "pdf_type": "image_only",
        "num_pages": len(pages),
        "pages": [
            {"page_index": index, "corrected_image_path": path}
            for index, path in enumerate(pages)
        ],
    }


@pytest.mark.parametrize(
    ("options", "ocr_applied"),
    [
        (ConversionOptions(), None),
        (OCR_OFF, False),
        (ConversionOptions(force_ocr=True), True),
    ],
)
def test_born_digital_converts_the_original_with_the_given_options(
    options: ConversionOptions, ocr_applied: bool | None
) -> None:
    plan = make_plan(
        {"pdf_type": "born_digital", "num_pages": 1},
        preprocessed=("page_0000.png",),
        options=options,
    )

    assert files(plan) == [ORIGINAL]
    assert plan.units[0].options == options
    assert plan.ocr_applied is ocr_applied
    assert plan.warnings == ()


def test_unclassified_document_converts_the_original() -> None:
    plan = make_plan({"num_pages": 2}, preprocessed=("page_0000.png", "page_0001.png"))

    assert files(plan) == [ORIGINAL]
    assert plan.units[0].options.do_ocr is True
    assert plan.ocr_applied is None
    assert plan.warnings == ()


def test_scan_with_every_page_image_converts_only_the_images() -> None:
    plan = make_plan(
        {"pdf_type": "image_only", "num_pages": 2},
        preprocessed=("DocumentMetadata.json", "page_0000.png", "page_0001.png"),
        options=OCR_OFF,
    )

    assert files(plan) == [
        ("01-preprocessed/page_0000.png", 1),
        ("01-preprocessed/page_0001.png", 2),
    ]
    assert all(unit.options.do_ocr for unit in plan.units)
    assert plan.ocr_applied is True
    assert codes(plan) == [WarningCode.ROUTING_PARAM_NOT_APPLIED]
    assert "ocr_enabled" in plan.warnings[0].message


def test_scan_never_needs_the_original_when_the_images_are_complete() -> None:
    plan = make_plan(
        {"pdf_type": "image_only", "num_pages": 1},
        source=("a.pdf", "b.pdf"),
        preprocessed=("page_0000.png",),
    )

    assert files(plan) == [("01-preprocessed/page_0000.png", 1)]


@pytest.mark.parametrize(
    "preprocessed", [(), ("page_0000.png", "page_0002.png"), ("elements/x.png",)]
)
def test_scan_with_missing_images_runs_ocr_on_the_original(
    preprocessed: tuple[str, ...],
) -> None:
    plan = make_plan(
        {"pdf_type": "image_only", "num_pages": 3},
        preprocessed=preprocessed,
        options=OCR_OFF,
    )

    assert files(plan) == [ORIGINAL]
    assert plan.units[0].options.do_ocr is True
    assert codes(plan) == [
        WarningCode.ROUTING_PARAM_NOT_APPLIED,
        WarningCode.PAGE_IMAGES_INCOMPLETE,
    ]


def test_scan_of_unknown_length_runs_ocr_on_the_original() -> None:
    plan = make_plan(
        {"pdf_type": "image_only"}, preprocessed=("page_0000.png",), options=OCR_OFF
    )

    assert files(plan) == [ORIGINAL]
    assert plan.units[0].options.do_ocr is True


HYBRID = {
    "pdf_type": "hybrid",
    "num_pages": 3,
    "page_type_map": {"0": "born_digital", "1": "scanned", "2": "scanned"},
}


def test_hybrid_adds_images_for_the_scanned_pages_only() -> None:
    plan = make_plan(
        HYBRID, preprocessed=("page_0000.png", "page_0001.png", "page_0002.png")
    )

    assert files(plan) == [
        ORIGINAL,
        ("01-preprocessed/page_0001.png", 2),
        ("01-preprocessed/page_0002.png", 3),
    ]
    assert plan.ocr_applied is True
    assert plan.warnings == ()


def test_hybrid_uses_the_images_it_has_and_reports_the_rest() -> None:
    plan = make_plan(HYBRID, preprocessed=("page_0001.png",), options=OCR_OFF)

    assert files(plan) == [ORIGINAL, ("01-preprocessed/page_0001.png", 2)]
    assert plan.units[0].options.do_ocr is True
    assert codes(plan) == [
        WarningCode.ROUTING_PARAM_NOT_APPLIED,
        WarningCode.PAGE_IMAGES_INCOMPLETE,
    ]
    assert "1 of 2" in plan.warnings[1].message


@pytest.mark.parametrize(
    "fields",
    [
        {"num_pages": 2},
        {"num_pages": 3, "page_type_map": {"0": "born_digital", "1": "born_digital"}},
        {},
    ],
    ids=["no-map", "partial-map", "unknown-length"],
)
def test_hybrid_with_unclassified_pages_is_read_with_ocr(
    fields: dict[str, Any],
) -> None:
    plan = make_plan({"pdf_type": "hybrid"} | fields, options=OCR_OFF)

    assert files(plan) == [ORIGINAL]
    assert plan.units[0].options.do_ocr is True
    assert plan.units[0].options.force_ocr is False
    # docling-serve now decides, area by area, where OCR is needed.
    assert plan.ocr_applied is None
    assert codes(plan) == [WarningCode.ROUTING_PARAM_NOT_APPLIED]


def test_hybrid_known_to_be_born_digital_throughout_keeps_ocr_off() -> None:
    plan = make_plan(
        {
            "pdf_type": "hybrid",
            "num_pages": 2,
            "page_type_map": {"0": "born_digital", "1": "born_digital"},
        },
        options=OCR_OFF,
    )

    assert plan.ocr_applied is False
    assert plan.warnings == ()


def test_pages_mapped_as_scanned_count_when_the_pdf_type_is_absent() -> None:
    plan = make_plan(
        {"num_pages": 2, "page_type_map": {"1": "scanned"}},
        preprocessed=("page_0000.png", "page_0001.png"),
        options=OCR_OFF,
    )

    assert files(plan) == [ORIGINAL, ("01-preprocessed/page_0001.png", 2)]
    assert all(unit.options.do_ocr for unit in plan.units)


def test_images_are_found_in_the_directory_named_after_the_request() -> None:
    plan = plan_conversion(
        DocumentMetadata.model_validate(
            {"document_id": "made-up", "pdf_type": "image_only", "num_pages": 1}
        ),
        StageListing(ArtifactPath("dev", "t-1", Stage.SOURCE), ("report.pdf",)),
        StageListing(
            ArtifactPath("dev", "t-1", Stage.PREPROCESSED),
            ("page_0000.png", "doc-1/page_0000.png"),
            own_directory="doc-1",
        ),
        ConversionOptions(),
    )

    assert files(plan) == [("01-preprocessed/doc-1/page_0000.png", 1)]


@pytest.mark.parametrize("pdf_type", ["born_digital", "hybrid", None])
def test_missing_original_is_replaced_by_a_complete_set_of_images(
    pdf_type: str | None,
) -> None:
    plan = make_plan(
        {"pdf_type": pdf_type, "num_pages": 2},
        source=(),
        preprocessed=("page_0000.png", "page_0001.png"),
    )

    assert [page for _, page in files(plan)] == [1, 2]


@pytest.mark.parametrize("preprocessed", [(), ("page_0000.png",)])
@pytest.mark.parametrize("pdf_type", ["born_digital", "image_only", "hybrid", None])
def test_nothing_to_convert_is_an_error(
    pdf_type: str | None, preprocessed: tuple[str, ...]
) -> None:
    with pytest.raises(ResourceNotFoundError) as caught:
        make_plan(
            {"pdf_type": pdf_type, "num_pages": 2},
            source=(".keep",),
            preprocessed=preprocessed,
        )

    assert caught.value.error_code == ErrorCode.ARTIFACT_NOT_FOUND


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (("other.pdf", "report.pdf"), "report.pdf"),
        (("upload.pdf",), "upload.pdf"),
        ((".keep", "upload.pdf", "upload.json"), "upload.pdf"),
    ],
)
def test_original_is_the_named_file_or_the_only_one(
    stored: tuple[str, ...], expected: str
) -> None:
    plan = make_plan({}, source=stored)

    assert files(plan) == [(f"00-source/{expected}", None)]


def test_several_unknown_originals_are_ambiguous() -> None:
    with pytest.raises(ValidationError) as caught:
        make_plan({}, source=("a.pdf", "b.pdf"))

    assert caught.value.error_code == ErrorCode.SOURCE_AMBIGUOUS


def test_uploaded_image_is_always_read_with_ocr() -> None:
    plan = make_plan({"file_name": "photo.JPG"}, source=("photo.JPG",), options=OCR_OFF)

    assert plan.units[0].options.do_ocr is True
    assert plan.ocr_applied is True


@pytest.mark.parametrize(
    "paths",
    [
        ("/tmp/work/a-front.png", "/tmp/work/a-back.png"),
        ("C:\\work\\a-front.png", "C:\\work\\a-back.png"),
        ("../../a-front.png", "a-back.png"),
    ],
)
def test_corrected_image_paths_are_matched_by_file_name_only(
    paths: tuple[str, str],
) -> None:
    plan = make_plan(
        scan(*paths), preprocessed=("a-back.png", "a-front.png", "cover.png")
    )

    assert files(plan) == [
        ("01-preprocessed/a-front.png", 1),
        ("01-preprocessed/a-back.png", 2),
    ]


def test_paths_that_share_a_file_name_cannot_tell_pages_apart() -> None:
    plan = make_plan(scan("p1/out.png", "p2/out.png"), preprocessed=("out.png",))

    assert files(plan) == [ORIGINAL]


def test_stale_corrected_image_paths_give_way_to_the_contract_names() -> None:
    plan = make_plan(
        scan("gone_1.png", "gone_2.png"),
        preprocessed=("page_0000.png", "page_0001.png"),
    )

    assert [page for _, page in files(plan)] == [1, 2]


def test_images_in_the_documents_own_directory_win() -> None:
    plan = make_plan(
        {"pdf_type": "image_only", "num_pages": 1},
        preprocessed=(
            "doc-1/elements/page_0000_elem_001.png",
            "doc-1/page_0000.png",
            "doc-2/page_0000.png",
            "page_0000.png",
        ),
    )

    assert files(plan) == [("01-preprocessed/doc-1/page_0000.png", 1)]


def test_other_names_are_matched_by_position_in_numeric_order() -> None:
    names = tuple(f"page_{number}.png" for number in range(1, 12))

    plan = make_plan(
        {"pdf_type": "image_only", "num_pages": 11},
        preprocessed=tuple(sorted(names)),
    )

    assert files(plan) == [
        (f"01-preprocessed/{name}", page) for page, name in enumerate(names, start=1)
    ]


def test_incomplete_set_counted_from_one_is_not_used() -> None:
    plan = make_plan(HYBRID, preprocessed=("page_0002.png", "page_0003.png"))

    assert files(plan) == [ORIGINAL]
    assert codes(plan) == [WarningCode.PAGE_IMAGES_INCOMPLETE]


def test_plan_carries_the_tier_and_its_fallback_warning() -> None:
    plan = make_plan({"tier": "vlm_assisted"})

    assert plan.requested_tier is ProcessingTier.VLM_ASSISTED
    assert plan.tier is ProcessingTier.STANDARD
    assert codes(plan) == [WarningCode.TIER_FALLBACK]


def test_absurd_page_count_is_refused_before_any_page_is_walked() -> None:
    with pytest.raises(ValidationError) as caught:
        make_plan({"pdf_type": "image_only", "num_pages": 10**12})

    assert caught.value.error_code == ErrorCode.INVALID_METADATA
