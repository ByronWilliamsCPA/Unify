"""Running headers, footers and page numbers, on a 100 x 100 point page."""

from difflib import SequenceMatcher
from unittest import mock

import pytest

from foundry_unify.contracts.output import ParasiticType
from foundry_unify.processing import parasitic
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
        # "Total of this page: N yuan", written without spaces.
        [
            f"\u672c\u9875\u5408\u8ba1\u91d1\u989d{n}\u5143"
            for n in (12500, 12800, 12300)
        ],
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


@pytest.mark.parametrize(("characters", "expected"), [(50, 4), (60, 0), (201, 0)])
def test_text_without_spaces_counts_two_characters_as_a_word(characters, expected):
    pages = document(*([element("\u5951" * characters, 2)] for _ in range(4)))

    mark_furniture(pages)

    assert len(flagged(pages)) == expected


def test_a_disclaimer_of_few_long_words_is_a_running_title():
    disclaimer = (
        "Confidential: unauthorised reproduction, redistribution, retransmission or "
        "publication of this information, notwithstanding any accompanying "
        "acknowledgement, is strictly prohibited. Internationally registered."
    )
    pages = document(*([element(disclaimer, 95)] for _ in range(4)))

    mark_furniture(pages)

    assert len(disclaimer) > 200
    assert len(flagged(pages)) == 4


def test_a_margin_line_of_thousands_of_digits_is_left_alone():
    # Python refuses to turn more than 4300 digits into a number.
    pages = document(*([element("Ref " + "9" * 10_000, 95)] for _ in range(3)))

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


@pytest.mark.parametrize("first", [1, 10])
@pytest.mark.parametrize(
    "footer",
    ["\u7b2c{n}\u9875", "{n}\u30da\u30fc\u30b8", "{n}\ud398\uc774\uc9c0"],
    ids=["chinese", "japanese", "korean"],
)
def test_footers_with_no_space_around_the_page_number_are_flagged(footer, first):
    pages = document(
        *([element(footer.format(n=n), 95)] for n in range(first, first + 12))
    )

    mark_furniture(pages)

    assert list(flagged(pages).values()) == [ParasiticType.PAGE_FOOTER] * 12


@pytest.mark.parametrize(
    ("footer", "kind"),
    [
        ("Acme Ltd - Page {k} of 2", ParasiticType.PAGE_FOOTER),
        ("Acme Ltd statement page {k}/2", ParasiticType.PAGE_FOOTER),
        ("Acme Ltd, p. {k}", ParasiticType.PAGE_FOOTER),
        ("Acme Ltd - pg {k}", ParasiticType.PAGE_FOOTER),
        ("Page {k} of 2", ParasiticType.PAGE_NUMBER),
    ],
)
def test_page_numbers_that_restart_after_a_page_word_are_flagged(footer, kind):
    # Letters of two pages each, bundled into one file.
    pages = document(*([element(footer.format(k=n % 2 + 1), 95)] for n in range(10)))

    mark_furniture(pages)

    assert list(flagged(pages).values()) == [kind] * 10


@pytest.mark.parametrize(
    "totals",
    [
        ["Total this page 125.00", "Total this page 980.00", "Total this page 43.00"],
        ["Total for page 4210", "Total for page 88", "Total for page 915"],
    ],
)
def test_an_amount_after_the_word_page_is_not_a_restarting_page_number(totals):
    pages = document(*([element(total, 95)] for total in totals))

    mark_furniture(pages)

    assert flagged(pages) == {}


@pytest.mark.parametrize("label", ["section_header", "title"])
@pytest.mark.parametrize(
    "head",
    [
        "{n} | Annual Report",
        "Annual Report | {n}",
        "Acme | {n} | Annual Report",
        "Annual Report, page {n}",
        "Page {n} of 40 | Annual Report",
    ],
)
def test_running_heads_labelled_as_headings_may_differ_by_the_page_number(head, label):
    pages = document(*([element(head.format(n=n), 2, label)] for n in range(5, 17)))

    mark_furniture(pages)

    assert list(flagged(pages).values()) == [ParasiticType.PAGE_HEADER] * 12


@pytest.mark.parametrize(
    "titles",
    [
        ["Annex 1 | Terms", "Annex 2 | Terms", "Annex 3 | Terms"],
        ["7 | Results", "3 | Results", "12 | Results"],
        ["1 | Results 2021", "2 | Results 2022", "3 | Results 2023"],
        ["Results, page 1", "Results, page 2", "Results, page 1"],
    ],
    ids=["not_set_apart", "not_advancing", "another_number_differs", "restarting"],
)
def test_headings_that_differ_in_more_than_an_advancing_page_number_are_kept(titles):
    pages = document(*([element(title, 2, "section_header")] for title in titles))

    mark_furniture(pages)

    assert flagged(pages) == {}


def test_the_compared_forms_of_a_text_are_worked_out_once(monkeypatch):
    pattern = mock.Mock(wraps=parasitic._NUMBER)
    monkeypatch.setattr(parasitic, "_NUMBER", pattern)
    pages = document(
        *(
            [element(f"Total {n * n}", 95), element(f"Sum {n * n}", 91)]
            for n in range(1, 7)
        )
    )

    mark_furniture(pages)

    # One substitution for the key and one search for the numbers, for 12 texts.
    assert pattern.sub.call_count + pattern.findall.call_count == 2 * 12


def test_identical_texts_are_matched_before_similar_ones_are_compared(monkeypatch):
    matcher = mock.Mock(wraps=SequenceMatcher)
    monkeypatch.setattr(parasitic, "SequenceMatcher", matcher)
    pages = document(
        *(
            [element("Strictly confidential copy", 2), element("Acme Report", 2)]
            for _ in range(6)
        )
    )

    mark_furniture(pages)

    assert len(flagged(pages)) == 12
    assert matcher.call_count == 1  # the two lines of page 1, compared with each other


UNSEEN = [
    {"layer": "invisible"},
    {"layer": "invisible", "label": "page_footer"},
    {"is_comment": True},
]


def _with_unseen_copies(texts, unseen):
    """Three pages whose margin line is visible only on the last."""
    lines = [element(text, 95) for text in texts]
    for line in lines[:2]:
        for name, value in unseen.items():
            setattr(line, name, value)
    pages = document(*([line] for line in lines))
    mark_furniture(pages)
    return [line.parasitic_type for line in lines]


@pytest.mark.parametrize("unseen", UNSEEN, ids=["hidden", "hidden_footer", "comment"])
def test_unseen_copies_do_not_make_a_visible_line_furniture(unseen):
    types = _with_unseen_copies(["Payment is not refundable"] * 3, unseen)

    assert types[2] is None
    assert None not in types[:2]


@pytest.mark.parametrize("unseen", UNSEEN, ids=["hidden", "hidden_footer", "comment"])
def test_unseen_numbers_do_not_make_a_visible_number_a_page_number(unseen):
    types = _with_unseen_copies(["1", "2", "3"], unseen)

    assert types[2] is None
    assert ParasiticType.PAGE_NUMBER not in types[:2]


FOOTER = "Northwind Ltd - Registered No. 04512345"


def test_the_twin_of_a_labelled_footer_is_flagged_like_it():
    pages = document(
        [element("Body text", 40), element(FOOTER, 95)],
        [element(FOOTER, 95, "page_footer")],
    )

    mark_furniture(pages)

    assert flagged(pages) == {
        (1, FOOTER): ParasiticType.PAGE_FOOTER,
        (2, FOOTER): ParasiticType.PAGE_FOOTER,
    }


def test_a_note_about_a_twin_does_not_outlive_the_twin():
    pages = document(
        [element("Body text", 40), element(FOOTER, 95)],
        [element(FOOTER, 95)],
    )
    mark_furniture(pages)

    mark_furniture(pages[:1])

    assert not pages[0].elements[1].repeats_in_margin


@pytest.mark.parametrize("label", ["text", "page_footer"])
def test_a_margin_line_without_words_is_only_noted(label):
    pages = document(
        [element("Body text", 40), element("12/03/2025", 95)],
        [element("12/03/2025", 95, label)],
    )

    mark_furniture(pages)

    assert pages[0].elements[1].parasitic_type is None
    assert pages[0].elements[1].repeats_in_margin


def test_a_twin_of_no_labelled_line_is_only_noted():
    pages = document(
        [element("Body text", 40), element(FOOTER, 95)],
        [element(FOOTER, 95)],
    )

    mark_furniture(pages)

    assert flagged(pages) == {}
    assert [e.repeats_in_margin for page in pages for e in page.elements] == [
        False,
        True,
        True,
    ]


@pytest.mark.parametrize(
    ("other", "top"),
    [
        ("Another line entirely", 95),
        (FOOTER, 90),
        (FOOTER.replace("04512345", "99999999"), 95),
    ],
    ids=["other_words", "other_height", "other_number"],
)
def test_lines_that_do_not_stand_alike_are_not_twins(other, top):
    pages = document(
        [element(FOOTER, 95)],
        [element(other, top, "page_footer")],
    )

    mark_furniture(pages)

    assert list(flagged(pages)) == [(2, other)]
    assert not pages[0].elements[0].repeats_in_margin


def test_a_twin_on_a_page_far_away_is_no_evidence():
    body = [[element(f"Page body {n}", 40)] for n in range(8)]
    body[0].append(element(FOOTER, 95))
    body[7].append(element(FOOTER, 95, "page_footer"))
    pages = document(*body)

    mark_furniture(pages)

    assert list(flagged(pages)) == [(8, FOOTER)]


@pytest.mark.parametrize("text", ["\u0131", "Page \u0131", "x\u0131", "- \u0131 -"])
def test_a_dotless_i_is_not_a_roman_numeral(text):
    assert page_number_value(text) is None
