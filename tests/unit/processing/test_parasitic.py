"""Running headers, footers and page numbers, on a 100 x 100 point page."""

import pytest

from foundry_unify.contracts.output import ParasiticType
from foundry_unify.processing.parasitic import mark_furniture, page_number_value
from foundry_unify.processing.parsed import Box, ParsedElement, ParsedPage


def element(text, top, label="text", layer="body"):
    return ParsedElement(
        ref=text,
        label=label,
        text=text,
        box=Box(10, top, 90, top + 3),
        layer=layer,
    )


def document(*per_page):
    return [
        ParsedPage(page_number=n, width=100, height=100, elements=list(elements))
        for n, elements in enumerate(per_page, start=1)
    ]


def flagged(pages):
    return {
        (page.page_number, e.text): e.parasitic_type
        for page in pages
        for e in page.elements
        if e.parasitic_type is not None
    }


def test_header_repeated_on_every_page_is_flagged():
    pages = document(
        *([element("Acme Annual Report", 2), element("Body", 40)] for _ in range(4))
    )

    mark_furniture(pages)

    assert set(flagged(pages)) == {(n, "Acme Annual Report") for n in range(1, 5)}
    assert set(flagged(pages).values()) == {ParasiticType.PAGE_HEADER}


def test_footers_that_alternate_between_left_and_right_pages_are_flagged():
    pages = document(
        *(
            [element("Left footer" if n % 2 else "Right running text", 95)]
            for n in range(1, 9)
        )
    )

    mark_furniture(pages)

    assert len(flagged(pages)) == 8


def test_header_with_a_changing_number_and_a_read_error_still_matches():
    pages = document(
        [element("Acme Annual Report 2024 section 1", 2)],
        [element("Acme Annual Report 2024 section 2", 2)],
        [element("Acme Annua1 Report 2024 section 3", 2)],
    )

    mark_furniture(pages)

    assert len(flagged(pages)) == 3


def test_different_text_in_the_margin_is_not_flagged():
    pages = document(
        *([element(text, 2)] for text in ("Scope", "Payment terms", "Liability", "Law"))
    )

    mark_furniture(pages)

    assert flagged(pages) == {}


def test_two_pages_are_too_few_to_call_something_repeated():
    pages = document([element("Acme", 2)], [element("Acme", 2)])

    mark_furniture(pages)

    assert flagged(pages) == {}


def test_repeated_text_in_the_body_is_not_flagged():
    pages = document(*([element("See the appendix", 50)] for _ in range(5)))

    mark_furniture(pages)

    assert flagged(pages) == {}


@pytest.mark.parametrize(("pages_with_it", "expected"), [(5, 0), (9, 9)])
def test_repeated_heading_needs_to_be_on_most_pages(pages_with_it, expected):
    pages = document(
        *(
            [element("Results", 2, "section_header")] if n < pages_with_it else []
            for n in range(10)
        )
    )

    mark_furniture(pages)

    assert len(flagged(pages)) == expected


@pytest.mark.parametrize(
    "texts",
    [
        ["i", "ii", "iii", "iv"],
        ["- 1 -", "- 2 -", "- 3 -", "- 4 -"],
        ["Page 5 of 20", "Page 6 of 20", "Page 7 of 20", "Page 8 of 20"],
    ],
)
def test_numbers_that_advance_with_the_pages_are_page_numbers(texts):
    pages = document(*([element(text, 95)] for text in texts))

    mark_furniture(pages)

    assert list(flagged(pages).values()) == [ParasiticType.PAGE_NUMBER] * 4


def test_numbers_that_do_not_advance_are_left_alone():
    pages = document(*([element(t, 95)] for t in ("12", "1987", "3", "440")))

    mark_furniture(pages)

    assert flagged(pages) == {}


@pytest.mark.parametrize(
    ("label", "layer", "expected"),
    [
        ("page_header", "furniture", ParasiticType.PAGE_HEADER),
        ("page_footer", "body", ParasiticType.PAGE_FOOTER),
        ("text", "furniture", ParasiticType.OTHER),
        ("text", "background", ParasiticType.WATERMARK),
        ("text", "body", None),
    ],
)
def test_docling_labels_and_layers_count_on_a_single_page(label, layer, expected):
    pages = document([element("Draft", 50, label, layer)])

    mark_furniture(pages)

    assert pages[0].elements[0].parasitic_type == expected


def test_labelled_footer_that_is_a_number_becomes_a_page_number():
    pages = document([element("7", 95, "page_footer")])

    mark_furniture(pages)

    assert pages[0].elements[0].parasitic_type is ParasiticType.PAGE_NUMBER


def test_elements_without_position_or_text_and_pages_without_size_are_skipped():
    pages = [
        ParsedPage(
            page_number=n,
            height=None if n == 1 else 100,
            elements=[
                ParsedElement(ref="x", label="text", text="Acme"),
                element("", 2),
                element("word " * 40, 2),
            ],
        )
        for n in range(1, 5)
    ]

    mark_furniture(pages)

    assert flagged(pages) == {}


@pytest.mark.parametrize(
    ("labels", "titles"),
    [
        (["section_header"] * 3, ["Annex 1", "Annex 2", "Annex 3"]),
        (["section_header"] * 3, ["Schedule A", "Schedule B", "Schedule C"]),
        (
            ["section_header", "text", "text"],
            ["Schedule A", "Schedule B", "Schedule C"],
        ),
        (
            ["text", "text", "section_header"],
            ["Schedule A", "Schedule B", "Schedule C"],
        ),
    ],
    ids=["number", "letter", "heading_first", "heading_last"],
)
def test_headings_that_differ_by_a_number_or_letter_are_not_running_titles(
    labels, titles
):
    pages = document(
        *([element(t, 2, label)] for t, label in zip(titles, labels, strict=True))
    )

    mark_furniture(pages)

    assert flagged(pages) == {}


@pytest.mark.parametrize(
    "texts",
    [
        ["Invoice 4471", "Invoice 5120", "Invoice 6032"],
        ["Total due 120.00", "Total due 88.50", "Total due 240.10"],
        ["Balance carried 1200", "Balance carried 1850", "Balance carried 2100"],
    ],
)
def test_data_lines_whose_numbers_do_not_follow_the_pages_are_kept(texts):
    pages = document(*([element(text, 95)] for text in texts))

    mark_furniture(pages)

    assert flagged(pages) == {}


def test_a_line_that_gained_a_number_does_not_join_a_running_title():
    pages = document(
        *([element("Statement of account", 95)] for _ in range(3)),
        [element("Statement of account 9", 95)],
    )

    mark_furniture(pages)

    assert (4, "Statement of account 9") not in flagged(pages)


def test_a_number_that_stayed_the_same_does_not_start_to_advance():
    pages = document(
        *([element(f"Account {n}", 95)] for n in (3, 3, 3, 6)),
    )

    mark_furniture(pages)

    assert set(flagged(pages)) == {(n, "Account 3") for n in (1, 2, 3)}


@pytest.mark.parametrize("label", ["footnote", "caption"])
def test_footnotes_and_captions_in_a_margin_are_kept(label):
    pages = document(
        *([element("Source: company filings", 95, label)] for _ in range(4))
    )

    mark_furniture(pages)

    assert flagged(pages) == {}


def test_a_long_text_without_spaces_is_not_a_running_title():
    pages = document(*([element("\u5951" * 201, 2)] for _ in range(4)))

    mark_furniture(pages)

    assert flagged(pages) == {}


@pytest.mark.parametrize(
    "per_page",
    [[["12", "12", "12"]], [["12", "12"], ["13", "13"]]],
    ids=["one_page", "two_pages"],
)
def test_page_numbers_need_three_pages_not_three_equal_values(per_page):
    pages = document(
        *(
            [element(text, 95 - 3 * n) for n, text in enumerate(texts)]
            for texts in per_page
        )
    )

    mark_furniture(pages)

    assert flagged(pages) == {}


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("12", 12),
        ("p. 3", 3),
        ("[4]", 4),
        ("xiv", 14),
        ("5 / 9", 5),
        ("civic", None),
        ("Chapter 2", None),
        ("2024 report", None),
    ],
)
def test_page_number_value(text, value):
    assert page_number_value(text) == value
