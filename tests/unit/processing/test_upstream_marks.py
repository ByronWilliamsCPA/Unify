"""Furniture that Prepare-Doc detected on its page images."""

from __future__ import annotations

import pytest

from foundry_unify.contracts.document import DocumentMetadata, PageMetadata
from foundry_unify.contracts.output import ParasiticType, TableStructure
from foundry_unify.processing.parsed import Box, ParsedElement, ParsedPage
from foundry_unify.processing.upstream_marks import apply_marks, read_marks
from tests.support.fixtures import FIXTURES


def _metadata(*detected: dict[str, object], **page: object) -> list[PageMetadata]:
    fields = {"page_index": 0, "width_px": 1000, "height_px": 2000} | page
    return [PageMetadata.model_validate(fields | {"detected_elements": list(detected)})]


def _page(*elements: ParsedElement) -> ParsedPage:
    return ParsedPage(1, width=500, height=1000, elements=list(elements))


def _element(box: Box, text: str = "RECEIVED", **extra: object) -> ParsedElement:
    return ParsedElement(ref="#/texts/0", label="text", text=text, box=box, **extra)


STAMP = {"element_type": "stamp", "bbox": [200, 400, 200, 100]}


def test_an_element_that_matches_a_mark_is_flagged():
    page = _page(_element(Box(100, 200, 200, 250)))

    apply_marks([page], read_marks(_metadata(STAMP)))

    assert page.elements[0].parasitic_type is ParasiticType.STAMP


def test_a_watermark_over_the_whole_page_leaves_the_text_under_it():
    page = _page(_element(Box(50, 100, 450, 300)))
    watermark = {"element_type": "watermark", "bbox": [0, 0, 1000, 2000]}

    apply_marks([page], read_marks(_metadata(watermark)))

    assert page.elements[0].parasitic_type is None


@pytest.mark.parametrize("label", ["footnote", "caption"])
def test_footnotes_and_captions_are_never_flagged(label: str):
    element = _element(Box(100, 200, 200, 250))
    element.label = label
    page = _page(element)

    apply_marks([page], read_marks(_metadata(STAMP)))

    assert page.elements[0].parasitic_type is None


def test_tables_and_long_texts_are_never_flagged():
    box = Box(100, 200, 200, 250)
    table = _element(box, table=TableStructure(num_rows=0, num_cols=0))
    long_text = _element(box, text="word " * 40)
    # Chinese is written without spaces, so this paragraph is one word to split().
    unspaced = _element(box, text="\u5951" * 60)
    page = _page(table, long_text, unspaced)

    apply_marks([page], read_marks(_metadata(STAMP)))

    assert [e.parasitic_type for e in page.elements] == [None, None, None]


def test_an_element_already_classified_keeps_its_type():
    element = _element(Box(100, 200, 200, 250))
    element.parasitic_type = ParasiticType.PAGE_HEADER

    apply_marks([_page(element)], read_marks(_metadata(STAMP)))

    assert element.parasitic_type is ParasiticType.PAGE_HEADER


@pytest.mark.parametrize(
    ("detected", "expected"),
    [
        ({"element_type": "signature"}, ParasiticType.SIGNATURE),
        ({"category": "page_footer"}, ParasiticType.PAGE_FOOTER),
        (
            {
                "element_type": "logo",
                "classifications": {
                    "is_parasitic": True,
                    "parasitic_type": "text_watermark",
                },
            },
            ParasiticType.WATERMARK,
        ),
        ({"element_type": "seal", "is_parasitic": True}, ParasiticType.OTHER),
        ({"element_type": "table"}, None),
    ],
)
def test_the_kind_comes_from_the_type_or_the_classification(
    detected: dict[str, object], expected: ParasiticType | None
):
    marks = read_marks(_metadata(detected | {"bbox": [200, 400, 200, 100]}))

    assert [mark.kind for mark in marks.get(1, [])] == ([expected] if expected else [])


@pytest.mark.parametrize(
    "pages",
    [
        _metadata(STAMP, width_px=None),
        _metadata({"element_type": "stamp"}),
        _metadata({"element_type": "stamp", "bbox": [1, 2]}),
        [PageMetadata.model_validate({"page_index": 0, "elements": "none"})],
    ],
)
def test_entries_that_cannot_be_placed_are_skipped(pages: list[PageMetadata]):
    assert read_marks(pages) == {}


def test_a_box_beside_a_mark_is_left_alone():
    page = _page(_element(Box(300, 600, 400, 650)))

    apply_marks([page], read_marks(_metadata(STAMP)))

    assert page.elements[0].parasitic_type is None


def test_the_contract_example_yields_its_furniture():
    path = FIXTURES / "document" / "scanned_vlm_assisted.json"
    metadata = DocumentMetadata.model_validate_json(path.read_text(encoding="utf-8"))

    kinds = {mark.kind for mark in read_marks(metadata.pages)[1]}

    assert {
        ParasiticType.PAGE_HEADER,
        ParasiticType.PAGE_FOOTER,
        ParasiticType.WATERMARK,
        ParasiticType.STAMP,
        ParasiticType.SIGNATURE,
    } <= kinds


def test_a_short_text_without_spaces_is_still_flagged():
    page = _page(_element(Box(100, 200, 200, 250), text="\u5951" * 50))

    apply_marks([page], read_marks(_metadata(STAMP)))

    assert page.elements[0].parasitic_type is ParasiticType.STAMP


@pytest.mark.parametrize("side", ["width_px", "height_px"])
def test_an_absurd_page_size_is_ignored_like_a_missing_one(side: str):
    page = PageMetadata.model_validate(
        {
            "page_index": 0,
            "width_px": 1000,
            "height_px": 1000,
            side: 10**400,
            "detected_elements": [{"element_type": "watermark", "bbox": [1, 1, 1, 1]}],
        }
    )

    assert getattr(page, side) is None
    assert read_marks([page]) == {}
