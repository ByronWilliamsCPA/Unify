"""The tolerant input model for DocumentMetadata.json."""

from typing import Any

import pytest
from pydantic import ValidationError

from foundry_unify.contracts import document as document_module
from foundry_unify.contracts.document import DocumentMetadata, PageKind, PdfType


def metadata(**fields):
    return DocumentMetadata.model_validate({"document_id": "doc_1", **fields})


@pytest.mark.parametrize(
    ("page_type_map", "kinds"),
    [
        (["born_digital", "scanned"], [PageKind.BORN_DIGITAL, PageKind.SCANNED]),
        ({"0": "image_only", "1": "born_digital"}, ["scanned", "born_digital"]),
        ({"1": "scanned", "2": "born_digital"}, ["scanned", "born_digital"]),
        ({"0": "weird", "1": "scanned"}, ["unknown", "scanned"]),
    ],
    ids=["list", "zero_based", "one_based", "unknown_value"],
)
def test_page_map_is_read_with_either_key_base(page_type_map, kinds):
    document = metadata(page_type_map=page_type_map, num_pages=2)

    assert [document.page_kind(1), document.page_kind(2)] == kinds


@pytest.mark.parametrize("key", ["7" * 5000, "-1", "one", ""])
def test_page_map_key_that_is_no_page_number_is_ignored(key):
    document = metadata(page_type_map={key: "scanned"})

    assert document.page_kind(1) is PageKind.UNKNOWN


@pytest.mark.parametrize(
    ("pdf_type", "kind"),
    [
        (PdfType.BORN_DIGITAL, PageKind.BORN_DIGITAL),
        (PdfType.IMAGE_ONLY, PageKind.SCANNED),
        (PdfType.HYBRID, PageKind.UNKNOWN),
        ("nonsense", PageKind.UNKNOWN),
    ],
)
def test_pdf_type_decides_when_no_map_does(pdf_type, kind):
    assert metadata(pdf_type=pdf_type).page_kind(1) is kind


def test_half_surrogate_pair_is_replaced_so_output_can_be_written():
    document = metadata(file_name="a\ud800.pdf", failure_reason="\udfff")

    assert document.file_name == "a\ufffd.pdf"
    assert document.failure_reason == "\ufffd"
    document.file_name.encode("utf-8")


def test_validation_error_does_not_quote_the_input():
    with pytest.raises(ValidationError) as caught:
        metadata(trace_id={"patient": "Jane Doe"})

    assert "Jane Doe" not in str(caught.value)


@pytest.mark.parametrize(
    ("fields", "attribute", "expected"),
    [
        ({"num_pages": "many"}, "num_pages", None),
        ({"num_pages": -1}, "num_pages", None),
        ({"file_name": 5}, "file_name", None),
        ({"docling_params": []}, "docling_params", None),
        ({"page_type_map": "scanned"}, "page_type_map", None),
        (
            {"page_type_map": {"0": 1, "1": "scanned"}},
            "page_type_map",
            {"1": "scanned"},
        ),
        ({"page_type_map": [1, "scanned"]}, "page_type_map", ["", "scanned"]),
        ({"pages": "three"}, "pages", []),
    ],
    ids=[
        "count text",
        "count negative",
        "name",
        "params",
        "map",
        "map entry",
        "list entry",
        "pages",
    ],
)
def test_an_unusable_optional_value_takes_the_default(
    fields: dict[str, Any], attribute: str, expected: object
):
    assert getattr(metadata(**fields), attribute) == expected


def test_an_unusable_page_entry_still_counts_as_a_page():
    document = metadata(pages=[1, {"page_index": "x", "corrected_image_path": 5}])

    assert document.page_total == 2
    assert [p.corrected_image_path for p in document.pages] == [None, None]


def test_unusable_routing_parameters_fall_back_one_by_one():
    document = metadata(
        docling_params={"table_mode": " Fast ", "psm": "x", "ocr_enabled": False}
    )

    params = document.docling_params
    assert params is not None
    assert (params.table_mode, params.psm, params.ocr_enabled) == ("fast", None, False)


@pytest.mark.parametrize("name", ["trace_id", "source_track", "processing_status"])
def test_identity_and_status_are_never_defaulted(name: str):
    with pytest.raises(ValidationError):
        metadata(**{name: ["x"]})


@pytest.mark.parametrize(
    ("fields", "total"),
    [
        ({"num_pages": 3}, 3),
        ({"page_count": 4}, 4),
        ({"pages": [{"page_index": 0}, {"page_index": 1}]}, 2),
        ({}, None),
    ],
)
def test_page_total_uses_the_best_hint(fields, total):
    assert metadata(**fields).page_total == total


@pytest.mark.parametrize(
    ("status", "halted"), [("Halted", True), ("failed", True), ("completed", False)]
)
def test_halted_statuses(status, halted):
    assert metadata(processing_status=status).is_halted is halted


def test_fields_unify_never_reads_cannot_fail_the_document():
    document = metadata(
        pages=[
            {
                "page_index": 0,
                "width_px": -1,
                "height_px": "tall",
                "dpi_effective": 0,
                "dimensions": {"dpi": "fine"},
            }
        ],
        page_layout_summary=[{"page_index": 0, "has_handwriting": "perhaps"}],
        vlm_escalation_reasons="low quality",
    )

    assert document.page_total == 1


@pytest.mark.parametrize("index", [-1, "first", 1.5, [0], None])
def test_unusable_page_index_is_unknown_and_keeps_the_page(index):
    document = metadata(pages=[{"page_index": index}, {"page_index": 1}])

    assert [page.page_index for page in document.pages] == [None, 1]
    assert document.page_total == 2


@pytest.mark.security
@pytest.mark.parametrize(
    "fields",
    [
        {"pages": [1] * 20_000},
        {"page_type_map": [1] * 20_000},
        {"page_type_map": {str(number): 1 for number in range(20_000)}},
        {"page_type_map": {str(number): "scanned" for number in range(10_001)}},
    ],
    ids=["pages", "map-list", "map-object", "map-too-long"],
)
def test_oversized_list_is_refused_before_its_items_are_read(fields):
    with pytest.raises(ValidationError) as caught:
        metadata(**fields)

    # One error for the list, not one per item: each would be kept in memory.
    assert caught.value.error_count() <= 2


@pytest.mark.security
def test_key_base_of_the_page_map_is_decided_once(monkeypatch):
    calls = []

    def counting_max(*args):
        calls.append(1)
        return max(*args)

    # Shadows the builtin inside the module only.
    monkeypatch.setattr(document_module, "max", counting_max, raising=False)
    document = metadata(page_type_map={"1": "scanned", "2": "scanned"}, num_pages=2)

    kinds = [document.page_kind(page) for page in range(1, 101)]

    assert kinds[:2] == [PageKind.SCANNED, PageKind.SCANNED]
    assert len(calls) == 1


@pytest.mark.security
@pytest.mark.parametrize("score", [10**400, -(10**400), float("inf"), float("nan")])
def test_score_outside_the_float_range_is_dropped(score):
    assert metadata(text_layer_quality=score).text_layer_quality is None
