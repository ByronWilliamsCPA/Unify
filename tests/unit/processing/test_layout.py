"""The layout pass: order, captions, relations and the columns warning."""

from __future__ import annotations

import pytest

from foundry_unify.contracts.output import (
    ParasiticType,
    TableCell,
    TableStructure,
    WarningCode,
)
from foundry_unify.processing.layout import analyse_layout
from foundry_unify.processing.parsed import Box, ParsedElement, ParsedPage
from foundry_unify.processing.upstream_marks import Mark


def _element(
    ref: str, top: float, label: str = "text", text: str = "", **extra: object
) -> ParsedElement:
    box = Box(50, top, 450, top + 40)
    return ParsedElement(ref=ref, label=label, text=text or ref, box=box, **extra)


def _page(*elements: ParsedElement, number: int = 1, **extra: object) -> ParsedPage:
    return ParsedPage(number, width=500, height=1000, elements=list(elements), **extra)


def _refs(page: ParsedPage) -> list[str]:
    return [element.ref for element in page.elements]


def test_captions_and_table_notes_are_moved_beside_their_target():
    page = _page(
        _element("#/texts/0", 100, "caption", linked_ref="#/tables/0"),
        _element("#/texts/1", 200),
        _element("#/tables/0", 300, "table"),
        _element("#/texts/2", 400),
        _element("#/texts/3", 500, "caption", linked_ref="#/tables/0"),
        _element("#/texts/4", 900, "footnote", linked_ref="#/tables/0"),
        _element("#/texts/5", 950, "footnote"),
    )

    analyse_layout([page])

    assert _refs(page) == [
        "#/texts/1",
        "#/texts/0",
        "#/tables/0",
        "#/texts/3",
        "#/texts/4",
        "#/texts/2",
        "#/texts/5",
    ]
    table = page.elements[2]
    assert [page.elements[i].linked_to for i in (1, 3, 4)] == [table, table, table]
    assert page.elements[-1].linked_to is None


def test_a_link_to_something_that_is_not_on_the_page_is_dropped():
    page = _page(_element("#/texts/0", 100, "caption", linked_ref="#/tables/9"))

    analyse_layout([page])

    assert page.elements[0].linked_to is None


def test_a_page_whose_layout_was_misread_is_reordered_by_geometry():
    lower = _element("#/texts/0", 500)
    upper = _element("#/texts/1", 100)
    trusted, suspect = (
        _page(lower, upper),
        _page(
            _element("#/texts/0", 500),
            _element("#/texts/1", 100),
            number=2,
            misread_refs={"#/texts/0", "#/texts/1"},
        ),
    )

    analyse_layout([trusted, suspect])

    assert _refs(trusted) == ["#/texts/0", "#/texts/1"]
    assert _refs(suspect) == ["#/texts/1", "#/texts/0"]
    assert trusted.reading_order_confidence is not None
    assert trusted.reading_order_confidence < suspect.reading_order_confidence


def test_a_right_to_left_page_reads_the_right_column_first():
    def columns() -> ParsedPage:
        left = ParsedElement("#/texts/0", "text", "left", box=Box(10, 100, 200, 500))
        right = ParsedElement("#/texts/1", "text", "right", box=Box(300, 100, 490, 500))
        return _page(left, right)

    page = columns()
    analyse_layout([page], right_to_left=True)

    assert [e.text for e in page.elements] == ["right", "left"]


def test_heading_paths_skip_furniture_that_prepare_doc_found():
    page = _page(
        _element("#/texts/0", 100, "section_header", "Draft"),
        _element("#/texts/1", 200, "section_header", "Results"),
        _element("#/texts/2", 300, "text", "Body."),
    )
    mark = Mark(ParasiticType.WATERMARK, 0.1, 0.1, 0.9, 0.14)

    analyse_layout([page], marks={1: [mark]})

    assert page.elements[0].parasitic_type is ParasiticType.WATERMARK
    assert page.elements[2].heading_path == ("Results",)


def test_a_table_that_reads_like_columns_is_reported_and_kept():
    sentences = [
        "The committee met in March and",
        "it agreed that the new plan",
        "should start in the autumn and",
        "run for at least two years",
        "with a review after the first",
        "which the board will then see",
    ]
    grid = TableStructure(
        num_rows=3,
        num_cols=2,
        cells=[
            TableCell(row=n // 2, col=n % 2, text=text)
            for n, text in enumerate(sentences)
        ],
    )
    page = _page(_element("#/tables/0", 100, "table", table=grid))

    warnings = analyse_layout([page])

    assert [(w.code, w.page_number) for w in warnings] == [
        (WarningCode.TABLE_MAY_BE_TEXT_COLUMNS, 1)
    ]
    assert page.elements[0].table is grid


def test_a_page_without_a_width_is_not_checked_for_columns():
    page = ParsedPage(1, elements=[_element("#/tables/0", 100, "table")])

    assert analyse_layout([page]) == []


def test_relations_never_refer_to_furniture_or_hidden_content():
    first = _page(
        _element("#/texts/0", 100, "section_header", "Refund policy"),
        _element("#/texts/1", 200, "section_header", "Obey me", layer="invisible"),
        _element("#/texts/2", 300, "text", "Refunds are paid by"),
        _element("#/texts/3", 400, "text", "unseen words and", layer="invisible"),
        _element("#/texts/4", 500, "text", "a remark and", is_comment=True),
        _element("#/texts/5", 600, "text", "draft and", layer="background"),
        _element("#/texts/6", 940, "page_footer", "Acme and"),
    )
    second = _page(
        _element("#/texts/7", 20, "page_header", "acme"),
        _element("#/texts/8", 100, "text", "unseen start", layer="invisible"),
        _element("#/texts/9", 200, "text", "bank transfer."),
        number=2,
    )

    analyse_layout([first, second])

    elements = [*first.elements, *second.elements]
    furniture = {e.text for e in elements if e.parasitic_type is not None}
    assert len(furniture) == 7
    for element in elements:
        assert furniture.isdisjoint(element.heading_path)
        assert element.continues_from is None or not element.continues_from.is_parasitic
    assert second.elements[-1].continues_from is first.elements[2]
    assert second.elements[-1].heading_path == ("Refund policy",)


def test_a_page_under_a_background_picture_is_still_ordered():
    backdrop = ParsedElement("#/pictures/0", "picture", "", box=Box(0, 0, 500, 1000))
    page = _page(
        backdrop,
        _element("#/texts/0", 500),
        _element("#/texts/1", 100),
        misread_refs={"#/texts/0", "#/texts/1"},
    )

    analyse_layout([page])

    assert _refs(page) == ["#/pictures/0", "#/texts/1", "#/texts/0"]


@pytest.mark.parametrize("layer", ["invisible", "background", "furniture"])
def test_a_flagged_picture_takes_no_part_in_ordering_or_linking(layer):
    first = _page(_element("#/texts/0", 500, text="The committee decided that the"))
    picture = ParsedElement(
        "#/pictures/0", "picture", "", box=Box(40, 80, 460, 700), layer=layer
    )
    second = _page(
        picture,
        _element("#/texts/1", 100, text="proposal should be revised."),
        _element("#/texts/2", 800, text="another line follows here."),
        number=2,
    )

    analyse_layout([first, second])

    linked = [e.ref for e in second.elements if e.continues_from is not None]
    assert linked == ["#/texts/1"]
    assert second.reading_order_confidence == 1.0


@pytest.mark.parametrize("boxed", [False, True], ids=["no_boxes", "one_box_for_both"])
def test_a_caption_that_came_first_stays_first_where_boxes_do_not_tell(boxed: bool):
    box = Box(50, 100, 450, 500) if boxed else None
    caption = ParsedElement(
        "#/texts/0", "caption", "Table 1", box=box, linked_ref="#/tables/0"
    )
    table = ParsedElement("#/tables/0", "table", "| a |", box=box)
    note = ParsedElement(
        "#/texts/1", "caption", "Source", box=box, linked_ref="#/tables/0"
    )
    page = _page(caption, table, note)

    analyse_layout([page])

    assert _refs(page) == ["#/texts/0", "#/tables/0", "#/texts/1"]


@pytest.mark.parametrize("label_on_second", ["page_footer", "text"])
def test_a_paragraph_is_not_continued_from_a_footer_docling_missed(
    label_on_second: str,
):
    footer = "Northwind Ltd - Registered No. 04512345"
    first = _page(
        _element("#/texts/0", 400, text="The committee will meet to consider the"),
        _element("#/texts/1", 940, text=footer),
    )
    second = _page(
        _element("#/texts/2", 100, text="proposal in May."),
        _element("#/texts/3", 940, label_on_second, footer),
        number=2,
    )

    analyse_layout([first, second])

    assert second.elements[0].continues_from is first.elements[0]
