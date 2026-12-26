"""Heading paths and paragraphs that continue on the next page."""

import pytest

from foundry_unify.contracts.output import ParasiticType
from foundry_unify.processing.parsed import Box, ParsedElement, ParsedPage
from foundry_unify.processing.structure import assign_heading_paths, link_continuations


def element(text, label="text", level=None, parasitic=None, box=None):
    return ParsedElement(
        ref=text,
        label=label,
        text=text,
        heading_level=level,
        parasitic_type=parasitic,
        box=box,
    )


def pages(*per_page):
    return [
        ParsedPage(page_number=n, width=600, height=800, elements=list(elements))
        for n, elements in enumerate(per_page, start=1)
    ]


def _text_of(element):
    return None if element is None else element.text


def test_heading_path_follows_levels_across_pages():
    document = pages(
        [
            element("Report", "title"),
            element("Intro", "section_header", 1),
            element("Scope", "section_header", 2),
            element("first"),
        ],
        [
            element("second"),
            element("Method", "section_header", 1),
            element("third"),
        ],
    )

    assign_heading_paths(document)

    paths = {e.text: e.heading_path for page in document for e in page.elements}
    assert paths["Report"] == ()
    assert paths["Scope"] == ("Report", "Intro")
    assert paths["first"] == ("Report", "Intro", "Scope")
    assert paths["second"] == ("Report", "Intro", "Scope")
    assert paths["Method"] == ("Report",)
    assert paths["third"] == ("Report", "Method")


def test_running_headers_and_blank_headings_do_not_enter_the_path():
    document = pages(
        [
            element("Acme", "section_header", 1, ParasiticType.PAGE_HEADER),
            element("  ", "section_header", 1),
            element("body"),
        ]
    )

    assign_heading_paths(document)

    assert document[0].elements[2].heading_path == ()


@pytest.mark.parametrize(
    ("before", "after", "linked"),
    [
        ("The contract was signed by", "both parties.", True),
        ("The agree-", "ment ends in May.", True),
        ("It ends here.", "and this is odd", False),
        ('He said "stop."', "and left", False),
        ("The contract was signed by", "Both parties.", False),
        ("The list follows:", "apples", False),
    ],
)
def test_paragraph_cut_by_a_page_break_is_linked(before, after, linked):
    document = pages([element(before)], [element(after)])

    link_continuations(document)

    assert _text_of(document[1].elements[0].continues_from) == (
        before if linked else None
    )


@pytest.mark.parametrize(
    ("before", "after", "label"),
    [
        ("goods of the European", "Union customs code.", "text"),
        ("every applicable standard.", "The Customer shall pay.", "text"),
        ("a list item that runs", "on to the next page", "list_item"),
    ],
)
def test_the_parts_of_one_item_are_linked_whatever_they_look_like(before, after, label):
    head = element(before, label)
    tail = element(after, label)
    tail.split_from = head
    document = pages([head], [tail])

    link_continuations(document)

    assert tail.continues_from is head


def test_a_paragraph_that_goes_on_in_its_own_part_takes_no_other_continuation():
    head = element("The contract was signed by")
    stray = element("a stray line")
    tail = element("Both parties.")
    tail.split_from = head
    document = pages([head], [stray, tail])

    link_continuations(document)

    assert stray.continues_from is None
    assert tail.continues_from is head


def test_a_part_whose_start_is_not_in_the_document_is_judged_like_any_other():
    dropped = element("replaced by another conversion")
    tail = element("both parties.")
    tail.split_from = dropped
    document = pages([element("signed by")], [tail])

    link_continuations(document)

    assert _text_of(tail.continues_from) == "signed by"


def test_furniture_and_footnotes_between_the_halves_are_ignored():
    document = pages(
        [
            element("It was signed by"),
            element("1 see annex", "footnote"),
            element("7", parasitic=ParasiticType.PAGE_NUMBER),
        ],
        [element("Acme", parasitic=ParasiticType.PAGE_HEADER), element("both.")],
    )

    link_continuations(document)

    assert _text_of(document[1].elements[1].continues_from) == "It was signed by"


@pytest.mark.parametrize(
    "second_page",
    [
        ParsedPage(page_number=3, elements=[element("both parties.")]),
        ParsedPage(page_number=2, elements=[element("both", "list_item")]),
        ParsedPage(page_number=2, elements=[]),
    ],
    ids=["page_missing_between", "not_a_paragraph", "empty_page"],
)
def test_no_link_without_an_adjacent_paragraph(second_page):
    first = ParsedPage(page_number=1, elements=[element("signed by")])

    link_continuations([first, second_page])

    assert all(e.continues_from is None for e in second_page.elements)


@pytest.mark.parametrize("caption_text", ["", "Sales by region"])
@pytest.mark.parametrize("label", ["picture", "chart"])
def test_a_figure_at_the_top_of_a_page_does_not_take_the_continuation(
    label, caption_text
):
    document = pages(
        [element("It was signed by")],
        [
            element(caption_text, label, box=Box(50, 50, 550, 300)),
            element("axis label", box=Box(60, 270, 160, 290)),
            element("both parties.", box=Box(50, 320, 550, 340)),
        ],
    )

    link_continuations(document)

    links = [_text_of(e.continues_from) for e in document[1].elements]
    assert links == [None, None, "It was signed by"]


def test_text_on_a_background_picture_is_still_linked():
    backdrop = Box(0, 0, 600, 800)
    document = pages(
        [element("", "picture", box=backdrop), element("signed by", box=backdrop)],
        [
            element("", "picture", box=backdrop),
            element("both parties.", box=Box(50, 100, 550, 120)),
        ],
    )

    link_continuations(document)

    assert _text_of(document[1].elements[1].continues_from) == "signed by"


def test_a_note_of_a_table_is_not_part_of_the_running_text():
    note = element("source: company filings")
    note.linked_to = element("| a |", "table")
    document = pages([element("It was signed by")], [note, element("both parties.")])

    link_continuations(document)

    links = [_text_of(e.continues_from) for e in document[1].elements]
    assert links == [None, "It was signed by"]


@pytest.mark.parametrize(
    "flag",
    [ParasiticType.HIDDEN, ParasiticType.WATERMARK, ParasiticType.OTHER],
)
def test_a_flagged_picture_does_not_take_the_text_under_it_out_of_the_flow(flag):
    document = pages(
        [element("The committee decided that the")],
        [
            element("", "picture", parasitic=flag, box=Box(40, 120, 555, 700)),
            element("proposal should be revised.", box=Box(60, 150, 300, 162)),
            element("another line follows here.", box=Box(60, 740, 535, 752)),
        ],
    )

    link_continuations(document)

    links = [_text_of(e.continues_from) for e in document[1].elements]
    assert links == [None, "The committee decided that the", None]


def test_a_long_heading_is_cut_short_in_the_paths_below_it():
    document = pages(
        [element("h" * 5000, "section_header", 1), element("a"), element("b")]
    )

    assign_heading_paths(document)

    heading, first, second = document[0].elements
    assert len(heading.text) == 5000
    assert first.heading_path == ("h" * 199 + "\u2026",)
    assert second.heading_path == first.heading_path


@pytest.mark.parametrize(
    ("headings", "length", "kept"),
    [(20, 3, 8), (5, 150, 2), (2, 200, 2), (3, 200, 2)],
    ids=["too_many", "too_long", "just_fits", "one_over"],
)
def test_a_long_path_keeps_the_nearest_headings(headings, length, kept):
    names = [f"{n:02}".ljust(length, "x") for n in range(headings)]
    document = pages(
        [element(name, "section_header", n + 1) for n, name in enumerate(names)]
        + [element("body")]
    )

    assign_heading_paths(document)

    assert document[0].elements[-1].heading_path == tuple(names[-kept:])
