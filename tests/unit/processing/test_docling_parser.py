"""Reading docling-serve responses into pages of elements."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from foundry_unify.contracts.docling import ConvertResponse
from foundry_unify.contracts.output import PageStatus, ProcessingWarning, WarningCode
from foundry_unify.processing.docling_parser import merge_documents, parse_conversion
from foundry_unify.processing.parsed import (
    Box,
    ParsedDocument,
    ParsedElement,
    ParsedPage,
)
from tests.support.fixtures import load_json

if TYPE_CHECKING:
    from collections.abc import Callable

PAGE = {"size": {"width": 600.0, "height": 800.0}}


def ref(pointer: str) -> dict[str, str]:
    return {"$ref": pointer}


def prov(page: int = 1, box: object = None, span: object = None) -> dict[str, Any]:
    return {"page_no": page, "bbox": box, "charspan": span}


def bbox(
    left: object = 10,
    top: object = 790,
    right: object = 100,
    bottom: object = 770,
    origin: object = "BOTTOMLEFT",
) -> dict[str, Any]:
    return {"l": left, "t": top, "r": right, "b": bottom, "coord_origin": origin}


def item(label: str = "text", text: str = "words", **fields: Any) -> dict[str, Any]:
    return {"label": label, "text": text, "prov": [prov()], **fields}


def table(cells: list[dict[str, Any]], size: tuple[int, int], **fields: Any) -> Any:
    data = {"num_rows": size[0], "num_cols": size[1], "table_cells": cells}
    return {"label": "table", "data": data, "prov": [prov()], **fields}


def cell(row: int, col: int, text: str = "", **fields: Any) -> dict[str, Any]:
    return {
        "start_row_offset_idx": row,
        "end_row_offset_idx": row + 1,
        "start_col_offset_idx": col,
        "end_col_offset_idx": col + 1,
        "text": text,
        **fields,
    }


def group(*pointers: str) -> dict[str, Any]:
    return {"label": "unspecified", "children": [ref(p) for p in pointers]}


def content(
    body: list[str] | None = None, pages: int = 1, **collections: Any
) -> dict[str, Any]:
    """Build a DoclingDocument. Without ``body``, the texts are read in order."""
    if body is None:
        body = [f"#/texts/{n}" for n in range(len(collections.get("texts", [])))]
    return {
        "body": {"children": [ref(pointer) for pointer in body]},
        "pages": {str(number): PAGE for number in range(1, pages + 1)},
        **collections,
    }


def respond(document: dict[str, Any] | None, **fields: Any) -> ConvertResponse:
    return ConvertResponse.model_validate(
        {"status": "success", "document": {"json_content": document}, **fields}
    )


def scores(**pages: dict[str, object]) -> dict[str, Any]:
    return {"pages": {key.removeprefix("p"): value for key, value in pages.items()}}


def parse(document: dict[str, Any], **fields: Any) -> ParsedDocument:
    return parse_conversion(respond(document, **fields))


def texts(parsed: ParsedDocument, page: int = 0) -> list[str]:
    return [element.text for element in parsed.pages[page].elements]


def codes(parsed: ParsedDocument) -> list[WarningCode]:
    return [warning.code for warning in parsed.warnings]


def fixture_response(name: str) -> ConvertResponse:
    return ConvertResponse.model_validate(load_json(f"docling/{name}.json"))


# Recorded output


def test_recorded_pdf_gives_two_converted_pages_in_reading_order() -> None:
    parsed = parse_conversion(fixture_response("real_pdf_two_pages"))

    first, second = parsed.pages
    assert (first.page_number, second.page_number) == (1, 2)
    assert (first.status, second.status) == (PageStatus.OK, PageStatus.OK)
    assert [element.label for element in first.elements][:2] == [
        "page_header",
        "section_header",
    ]
    assert first.elements[0].layer == "furniture"
    assert first.elements[1].heading_level == 1
    assert first.layout_confidence == pytest.approx(0.9378, abs=1e-4)
    assert (first.parse_confidence, first.ocr_confidence) == (1.0, None)


def test_recorded_table_becomes_a_grid_with_markdown_text() -> None:
    parsed = parse_conversion(fixture_response("real_pdf_two_pages"))

    found = next(e for e in parsed.pages[1].elements if e.label == "table")
    assert found.table is not None
    assert (found.table.num_rows, found.table.num_cols) == (4, 4)
    assert found.text.startswith("| Region | Q1 |")


def test_page_image_is_renumbered_to_its_page() -> None:
    parsed = parse_conversion(fixture_response("real_png_page2"), page_number=7)

    assert [page.page_number for page in parsed.pages] == [7]
    assert parsed.pages[0].elements


# Failed and partial conversions


@pytest.mark.parametrize(
    "response",
    [respond(content(texts=[item()]), status="failure"), respond(None)],
    ids=["failure status", "no document"],
)
def test_conversion_without_result_has_no_pages(response: ConvertResponse) -> None:
    parsed = parse_conversion(response)

    assert parsed.pages == []
    assert codes(parsed) == [WarningCode.CONVERSION_ERROR]


def test_failed_page_image_keeps_its_page() -> None:
    parsed = parse_conversion(respond(None, status="failure"), page_number=3)

    assert [(p.page_number, p.status) for p in parsed.pages] == [(3, PageStatus.FAILED)]
    assert codes(parsed) == [WarningCode.CONVERSION_ERROR, WarningCode.PAGE_FAILED]


@pytest.mark.parametrize(
    ("component", "suffix"),
    [("model", " (model)"), ("/etc/secret", ""), (None, "")],
    ids=["known", "unknown", "absent"],
)
def test_server_error_text_is_never_repeated(
    component: str | None, suffix: str
) -> None:
    errors = [{"component_type": component, "error_message": "http://host/secret"}]

    parsed = parse_conversion(respond(None, status="failure", errors=errors))

    assert parsed.warnings[0].message == (
        f"docling-serve could not convert the file{suffix}"
    )


def test_partial_success_marks_lost_pages_as_failed() -> None:
    parsed = parse_conversion(fixture_response("synthetic_partial_success"))

    assert [page.status for page in parsed.pages] == [
        PageStatus.OK,
        PageStatus.FAILED,
        PageStatus.FAILED,
    ]
    assert [(w.code, w.page_number) for w in parsed.warnings] == [
        (WarningCode.CONVERSION_ERROR, None),
        (WarningCode.PAGE_FAILED, 2),
        (WarningCode.PAGE_FAILED, 3),
    ]
    assert parsed.pages[1].layout_confidence is None


@pytest.mark.parametrize(
    ("page", "page_scores", "status"),
    [
        (PAGE, {}, PageStatus.FAILED),
        (PAGE, scores(p1={"layout_score": 0.0}), PageStatus.BLANK),
        ({"size": {}}, scores(p1={"layout_score": 0.0}), PageStatus.FAILED),
    ],
    ids=["never scored", "scored and sized", "no size"],
)
def test_empty_page_of_a_partial_conversion(
    page: dict[str, Any], page_scores: dict[str, Any], status: PageStatus
) -> None:
    document = content(pages=0) | {"pages": {"1": page}}

    parsed = parse(document, status="partial_success", confidence=page_scores or None)

    assert parsed.pages[0].status is status


def test_error_naming_a_page_the_document_lacks_adds_it_as_failed() -> None:
    parsed = parse(content(texts=[item()]), errors=[{"page_no": 2}])

    assert [page.status for page in parsed.pages] == [PageStatus.OK, PageStatus.FAILED]


def test_error_on_a_page_with_content_does_not_fail_it() -> None:
    errors = [{"page_no": 1, "component_type": "model"}]

    parsed = parse(content(texts=[item()]), errors=errors)

    assert parsed.pages[0].status is PageStatus.OK
    assert [(w.code, w.page_number, w.message) for w in parsed.warnings] == [
        (WarningCode.CONVERSION_ERROR, 1, "Page 1 may be incomplete (model)")
    ]


@pytest.mark.parametrize("status", ["success", "partial_success"])
def test_page_image_without_pages_in_the_result_still_has_its_page(status: str) -> None:
    parsed = parse_conversion(respond({}, status=status), page_number=4)

    expected = PageStatus.BLANK if status == "success" else PageStatus.FAILED
    assert [(p.page_number, p.status) for p in parsed.pages] == [(4, expected)]


# Scores


def test_blank_page_has_no_layout_score() -> None:
    parsed = parse_conversion(fixture_response("synthetic_blank_page"))

    page = parsed.pages[0]
    assert page.status is PageStatus.BLANK
    assert page.layout_confidence is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (0.5, 0.5),
        (1.7, 1.0),
        (-0.2, 0.0),
        (float("nan"), None),
        (float("inf"), None),
        (None, None),
    ],
)
def test_scores_are_clamped_or_left_out(raw: float | None, expected: object) -> None:
    measured = {"layout_score": raw, "ocr_score": raw, "parse_score": raw}

    page = parse(content(texts=[item()]), confidence=scores(p1=measured)).pages[0]

    assert (
        page.layout_confidence,
        page.ocr_confidence,
        page.parse_confidence,
    ) == (expected, expected, expected)


def test_response_without_confidence_has_no_scores() -> None:
    page = parse(content(texts=[item()])).pages[0]

    assert page.layout_confidence is None


def test_score_keys_that_are_no_page_numbers_are_ignored() -> None:
    measured = {"pages": {"one": {"layout_score": 1.0}, "0": {"layout_score": 1.0}}}

    page = parse(content(texts=[item()]), confidence=measured).pages[0]

    assert page.layout_confidence is None


# The document tree


def test_tree_is_read_depth_first_parents_before_children() -> None:
    document = content(
        body=["#/groups/0", "#/texts/3"],
        texts=[item(text=name) for name in ("b", "c", "a", "d")],
        groups=[group("#/texts/2", "#/groups/1"), group("#/texts/0", "#/texts/1")],
    )

    assert texts(parse(document)) == ["a", "b", "c", "d"]


def test_cycles_dangling_and_repeated_references_read_each_item_once() -> None:
    document = content(
        body=["#/groups/0", "#/texts/9", "#/groups/0", "#/texts/0"],
        texts=[item(text="once", children=[ref("#/groups/0")])],
        groups=[group("#/groups/0", "#/texts/0", "#/texts/0")],
    )

    assert texts(parse(document)) == ["once"]


def test_very_deep_tree_is_read_without_recursion() -> None:
    depth = 20_000
    groups = [group(f"#/groups/{n + 1}") for n in range(depth)]
    groups.append(group("#/texts/0"))
    document = content(body=["#/groups/0"], texts=[item(text="deep")], groups=groups)

    assert texts(parse(document)) == ["deep"]


def test_items_the_body_does_not_reach_are_added_at_the_end() -> None:
    document = content(
        body=["#/texts/1"],
        texts=[item(text="orphan"), item(text="listed")],
    )

    assert texts(parse(document)) == ["listed", "orphan"]


def test_values_of_unexpected_types_count_as_absent() -> None:
    document = {
        "body": {"children": "not a list"},
        "pages": {"one": PAGE, "1": 5},
        "texts": [None, "text", item(text="kept", prov="nowhere"), item(text=5)],
        "name": "file",
    }

    parsed = parse(document)

    assert texts(parsed) == ["kept"]
    assert parsed.pages[0].width is None


def test_blank_elements_are_dropped_and_counted_once() -> None:
    document = content(texts=[item(text="  "), item(text=""), item(text="kept")])

    parsed = parse(document)

    assert texts(parsed) == ["kept"]
    assert [(w.code, w.message) for w in parsed.warnings] == [
        (WarningCode.BLANK_ELEMENTS_DROPPED, "Dropped 2 elements without text")
    ]


@pytest.mark.parametrize("layer", ["furniture", "background", "invisible", "notes"])
def test_every_content_layer_is_kept(layer: str) -> None:
    parsed = parse(content(texts=[item(content_layer=layer)]))

    assert [element.layer for element in parsed.pages[0].elements] == [layer]


@pytest.mark.parametrize(
    ("mimetype", "expected"),
    [
        (
            "application/vnd.openxmlformats-officedocument.presentationml.template",
            [False, True, True],
        ),
        ("application/vnd.oasis.opendocument.presentation", [False, True, True]),
        ("application/vnd.ms-powerpoint", [False, True, True]),
        # Keynote files comments and speaker notes alike, so both are flagged.
        ("application/vnd.apple.keynote", [True, True, True]),
        (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            [True] * 3,
        ),
        (None, [True] * 3),
    ],
    ids=["slides", "open slides", "old slides", "apple slides", "word", "unknown"],
)
def test_only_speaker_notes_of_a_presentation_are_not_comments(
    mimetype: str | None, expected: list[bool]
) -> None:
    document = content(
        body=["#/texts/0", "#/groups/0"],
        texts=[
            item(text="note", content_layer="notes"),
            item(text="remark", content_layer="notes", children=[ref("#/texts/2")]),
            item(text="reply"),
        ],
        groups=[
            {"label": "comment_section", "children": [ref("#/texts/1")]},
        ],
    )
    document["origin"] = {"mimetype": mimetype}

    parsed = parse(document)

    assert [e.text for e in parsed.pages[0].elements] == ["note", "remark", "reply"]
    assert [e.is_comment for e in parsed.pages[0].elements] == expected


def test_half_a_surrogate_pair_is_replaced() -> None:
    parsed = parse(content(texts=[item(label="text\ud800", text="a\ud800b")]))

    element = parsed.pages[0].elements[0]
    assert (element.text, element.label) == ("a\ufffdb", "text\ufffd")


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"label": "formula", "text": "", "orig": "E=mc2"}, "E=mc2"),
        (
            {
                "label": "key_value_region",
                "text": "",
                "graph": {"cells": [{"text": "Name"}, {"text": " "}, {"text": "Ann"}]},
            },
            "Name\nAnn",
        ),
        ({"label": "list_item", "marker": "4.", "enumerated": True}, "4. words"),
        ({"label": "list_item", "marker": "-", "enumerated": False}, "words"),
        (
            {
                "label": "list_item",
                "text": "4. done",
                "marker": "4.",
                "enumerated": True,
            },
            "4. done",
        ),
        (
            {
                "label": "list_item",
                "text": "2.5% interest",
                "marker": "2.",
                "enumerated": True,
            },
            "2. 2.5% interest",
        ),
        (
            {"label": "list_item", "text": "3.", "marker": "3.", "enumerated": True},
            "3.",
        ),
        (
            {
                "label": "list_item",
                "text": "4.\tdone",
                "marker": "4.",
                "enumerated": True,
            },
            "4.\tdone",
        ),
        ({"label": "checkbox_selected"}, "[x] words"),
        ({"label": "checkbox_unselected", "text": ""}, "[ ]"),
    ],
    ids=[
        "orig",
        "graph",
        "number",
        "bullet",
        "number kept",
        "number inside the first word",
        "only the number",
        "number before a tab",
        "ticked",
        "empty box",
    ],
)
def test_text_is_taken_from_wherever_docling_put_it(
    fields: dict[str, Any], expected: str
) -> None:
    parsed = parse(content(texts=[item() | fields]))

    assert texts(parsed) == [expected]


@pytest.mark.parametrize(("level", "expected"), [(2, 2), (10**30, 100), (None, None)])
def test_heading_level_stays_in_docling_range(level: object, expected: object) -> None:
    parsed = parse(content(texts=[item(label="section_header", level=level)]))

    assert parsed.pages[0].elements[0].heading_level == expected


# Pictures and captions


def test_picture_leaves_its_caption_to_the_caption_element() -> None:
    picture = {
        "label": "picture",
        "prov": [prov()],
        "children": [ref("#/texts/0")],
        "captions": [ref("#/texts/0")],
    }
    document = content(
        body=["#/pictures/0"],
        texts=[item(label="caption", text="Figure 1")],
        pictures=[picture],
    )

    parsed = parse(document)

    assert [(e.label, e.text) for e in parsed.pages[0].elements] == [
        ("picture", ""),
        ("caption", "Figure 1"),
    ]


def test_caption_shared_by_two_pictures_is_read_once() -> None:
    picture = {"label": "picture", "prov": [prov()], "captions": [ref("#/texts/0")]}
    missing = {"label": "chart", "prov": [prov()], "captions": [ref("#/texts/9")]}
    document = content(
        body=["#/pictures/0", "#/pictures/1", "#/pictures/2"],
        texts=[item(label="caption", text="Figure 1")],
        pictures=[picture, picture, missing],
    )

    assert texts(parse(document)) == ["", "Figure 1", "", ""]


def chart(data: object) -> dict[str, Any]:
    meta = {"tabular_chart": {"chart_data": data}}
    return {"label": "picture", "meta": meta, "prov": [prov()]}


def test_chart_data_becomes_the_text_and_grid_of_its_picture() -> None:
    data = {
        "num_rows": 2,
        "num_cols": 2,
        "table_cells": [
            cell(0, 1, "Q1"),
            cell(1, 0, "East"),
            cell(1, 1, "19.2"),
        ],
    }

    element = parse(content(body=["#/pictures/0"], pictures=[chart(data)])).pages[0]

    found = element.elements[0]
    assert found.text == "|  | Q1 |\n| --- | --- |\n| East | 19.2 |"
    assert found.table is not None
    assert (found.table.num_rows, found.table.num_cols) == (2, 2)


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (None, ""),
        ({"num_rows": 1, "num_cols": 1, "table_cells": []}, ""),
        ({"num_rows": 10**9, "num_cols": 10**9, "table_cells": [cell(0, 0, "a")]}, "a"),
    ],
    ids=["no data", "no cells", "oversized"],
)
def test_chart_without_a_usable_grid_keeps_what_it_has(
    data: object, expected: str
) -> None:
    parsed = parse(content(body=["#/pictures/0"], pictures=[chart(data)]))

    found = parsed.pages[0].elements[0]
    assert (found.label, found.text, found.table) == ("picture", expected, None)


# Formatted paragraphs, which docling splits into one item per run


def run(text: str, label: str = "text", layer: str = "body") -> dict[str, Any]:
    return item(label=label, text=text, content_layer=layer)


def inline(*pointers: str, layer: str = "body") -> dict[str, Any]:
    children = [ref(pointer) for pointer in pointers]
    return {"label": "inline", "content_layer": layer, "children": children}


def pointers(count: int) -> list[str]:
    return [f"#/texts/{n}" for n in range(count)]


def joined(
    runs: list[dict[str, Any]], mimetype: str | None = None, **parent: Any
) -> ParsedDocument:
    """Parse one inline group, held by ``parent`` when one is given."""
    groups = [inline(*pointers(len(runs)))]
    texts_ = [*runs]
    body = ["#/groups/0"]
    if parent:
        body = [f"#/texts/{len(runs)}"]
        texts_.append(item(children=[ref("#/groups/0")], **parent))
    document = content(body=body, texts=texts_, groups=groups)
    document["origin"] = {"mimetype": mimetype}
    return parse(document)


def test_runs_are_joined_with_the_spaces_they_carry() -> None:
    parsed = joined([run("x"), run("y"), run("z and"), run(" "), run("more.")])

    elements = parsed.pages[0].elements
    assert [(e.ref, e.label, e.text) for e in elements] == [
        ("#/groups/0", "text", "xyz and more.")
    ]
    assert elements[0].box is None
    assert parsed.warnings == []


def test_joined_runs_cover_the_boxes_of_all_of_them() -> None:
    positions = [
        [prov(box=bbox())],
        [prov(box=bbox(left=200, top=700, right=300, bottom=600))],
    ]
    runs = [run("a ") | {"prov": positions[0]}, run("b") | {"prov": positions[1]}]

    element = joined(runs).pages[0].elements[0]

    assert (element.text, element.box) == ("a b", Box(10, 10, 300, 200))


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"label": "list_item", "marker": "1.", "enumerated": True}, "1. Pay now."),
        ({"label": "list_item", "enumerated": False}, "Pay now."),
        (
            {"label": "section_header", "level": 2, "mimetype": "text/markdown"},
            "Pay now.",
        ),
        ({"label": "title", "mimetype": "text/markdown"}, "Pay now."),
        ({"label": "caption"}, "Pay now."),
    ],
    ids=["numbered", "bulleted", "heading", "title", "caption"],
)
def test_item_without_text_of_its_own_takes_the_joined_runs(
    fields: dict[str, Any], expected: str
) -> None:
    parsed = joined([run("Pay "), run("now.")], text="", **fields)

    elements = parsed.pages[0].elements
    assert [(e.label, e.text) for e in elements] == [(fields["label"], expected)]
    assert elements[0].heading_level == fields.get("level")
    assert parsed.warnings == []


WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
SLIDES = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
OPEN_TEXT = "application/vnd.oasis.opendocument.text"


@pytest.mark.parametrize(
    ("mimetype", "label"),
    [
        ("text/html", "title"),
        ("text/html", "section_header"),
        (WORD, "title"),
        ("application/msword", "title"),
        (None, "title"),
        (None, "section_header"),
    ],
)
def test_paragraph_below_an_empty_heading_does_not_become_the_heading(
    mimetype: str | None, label: str
) -> None:
    parsed = joined([run("Pay "), run("now.")], mimetype=mimetype, label=label, text="")

    elements = parsed.pages[0].elements
    assert [(e.label, e.text) for e in elements] == [("text", "Pay now.")]
    assert codes(parsed) == [WarningCode.BLANK_ELEMENTS_DROPPED]


@pytest.mark.parametrize(
    ("mimetype", "label"),
    [(WORD, "section_header"), (SLIDES, "title"), (OPEN_TEXT, "section_header")],
    ids=["word heading", "slide title", "open document heading"],
)
def test_formatted_heading_of_an_office_file_keeps_its_level(
    mimetype: str, label: str
) -> None:
    parsed = joined([run("Pay "), run("now.")], mimetype=mimetype, label=label, text="")

    elements = parsed.pages[0].elements
    assert [(e.label, e.text) for e in elements] == [(label, "Pay now.")]
    assert parsed.warnings == []


def test_heading_takes_only_the_group_that_comes_first() -> None:
    heading = item(label="section_header", text="")
    heading["children"] = [ref("#/texts/0"), ref("#/groups/0")]
    document = content(
        body=["#/texts/3"],
        texts=[item(text="Body."), run("Pay "), run("now."), heading],
        groups=[inline("#/texts/1", "#/texts/2")],
    )
    document["origin"] = {"mimetype": WORD}

    assert texts(parse(document)) == ["Body.", "Pay now."]


@pytest.mark.parametrize(
    ("file_name", "expected"),
    [("readme.MD", ["Pay ", "now."]), ("page.html", ["Pay now."])],
    ids=["markdown read as html", "html"],
)
def test_runs_of_markdown_read_as_html_stay_apart(
    file_name: str, expected: list[str]
) -> None:
    document = content(
        body=["#/groups/0"],
        texts=[run("Pay "), run("now.")],
        groups=[inline("#/texts/0", "#/texts/1")],
    )
    document["origin"] = {"mimetype": "text/html", "filename": file_name}

    assert [t.strip() for t in texts(parse(document))] == [t.strip() for t in expected]


def test_word_footnote_filed_as_furniture_is_still_part_of_the_document() -> None:
    document = content(
        texts=[
            item(label="footnote", text="1 See the annex.", content_layer="furniture"),
            item(text="Page 3", content_layer="furniture"),
        ]
    )

    elements = parse(document).pages[0].elements

    assert [e.is_parasitic for e in elements] == [False, True]


def test_item_with_text_of_its_own_keeps_it() -> None:
    parsed = joined([run("Pay "), run("now.")], text="Terms", label="list_item")

    assert texts(parsed) == ["Terms", "Pay now."]


def test_second_formatted_paragraph_of_an_item_stands_on_its_own() -> None:
    entry = item(label="list_item", text="")
    entry["children"] = [ref("#/groups/0"), ref("#/groups/1")]
    document = content(
        body=["#/texts/0"],
        texts=[entry, run("one "), run("two"), run("three "), run("four")],
        groups=[
            inline("#/texts/1", "#/texts/2"),
            inline("#/texts/3", "#/texts/4"),
        ],
    )

    assert texts(parse(document)) == ["one two", "three four"]


@pytest.mark.parametrize(
    ("runs", "label", "expected"),
    [
        ([run("Area "), run("a=b^2", "formula")], "text", "Area $a=b^2$"),
        ([run("a", "formula"), run("b", "formula")], "formula", "ab"),
        ([run("x = ", "code"), run("1", "code")], "code", "x = 1"),
        ([run("Use "), run("x=1", "code")], "text", "Use x=1"),
    ],
    ids=["formula in prose", "only formulas", "only code", "code in prose"],
)
def test_runs_of_one_kind_keep_it_and_formulas_in_prose_are_marked(
    runs: list[dict[str, Any]], label: str, expected: str
) -> None:
    elements = joined(runs).pages[0].elements

    assert [(e.label, e.text) for e in elements] == [(label, expected)]


def test_runs_on_another_layer_stay_apart() -> None:
    parsed = joined([run("seen "), run("unseen", layer="invisible"), run("too")])

    assert [(e.layer, e.text) for e in parsed.pages[0].elements] == [
        ("body", "seen too"),
        ("invisible", "unseen"),
    ]


def test_hidden_runs_are_not_moved_into_a_visible_item() -> None:
    document = content(
        body=["#/texts/1"],
        texts=[
            run("unseen", layer="invisible"),
            item(label="list_item", text="", children=[ref("#/groups/0")]),
        ],
        groups=[inline("#/texts/0", layer="invisible")],
    )

    elements = parse(document).pages[0].elements

    assert [(e.label, e.layer, e.text) for e in elements] == [
        ("text", "invisible", "unseen")
    ]


def test_group_without_runs_and_broken_links_in_a_group_are_harmless() -> None:
    document = content(
        body=["#/groups/0", "#/groups/1"],
        texts=[run("a"), run("b")],
        groups=[
            inline("#/groups/0", "#/pictures/0", "#/texts/9"),
            inline("#/texts/0", "#/texts/0", "#/pictures/0", "#/texts/1"),
        ],
        pictures=[{"label": "picture", "prov": [prov()]}],
    )

    parsed = parse(document)

    assert sorted(texts(parsed)) == ["", "ab"]


def test_recorded_word_file_reads_as_its_paragraphs() -> None:
    parsed = parse_conversion(fixture_response("real_docx_formatted"))

    elements = [e for e in parsed.pages[0].elements if not e.is_comment]
    assert [(e.label, e.text) for e in elements] == [
        ("section_header", "Payment terms"),
        ("text", "Fees are not refundable."),
        ("text", "xyz"),
        ("list_item", "1. Pay within 30 days of the invoice."),
        ("list_item", "2. 2.5% interest applies to late payments."),
        ("list_item", "Keep the original receipt."),
        ("text", "The area is $a=b^2$ in total."),
        ("text", "The delivery date is fixed."),
        (
            "table",
            "| Item | Amount |\n| --- | --- |\n| Total 42. | 10 m2 unpaid |",
        ),
        ("text", "End."),
    ]
    assert parsed.warnings == []


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (
            "real_html_empty_heading",
            [("text", "Body bold under an empty heading."), ("text", "Plain end.")],
        ),
        (
            "real_md_formatted_heading",
            [("section_header", "Formatted heading"), ("text", "Body two here.")],
        ),
    ],
    ids=["empty heading in html", "formatted heading in markdown"],
)
def test_recorded_runs_below_a_heading(
    name: str, expected: list[tuple[str, str]]
) -> None:
    parsed = parse_conversion(fixture_response(name))

    assert [(e.label, e.text) for e in parsed.pages[0].elements] == expected


def test_recorded_slides_read_as_paragraphs_with_positions_in_points() -> None:
    parsed = parse_conversion(fixture_response("real_pptx_deck"))

    first, second = parsed.pages
    assert [(page.width, page.height) for page in parsed.pages] == [(720, 540)] * 2
    assert [(e.label, e.text, e.is_comment) for e in first.elements] == [
        ("title", "Quarterly review", False),
        ("list_item", "Revenue rose strongly.", False),
        ("list_item", "Costs fell", False),
        ("list_item", "alpha beta", False),
        ("text", "Speaker note: mention the depot.", False),
        ("text", "Internal review remark.", True),
    ]
    assert first.elements[0].box == pytest.approx((36, 21.625, 684, 111.625), abs=0.01)
    assert first.elements[1].box == pytest.approx((36, 126, 684, 482.375), abs=0.01)
    assert [e.label for e in second.elements] == [
        "title",
        "caption",
        "picture",
        "table",
    ]
    figures = second.elements[2]
    assert figures.text == (
        "|  | Q1 | Q2 |\n| --- | --- | --- |\n| East | 19.2 | 22.3 |"
        "\n| West | 21.4 | 28.6 |"
    )
    assert figures.table is not None


def test_recorded_workbook_has_no_sizes_and_no_boxes() -> None:
    parsed = parse_conversion(fixture_response("real_xlsx_workbook"))

    assert [(page.width, page.height) for page in parsed.pages] == [(None, None)] * 2
    assert all(e.box is None for page in parsed.pages for e in page.elements)
    chart_text = next(e.text for e in parsed.pages[0].elements if e.label == "picture")
    assert chart_text.startswith("|  | Q1 | Q2 |")


# Positions


@pytest.mark.parametrize(
    ("box", "expected"),
    [
        (bbox(), Box(10, 10, 100, 30)),
        (bbox(top=10, bottom=30, origin="TOPLEFT"), Box(10, 10, 100, 30)),
        (bbox(left=100, top=770, right=10, bottom=790), Box(10, 10, 100, 30)),
        (bbox(left=-5, top=900, right=700, bottom=-9), Box(0, 0, 600, 800)),
    ],
    ids=["bottom left origin", "top left origin", "swapped edges", "off the page"],
)
def test_boxes_are_converted_to_top_left_points(box: object, expected: Box) -> None:
    parsed = parse(content(texts=[item(prov=[prov(box=box)])]))

    assert parsed.pages[0].elements[0].box == expected


@pytest.mark.parametrize(
    "box",
    [
        None,
        bbox(left=float("nan")),
        bbox(right=10**400),
        bbox(top=True),
        bbox(origin=None),
        bbox(left=50, right=50),
    ],
    ids=["absent", "not finite", "too large", "boolean", "no origin", "no area"],
)
def test_unusable_boxes_are_left_out(box: object) -> None:
    parsed = parse(content(texts=[item(prov=[prov(box=box)])]))

    assert parsed.pages[0].elements[0].box is None


@pytest.mark.parametrize(
    "size",
    [{"width": 0, "height": 0}, {"width": 600}, {"width": 600, "height": float("inf")}],
    ids=["zero", "missing", "infinite"],
)
def test_page_without_a_size_gives_no_boxes(size: dict[str, Any]) -> None:
    document = content(texts=[item(prov=[prov(box=bbox())])])
    document["pages"] = {"1": {"size": size}}

    page = parse(document).pages[0]

    assert (page.width, page.height, page.elements[0].box) == (None, None, None)


PRESENTATION = "application/vnd.openxmlformats-officedocument.presentationml."


@pytest.mark.parametrize(
    ("mimetype", "per_point", "measured"),
    [
        ("application/pdf", 1, True),
        (None, 1, True),
        (f"{PRESENTATION}slideshow", 12_700, True),
        ("application/vnd.ms-powerpoint", 12_700, True),
        ("application/vnd.ms-excel", 1, False),
        ("application/vnd.oasis.opendocument.spreadsheet", 1, False),
    ],
    ids=["pdf", "unknown", "slides", "old slides", "old workbook", "open workbook"],
)
def test_the_source_format_decides_the_unit_of_coordinates(
    mimetype: str | None, per_point: int, measured: bool
) -> None:
    size = {"width": 600 * per_point, "height": 800 * per_point}
    edges = (edge * per_point for edge in (10, 10, 100, 30))
    position = prov(box=bbox(*edges, origin="TOPLEFT"))
    document = content(texts=[item(prov=[position])])
    document["pages"] = {"1": {"size": size}}
    document["origin"] = {"mimetype": mimetype}

    page = parse(document).pages[0]

    expected = (600, 800, Box(10, 10, 100, 30)) if measured else (None, None, None)
    assert (page.width, page.height, page.elements[0].box) == expected


def test_boxes_on_one_page_are_joined_and_text_is_not_touched() -> None:
    positions = [
        prov(box=bbox(), span=[0, 4]),
        prov(box=bbox(left=200, top=700, right=300, bottom=600), span=[5, 9]),
    ]
    code = item(label="code", text="    x = 1", prov=positions)

    element = parse(content(texts=[code])).pages[0].elements[0]

    assert element.text == "    x = 1"
    assert element.box == Box(10, 10, 300, 200)


def test_item_across_two_pages_is_split_by_character_ranges() -> None:
    positions = [prov(1, bbox(), [0, 5]), prov(2, bbox(), [6, 10])]
    document = content(texts=[item(text="first rest", prov=positions)], pages=2)

    parsed = parse(document)

    assert [texts(parsed, 0), texts(parsed, 1)] == [["first"], ["rest"]]
    assert all(page.elements[0].box == Box(10, 10, 100, 30) for page in parsed.pages)


@pytest.mark.parametrize(
    ("joined", "spans", "expected"),
    [
        # A hyphen that split a word is removed with the space.
        (
            "shall indemnify the landlord",
            ([0, 12], [13, 30]),
            [["shall indemnify"], ["the landlord"]],
        ),
        # A hyphen that belongs to the word stays; only the space goes.
        (
            "see the X-ray of it",
            ([0, 10], [11, 20]),
            [["see the X-ray"], ["of it"]],
        ),
        # Nothing follows the split word on the second page.
        ("shall indemnify", ([0, 12], [13, 17]), [["shall indemnify"], []]),
    ],
    ids=["soft_break", "kept_hyphen", "only_the_word"],
)
def test_a_word_split_by_a_hyphen_at_a_page_break_stays_with_its_start(
    joined: str, spans: tuple[list[int], list[int]], expected: list[list[str]]
) -> None:
    # docling computes the ranges before it removes the space and the hyphen.
    positions = [prov(1, span=spans[0]), prov(2, span=spans[1])]

    parsed = parse(content(texts=[item(text=joined, prov=positions)], pages=2))

    assert [texts(parsed, 0), texts(parsed, 1)] == expected


def test_a_page_that_holds_only_a_split_word_gets_no_element() -> None:
    # "shall indem-" + "nify" + "the landlord".
    positions = [prov(1, span=[0, 12]), prov(2, span=[13, 17]), prov(3, span=[16, 28])]
    joined = item(text="shall indemnify the landlord", prov=positions)

    parsed = parse(content(texts=[joined], pages=3))

    assert [texts(parsed, n) for n in range(3)] == [
        ["shall indemnify"],
        [],
        ["the landlord"],
    ]


def test_a_hyphen_join_before_a_plain_join_splits_three_pages() -> None:
    # "shall indem-" + "nify the" + "landlord now", as docling records them.
    positions = [prov(1, span=[0, 12]), prov(2, span=[13, 21]), prov(3, span=[20, 32])]
    joined = item(text="shall indemnify the landlord now", prov=positions)

    parsed = parse(content(texts=[joined], pages=3))

    assert [texts(parsed, n) for n in range(3)] == [
        ["shall indemnify"],
        ["the"],
        ["landlord now"],
    ]


def test_list_number_goes_with_the_first_part_only() -> None:
    positions = [prov(1, span=[0, 5]), prov(2, span=[6, 10])]
    entry = item(
        label="list_item",
        text="first rest",
        marker="1.",
        enumerated=True,
        prov=positions,
    )

    parsed = parse(content(texts=[entry], pages=2))

    assert [texts(parsed, 0), texts(parsed, 1)] == [["1. first"], ["rest"]]


@pytest.mark.parametrize(
    "spans",
    [
        ([1, 5], [6, 10]),
        ([0, 5], [6, 9]),
        ([0, 4], [4, 10]),
        ([0, 7], [6, 10]),
        ([0, 3], [4, 10]),
        ([0, 5], [6, 13]),
        (None, None),
    ],
    ids=[
        "late start",
        "short end",
        "touching",
        "overlap",
        "inside a word",
        "too far past the end",
        "no ranges",
    ],
)
def test_unusable_character_ranges_keep_the_text_on_the_first_page(
    spans: tuple[object, object],
) -> None:
    positions = [prov(1, span=spans[0]), prov(2, span=spans[1])]

    parsed = parse(content(texts=[item(text="first rest", prov=positions)], pages=2))

    assert texts(parsed, 0) == ["first rest"]
    assert parsed.pages[1].elements == []


def test_item_without_a_position_follows_the_item_before_it() -> None:
    document = content(
        texts=[
            item(text="a", prov=[prov(2)]),
            item(text="b", prov=[]),
            item(text="c", prov=[{"page_no": -1}]),
        ],
        pages=2,
    )

    assert texts(parse(document), 1) == ["a", "b", "c"]


# Tables and what only looks like one


def test_swallowed_text_replaces_the_table_without_structure() -> None:
    parsed = parse_conversion(fixture_response("synthetic_ki002_table_no_structure"))

    elements = parsed.pages[0].elements
    assert [element.label for element in elements] == ["section_header", *["text"] * 5]
    assert all(element.table is None and element.box for element in elements)
    assert elements[1].text.startswith("Left column text 0")


def test_swallowed_text_is_found_through_the_cell_alone() -> None:
    wrapper = table([cell(0, 0, ref=ref("#/groups/0"))], (1, 1))
    document = content(
        body=["#/tables/0", "#/texts/1"],
        texts=[item(text="inside"), item(text="after")],
        tables=[wrapper],
        groups=[group("#/texts/0")],
    )

    assert texts(parse(document)) == ["inside", "after"]


def test_recovered_text_in_columns_is_flagged_as_possibly_out_of_order() -> None:
    parsed = parse_conversion(fixture_response("synthetic_ki002_table_no_structure"))

    assert [(w.code, w.page_number, w.message) for w in parsed.warnings] == [
        (
            WarningCode.READING_ORDER_UNRELIABLE,
            1,
            (
                "Text recovered from a table region on page 1 stands in side-by-side "
                "columns; its reading order may be wrong"
            ),
        )
    ]


def placed(left: float, top: float, width: float = 100) -> dict[str, Any]:
    box = bbox(left, top, left + width, top + 20, origin="TOPLEFT")
    return item(prov=[prov(box=box)])


@pytest.mark.parametrize(
    ("recovered", "flagged"),
    [
        ([placed(0, 0), placed(200, 0), placed(0, 30), placed(200, 30)], True),
        ([placed(0, 0), placed(0, 30), placed(200, 0), placed(200, 30)], True),
        ([placed(0, 0), placed(0, 30), placed(0, 60)], False),
        ([placed(0, 0), placed(200, 0)], False),
        ([placed(0, 0), placed(0, 30), placed(200, 0)], False),
        ([placed(0, 0), placed(0, 30), placed(200, 100), placed(200, 130)], False),
        (
            [
                *(placed(left, top) for top in (0, 30) for left in (0, 200)),
                placed(0, 60, width=400),
            ],
            True,
        ),
        ([item(), item(), item(), item()], False),
    ],
    ids=[
        "row by row",
        "column by column",
        "one column",
        "label and value",
        "one box beside two",
        "one column after the other",
        "columns and a full line",
        "no positions",
    ],
)
def test_only_side_by_side_columns_are_flagged(
    recovered: list[dict[str, Any]], flagged: bool
) -> None:
    wrapper = table([cell(0, 0, ref=ref("#/groups/0"))], (1, 1))
    children = group(*(f"#/texts/{n}" for n in range(len(recovered))))
    document = content(
        body=["#/tables/0"], texts=recovered, tables=[wrapper], groups=[children]
    )

    parsed = parse(document)

    expected = [WarningCode.READING_ORDER_UNRELIABLE] if flagged else []
    assert codes(parsed) == expected


@pytest.mark.parametrize(
    "wrapper",
    [
        table([], (0, 0)),
        table([cell(0, 0, ref=ref("#/groups/0"))], (1, 1)),
    ],
    ids=["no cells", "empty rich cell"],
)
def test_table_region_without_any_text_is_kept(wrapper: dict[str, Any]) -> None:
    document = content(body=["#/tables/0"], tables=[wrapper], groups=[group()])

    elements = parse(document).pages[0].elements

    assert [(e.label, e.text, e.table) for e in elements] == [("table", "", None)]


def test_table_without_cells_gives_way_to_its_child_texts() -> None:
    wrapper = table([], (0, 0), children=[ref("#/texts/0")])
    document = content(
        body=["#/tables/0"], texts=[item(text="loose")], tables=[wrapper]
    )

    assert [(e.label, e.text) for e in parse(document).pages[0].elements] == [
        ("text", "loose")
    ]


def test_table_claiming_no_rows_keeps_its_cell_text() -> None:
    wrapper = table([cell(0, 0, "a"), cell(0, 1, "b")], (0, 0))

    element = parse(content(body=["#/tables/0"], tables=[wrapper])).pages[0].elements[0]

    assert (element.text, element.table) == ("a\nb", None)


def test_oversized_table_keeps_its_text_without_a_grid() -> None:
    wrapper = table([cell(0, 0, "a"), cell(0, 1, " ")], (10**9, 10**9))

    element = parse(content(body=["#/tables/0"], tables=[wrapper])).pages[0].elements[0]

    assert (element.text, element.table) == ("a", None)


def test_one_column_table_stays_a_table() -> None:
    wrapper = table([cell(0, 0, "a"), cell(1, 0, "b")], (2, 1))

    element = parse(content(body=["#/tables/0"], tables=[wrapper])).pages[0].elements[0]

    assert element.table is not None
    assert element.table.num_cols == 1


def test_table_caption_is_read_once_after_the_table() -> None:
    wrapper = table(
        [cell(0, 0, "a")],
        (1, 1),
        children=[ref("#/texts/0")],
        captions=[ref("#/texts/0")],
    )
    document = content(
        body=["#/tables/0"],
        texts=[item(label="caption", text="Table 1")],
        tables=[wrapper],
    )

    assert [e.label for e in parse(document).pages[0].elements] == ["table", "caption"]


def rich_table(cell_text: str, **collections: Any) -> ParsedDocument:
    """Parse a two column table whose second cell points to group 0."""
    wrapper = table(
        [cell(0, 0, "Key"), cell(0, 1, cell_text, ref=ref("#/groups/0"))],
        (1, 2),
        children=[ref("#/groups/0")],
    )
    return parse(content(body=["#/tables/0"], tables=[wrapper], **collections))


def test_empty_rich_cell_takes_the_text_of_its_items() -> None:
    parsed = rich_table(
        "",
        texts=[item(label="checkbox_selected", text="yes"), item(text=" ")],
        groups=[group("#/texts/0", "#/texts/1")],
    )

    assert texts(parsed) == ["| Key | [x] yes |\n| --- | --- |"]
    assert parsed.warnings == []


def test_items_the_cell_already_says_are_not_repeated() -> None:
    parsed = rich_table(
        "alpha beta",
        texts=[item(text="alpha"), item(text="beta")],
        groups=[group("#/texts/0", "#/texts/1")],
    )

    assert len(parsed.pages[0].elements) == 1


def test_pieces_of_a_cell_that_split_words_are_not_repeated() -> None:
    parsed = rich_table(
        "Total 42. 10 m2 unpaid",
        texts=[item(text=t) for t in ("Total ", "42", ".", "10 m", "2", " un", "paid")],
        groups=[group(*(f"#/texts/{n}" for n in range(7)))],
    )

    assert [e.label for e in parsed.pages[0].elements] == ["table"]


def test_item_saying_more_than_the_cell_is_kept() -> None:
    parsed = rich_table(
        "alpha", texts=[item(text="alpha and more")], groups=[group("#/texts/0")]
    )

    assert texts(parsed)[1:] == ["alpha and more"]


def test_picture_in_a_cell_stays_an_element() -> None:
    parsed = rich_table(
        "logo",
        pictures=[{"label": "picture", "prov": [prov()]}],
        groups=[group("#/pictures/0")],
    )

    assert [e.label for e in parsed.pages[0].elements] == ["table", "picture"]


def test_long_chain_of_tables_in_cells_is_read_without_recursion() -> None:
    length = 5_000
    chain = [
        table([cell(0, 0, f"t{n}", ref=ref(f"#/tables/{n + 1}"))], (1, 1))
        for n in range(length)
    ]

    parsed = parse(content(body=["#/tables/0"], tables=chain))

    assert len(parsed.pages[0].elements) == length


# Merging conversions


def page(number: int, status: PageStatus = PageStatus.OK, text: str = "") -> ParsedPage:
    elements = [ParsedElement(ref="#/texts/0", label="text", text=text)] if text else []
    return ParsedPage(number, status=status, elements=elements)


def document(*pages: ParsedPage) -> ParsedDocument:
    return ParsedDocument(list(pages))


def failed_conversion(number: int) -> ParsedDocument:
    return parse_conversion(respond(None, status="failure"), page_number=number)


@pytest.mark.parametrize(
    ("first", "later", "expected"),
    [
        (page(1, text="old"), page(1, text="new"), "new"),
        (page(1, text="old"), page(1, PageStatus.FAILED), "old"),
        (page(1, text="old"), page(1, PageStatus.BLANK), "old"),
        (page(1, PageStatus.BLANK), page(1, text="new"), "new"),
    ],
    ids=["later wins", "not a failed page", "not a blank page", "content over blank"],
)
def test_later_conversion_wins_unless_it_is_worse(
    first: ParsedPage, later: ParsedPage, expected: str
) -> None:
    merged = merge_documents([document(first), document(later)], page_total=None)

    assert texts(merged) == [expected]


def test_recovered_page_is_no_longer_reported_as_lost() -> None:
    merged = merge_documents(
        [failed_conversion(1), document(page(1, text="x"))], page_total=None
    )

    assert codes(merged) == [WarningCode.CONVERSION_ERROR]


def test_page_lost_twice_is_reported_once() -> None:
    merged = merge_documents(
        [failed_conversion(1), failed_conversion(1)], page_total=None
    )

    assert codes(merged).count(WarningCode.PAGE_FAILED) == 1


def test_pages_nobody_converted_are_added_as_failed() -> None:
    merged = merge_documents([document(page(2, text="x"))], page_total=3)

    assert [(p.page_number, p.status) for p in merged.pages] == [
        (1, PageStatus.FAILED),
        (2, PageStatus.OK),
        (3, PageStatus.FAILED),
    ]
    assert [(w.code, w.page_number) for w in merged.warnings] == [
        (WarningCode.PAGE_FAILED, 1),
        (WarningCode.PAGE_FAILED, 3),
    ]


def test_page_beyond_the_reported_total_is_kept_and_reported() -> None:
    merged = merge_documents([document(page(1), page(2))], page_total=1)

    assert len(merged.pages) == 2
    assert codes(merged) == [WarningCode.PAGE_COUNT_MISMATCH]


def test_absurd_page_total_creates_a_bounded_number_of_pages() -> None:
    merged = merge_documents([document(page(1))], page_total=10**12)

    assert len(merged.pages) == 5_001
    assert merged.warnings[0].code is WarningCode.PAGE_COUNT_MISMATCH


def test_without_a_page_total_nothing_is_added() -> None:
    merged = merge_documents([document(page(3))], page_total=None)

    assert [p.page_number for p in merged.pages] == [3]
    assert merged.warnings == []


def full_page(text: str = "a whole page of words") -> ParsedPage:
    return page(1, text=text)


def furniture_only() -> ParsedPage:
    number = ParsedElement(ref="#/texts/0", label="page_footer", text="12")
    hidden = ParsedElement(ref="#/texts/1", label="text", text="x", layer="invisible")
    return ParsedPage(1, elements=[number, hidden])


def picture_only() -> ParsedPage:
    picture = ParsedElement(ref="#/pictures/0", label="picture", text="")
    return ParsedPage(1, elements=[picture])


@pytest.mark.parametrize("later", [furniture_only, picture_only])
def test_page_without_readable_text_does_not_replace_a_full_one(
    later: Callable[[], ParsedPage],
) -> None:
    merged = merge_documents(
        [document(full_page()), document(later())], page_total=None
    )

    assert texts(merged) == ["a whole page of words"]
    assert merged.warnings == []


@pytest.mark.parametrize(
    ("first", "later", "expected"),
    [
        (picture_only(), page(1, PageStatus.BLANK), [""]),
        (page(1, PageStatus.BLANK), picture_only(), [""]),
        (picture_only(), full_page("text"), ["text"]),
        (furniture_only(), picture_only(), [""]),
    ],
    ids=["not lost to a blank", "over a blank", "text wins", "later of two wins"],
)
def test_pages_without_readable_text_are_still_ranked_above_blank_ones(
    first: ParsedPage, later: ParsedPage, expected: list[str]
) -> None:
    merged = merge_documents([document(first), document(later)], page_total=None)

    assert texts(merged) == expected


@pytest.mark.parametrize(("text", "warned"), [("12", True), ("a whole page", False)])
def test_replacement_with_far_less_text_is_kept_and_reported(
    text: str, warned: bool
) -> None:
    merged = merge_documents(
        [document(full_page()), document(full_page(text))], page_total=None
    )

    assert texts(merged) == [text]
    expected = [(WarningCode.PAGE_TEXT_REDUCED, 1)] if warned else []
    assert [(w.code, w.page_number) for w in merged.warnings] == expected


def out_of_order(part: ParsedDocument, number: int) -> ParsedDocument:
    code = WarningCode.READING_ORDER_UNRELIABLE
    part.warnings.append(
        ProcessingWarning(code=code, message="columns", page_number=number)
    )
    return part


@pytest.mark.parametrize(
    ("first", "later", "kept"),
    [
        (True, False, []),
        (False, True, [1]),
        (True, True, [1]),
    ],
    ids=["replaced page", "replacing page", "both"],
)
def test_reading_order_warning_follows_the_version_of_the_page_that_is_kept(
    first: bool, later: bool, kept: list[int]
) -> None:
    parts = [document(page(1, text="old")), document(page(1, text="new"))]
    for part, flagged in zip(parts, (first, later), strict=True):
        if flagged:
            out_of_order(part, 1)

    merged = merge_documents(parts, page_total=None)

    assert [w.page_number for w in merged.warnings] == kept


def test_reading_order_warning_stays_when_its_page_is_not_replaced() -> None:
    first = out_of_order(document(page(1, text="old")), 1)

    merged = merge_documents(
        [first, document(page(1, PageStatus.BLANK))], page_total=None
    )

    assert [w.code for w in merged.warnings] == [WarningCode.READING_ORDER_UNRELIABLE]


def sized(width: float, height: float, box: Box | None = None) -> ParsedPage:
    element = ParsedElement(ref="#/texts/0", label="text", text="words", box=box)
    return ParsedPage(1, width=width, height=height, elements=[element])


@pytest.mark.parametrize(
    ("image", "size"),
    [((2550, 3300), (612, 792)), ((3300, 2550), (792, 612))],
    ids=["upright", "turned"],
)
def test_page_image_takes_the_unit_of_the_page_it_replaces(
    image: tuple[int, int], size: tuple[int, int]
) -> None:
    later = sized(*image, box=Box(250, 500, 1000, 1500))
    unplaced = ParsedElement(ref="#/texts/1", label="text", text="more")
    later.elements.append(unplaced)

    merged = merge_documents(
        [document(sized(612, 792)), document(later)], page_total=None
    )

    found = merged.pages[0]
    assert (found.width, found.height) == pytest.approx(size)
    assert found.elements[0].box == pytest.approx((60, 120, 240, 360))
    assert found.elements[1].box is None
    assert later.width == image[0]


def test_replacement_keeps_its_unit_when_the_earlier_page_has_no_size() -> None:
    earlier = ParsedPage(1, status=PageStatus.FAILED)

    merged = merge_documents(
        [document(earlier), document(sized(2550, 3300))], page_total=None
    )

    assert (merged.pages[0].width, merged.pages[0].height) == (2550, 3300)


def test_captions_and_footnotes_know_their_table_wherever_they_are_listed() -> None:
    grid = table(
        [cell(0, 0, "a"), cell(0, 1, "b")],
        (1, 2),
        captions=[ref("#/texts/0")],
        footnotes=[ref("#/texts/1")],
    )
    document = content(
        body=["#/texts/0", "#/tables/0", "#/texts/1"],
        texts=[item("caption", "Table 1"), item("footnote", "Note")],
        tables=[grid],
    )

    elements = parse(document).pages[0].elements

    assert [
        (e.text == "Table 1" or e.text == "Note", e.linked_ref) for e in elements
    ] == [
        (True, "#/tables/0"),
        (False, None),
        (True, "#/tables/0"),
    ]


def _false_table(*boxes: dict[str, Any]) -> dict[str, Any]:
    """A region read as a table that holds one text item per box."""
    wrapper = table([{**cell(0, 0), "ref": ref("#/groups/0")}], (1, 1))
    return content(
        body=["#/tables/0"],
        texts=[item(text=f"t{n}", prov=[prov(1, box)]) for n, box in enumerate(boxes)],
        tables=[wrapper],
        groups=[group(*(f"#/texts/{n}" for n in range(len(boxes))))],
    )


def test_paragraphs_in_columns_read_as_a_table_are_put_in_order_again() -> None:
    columns = [
        bbox(left, top, left + 200, top - 80)
        for top in (700, 600)
        for left in (50, 320)
    ]

    page = parse(_false_table(*columns)).pages[0]

    assert page.misread_refs == {f"#/texts/{n}" for n in range(4)}
    assert [e.text for e in page.elements] == ["t0", "t1", "t2", "t3"]


@pytest.mark.parametrize(
    "boxes",
    [
        # Labels and values, or the cells of a table that was not analysed.
        [bbox(x, y, x + 100, y - 12) for y in (700, 680) for x in (50, 320)],
        # One paragraph next to single lines.
        [
            bbox(x, y, x + 200, y - h)
            for y, h in ((700, 80), (600, 12))
            for x in (50, 320)
        ],
        # A single boxed sentence.
        [bbox(50, 700, 500, 640)],
    ],
    ids=["rows", "mixed", "one_item"],
)
def test_other_text_from_a_false_table_keeps_the_order_of_docling(
    boxes: list[dict[str, Any]],
) -> None:
    page = parse(_false_table(*boxes)).pages[0]

    assert page.misread_refs == set()


def test_text_docling_found_inside_a_picture_is_kept_as_text() -> None:
    parsed = parse_conversion(fixture_response("synthetic_ki003_picture_dense_text"))

    elements = parsed.pages[0].elements

    assert [e.label for e in elements[:7]] == ["picture", *["text"] * 6]
