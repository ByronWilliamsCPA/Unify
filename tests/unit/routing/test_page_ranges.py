"""Tests for converting a long PDF in page ranges and joining the results."""

from __future__ import annotations

import copy
from dataclasses import replace
from threading import Event
from typing import TYPE_CHECKING, Any

import pytest
from structlog.testing import capture_logs

from foundry_unify.adapters.storage import ArtifactPath, Stage
from foundry_unify.contracts.docling import ConvertResponse
from foundry_unify.contracts.output import ProcessingTier
from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import APIError
from foundry_unify.processing.docling_parser import parse_conversion
from foundry_unify.routing.conversion import (
    ConversionOptions,
    ConversionPlan,
    ConversionUnit,
)
from foundry_unify.routing.page_ranges import (
    OPEN_END,
    convert_in_ranges,
    in_page_ranges,
    is_pdf,
    join_responses,
    page_ranges,
)
from foundry_unify.routing.tier_router import use_vlm
from tests.support.fakes import paged_answer
from tests.support.fixtures import load_json

if TYPE_CHECKING:
    from foundry_unify.processing.parsed import ParsedDocument


def response(body: dict[str, Any]) -> ConvertResponse:
    return ConvertResponse.model_validate(body)


def recorded(name: str) -> ConvertResponse:
    return response(load_json(f"docling/real_range_{name}.json"))


def unit(name: str = "report.pdf", page: int | None = None) -> ConversionUnit:
    source = ArtifactPath("dev", "t-1", Stage.SOURCE, name)
    return ConversionUnit(source=source, options=ConversionOptions(), page_number=page)


def plan(*units: ConversionUnit) -> ConversionPlan:
    return ConversionPlan(
        units=units,
        requested_tier=ProcessingTier.STANDARD,
        tier=ProcessingTier.STANDARD,
    )


class Server:
    """Answers each range as docling-serve would for a PDF, and records the asks."""

    def __init__(
        self,
        pages: int,
        *,
        unreadable: frozenset[int] = frozenset(),
        answers: dict[int, dict[str, Any] | Exception] | None = None,
        wire_bytes: int = 0,
    ) -> None:
        self.pages = pages
        self.unreadable = unreadable
        self.answers = answers or {}
        self.wire_bytes = wire_bytes
        self.asked: list[tuple[int, int] | None] = []
        self.budgets: list[int | None] = []

    def __call__(self, options: ConversionOptions) -> ConvertResponse:
        self.asked.append(options.page_range)
        self.budgets.append(options.max_result_bytes)
        first = options.page_range[0] if options.page_range else 1
        answer = self.answers.get(first) or paged_answer(
            self.pages, options.page_range, unreadable=self.unreadable
        )
        if isinstance(answer, Exception):
            raise answer
        return response({**answer, "wire_bytes": self.wire_bytes})


def run(
    server: Server, page_total: int, size: int, *, max_bytes: int = 10**6
) -> ConvertResponse:
    ranged = replace(unit(), page_ranges=page_ranges(page_total, size))
    return convert_in_ranges(server, ranged, max_bytes=max_bytes, stop=Event())


def texts_of(document: ParsedDocument) -> list[tuple[int, str]]:
    return [
        (page.page_number, element.text)
        for page in document.pages
        for element in page.elements
    ]


# Planning


@pytest.mark.parametrize(
    ("page_total", "size", "expected"),
    [
        (2, 1, ((1, 1), (2, OPEN_END))),
        (9, 3, ((1, 3), (4, 6), (7, OPEN_END))),
        (10, 3, ((1, 3), (4, 6), (7, 9), (10, OPEN_END))),
        (101, 100, ((1, 100), (101, OPEN_END))),
    ],
)
def test_ranges_cover_every_page_and_the_last_is_open(
    page_total: int, size: int, expected: tuple[tuple[int, int], ...]
):
    assert page_ranges(page_total, size) == expected


def test_a_long_pdf_is_marked_for_ranges():
    planned = in_page_ranges(plan(unit("Report.PDF")), 5, 2)

    assert planned.units[0].page_ranges == ((1, 2), (3, 4), (5, OPEN_END))
    assert planned.units[0].options == ConversionOptions()


@pytest.mark.parametrize(
    ("name", "page", "page_total", "size"),
    [
        ("report.pdf", None, 5, 0),  # off
        ("report.pdf", None, None, 2),  # length unknown
        ("report.pdf", None, 2, 2),  # not longer than one range
        ("report.pdf", None, 0, 2),
        ("report.docx", None, 50, 2),  # ignores page_range
        ("slides.pptx", None, 50, 2),
        ("scan.tiff", None, 50, 2),
        ("page_0000.pdf", 1, 50, 2),  # a page image
    ],
)
def test_anything_else_is_left_as_planned(
    name: str, page: int | None, page_total: int | None, size: int
):
    original = plan(unit(name, page))

    assert in_page_ranges(original, page_total, size) == original


def test_only_the_original_of_a_hybrid_plan_is_split():
    images = unit("page_0002.png", page=3)

    planned = in_page_ranges(plan(unit(), images), 4, 2)

    assert [bool(part.page_ranges) for part in planned.units] == [True, False]


def test_the_vlm_pipeline_gets_the_whole_file():
    ranged = in_page_ranges(plan(unit()), 5, 2)

    vlm = use_vlm(replace(ranged, requested_tier=ProcessingTier.VLM_ASSISTED), None)

    assert vlm.units[0].options.pipeline == "vlm"
    assert vlm.units[0].page_ranges == ()


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (b"%PDF-1.7\n", True),
        (b"\x00\x00%PDF-1.4", True),
        (b"PK\x03\x04", False),
        (b" " * 2000 + b"%PDF-1.7", False),
        (b"", False),
    ],
)
def test_a_pdf_is_told_by_its_header(content: bytes, expected: bool):
    assert is_pdf(content) is expected


# Converting and joining


def test_ranges_are_asked_for_in_order_and_joined():
    server = Server(pages=5)

    joined = run(server, page_total=5, size=2)

    assert server.asked == [(1, 2), (3, 4), (5, OPEN_END)]
    whole = parse_conversion(response(paged_answer(5)))
    assert texts_of(parse_conversion(joined)) == texts_of(whole)
    assert joined.status == "success"


def test_joined_references_are_those_of_one_document():
    joined = run(Server(pages=5), page_total=5, size=2)

    assert joined.document.json_content == (
        response(paged_answer(5)).document.json_content
    )


def test_captions_stay_linked_to_the_table_of_their_own_range():
    parsed = parse_conversion(run(Server(pages=4), page_total=4, size=1))

    for page in parsed.pages:
        by_ref = {element.ref: element for element in page.elements}
        caption = next(e for e in page.elements if e.label == "caption")
        table = by_ref[caption.linked_ref or ""]
        assert table.text.count(f"Cell {page.page_number}") == 1
    refs = [element.ref for page in parsed.pages for element in page.elements]
    assert len(refs) == len(set(refs))


def test_a_reported_count_that_is_too_low_loses_no_page():
    server = Server(pages=9)

    parsed = parse_conversion(run(server, page_total=3, size=2))

    assert server.asked == [(1, 2), (3, OPEN_END)]
    assert [page.page_number for page in parsed.pages] == list(range(1, 10))


@pytest.mark.parametrize("pages", [3, 4])
def test_a_count_that_is_too_high_ends_at_the_first_range_past_the_end(pages: int):
    server = Server(pages=pages)

    joined = run(server, page_total=10, size=2)

    assert server.asked == [(1, 2), (3, 4), (5, 6)]
    assert joined.status == "success"
    assert joined.errors == []
    parsed = parse_conversion(joined)
    assert [page.page_number for page in parsed.pages] == list(range(1, pages + 1))


def test_a_range_of_unreadable_pages_is_reported_page_by_page():
    server = Server(pages=5, unreadable=frozenset({3, 4}))

    joined = run(server, page_total=5, size=2)

    assert joined.status == "partial_success"
    parsed = parse_conversion(joined)
    statuses = {page.page_number: page.status.value for page in parsed.pages}
    assert statuses == {1: "ok", 2: "ok", 3: "failed", 4: "failed", 5: "ok"}
    failed = [w.page_number for w in parsed.warnings if w.code == "PAGE_FAILED"]
    assert failed == [3, 4]


def test_unreadable_pages_past_the_reported_count_are_listed_too():
    server = Server(pages=6, unreadable=frozenset({5, 6}))

    parsed = parse_conversion(run(server, page_total=4, size=2))

    assert server.asked == [(1, 2), (3, OPEN_END)]
    assert [page.page_number for page in parsed.pages] == list(range(1, 7))


@pytest.mark.parametrize(
    "issues",
    [
        [{"component_type": "user_input", "category": "backend_failure"}],
        [{"component_type": "pipeline", "category": "unknown"}, {"page_no": 3}],
        [{"category": "policy", "error_message": "too many pages"}],
        [],
    ],
    ids=["unloadable", "run_failed", "other_policy", "no_reason"],
)
def test_a_range_that_fails_fails_the_file(issues: list[dict[str, Any]]):
    failure = {"status": "failure", "errors": issues}
    server = Server(pages=6, answers={3: failure})

    joined = run(server, page_total=6, size=2)

    assert joined.status == "failure"
    assert server.asked == [(1, 2), (3, 4)]  # no further range is converted
    assert parse_conversion(joined).pages == []


def test_a_refused_first_range_is_a_failure_not_an_end():
    refused = paged_answer(0, (1, 2))
    server = Server(pages=6, answers={1: refused})

    assert run(server, page_total=6, size=2).status == "failure"


def test_a_service_failure_stops_the_file():
    error = APIError("late", error_code=ErrorCode.DOCLING_TIMEOUT)
    server = Server(pages=6, answers={3: error})

    with pytest.raises(APIError) as caught:
        run(server, page_total=6, size=2)

    assert caught.value is error
    assert len(server.asked) == 2


def test_results_over_the_size_limit_together_are_refused():
    server = Server(pages=6, wire_bytes=400)

    with pytest.raises(APIError) as caught:
        run(server, page_total=6, size=2, max_bytes=1000)

    assert caught.value.error_code == ErrorCode.ARTIFACT_TOO_LARGE
    assert len(server.asked) == 3


def test_the_log_says_which_range_is_being_converted():
    server = Server(pages=6, wire_bytes=400)

    with capture_logs() as logs, pytest.raises(APIError):
        run(server, page_total=6, size=2, max_bytes=500)

    started = [
        (record["range_number"], record["first_page"])
        for record in logs
        if record["event"] == "converting_page_range"
    ]
    assert started == [(1, 1), (2, 3)]


def test_each_range_is_asked_for_with_what_is_left_of_the_limit():
    server = Server(pages=6, wire_bytes=400_000)

    run(server, page_total=6, size=2, max_bytes=1_300_000)

    assert server.budgets == [1_300_000, 900_000, 500_000]


def test_a_nearly_used_limit_still_leaves_room_to_learn_where_the_file_ends():
    server = Server(pages=4, wire_bytes=5000)

    joined = run(server, page_total=8, size=4, max_bytes=5000)

    assert server.budgets == [5000, 4096]
    assert joined.status == "success"


def test_results_within_the_size_limit_are_taken():
    joined = run(Server(pages=6, wire_bytes=400), page_total=6, size=2, max_bytes=1200)

    assert joined.status == "success"


@pytest.mark.parametrize(
    ("asked", "answer"),
    [
        ((3, 4), paged_answer(6)),  # the server ignored page_range
        ((3, 4), paged_answer(6, (1, 2))),
        ((3, 4), {"status": "success", "document": {"json_content": {}}}),
    ],
    ids=["whole_file", "other_range", "no_pages"],
)
def test_a_result_with_other_pages_than_asked_is_refused(
    asked: tuple[int, int], answer: dict[str, Any]
):
    server = Server(pages=6, answers={asked[0]: answer})

    with pytest.raises(APIError) as caught:
        run(server, page_total=6, size=2)

    assert caught.value.error_code == ErrorCode.DOCLING_BAD_RESPONSE


def test_no_further_range_is_converted_once_the_result_is_not_wanted():
    server = Server(pages=6)
    stop = Event()
    stop.set()
    ranged = replace(unit(), page_ranges=page_ranges(6, 2))

    with pytest.raises(APIError):
        convert_in_ranges(server, ranged, max_bytes=10**6, stop=stop)

    assert server.asked == []


def test_a_very_deep_document_is_joined():
    deep: dict[str, Any] = {"$ref": "#/texts/0"}
    for _ in range(20_000):
        deep = {"inner": [deep]}
    part = {
        "status": "success",
        "document": {"json_content": {"texts": [{}], "meta": deep}},
    }
    bodies = [response(part), response(part)]
    # pydantic limits how deep it parses, so the depth is added after validation.
    for body in bodies:
        assert body.document.json_content is not None
        body.document.json_content["meta"] = deep

    join_responses(bodies)


def test_values_of_an_unexpected_type_do_not_stop_the_join():
    odd = {
        "status": "success",
        "document": {"json_content": {"texts": None, "body": {}, "pages": []}},
    }
    usual = paged_answer(2, (2, 2))

    parsed = parse_conversion(join_responses([response(odd), response(usual)]))

    assert [page.page_number for page in parsed.pages] == [2]
    assert parsed.pages[0].elements[0].ref == "#/texts/0"


@pytest.mark.parametrize(
    "document",
    [
        {},
        {"body": "no body"},
        {"body": {"children": "none"}},
        {"body": {"children": [None, {}, {"$ref": 3}, {"$ref": "#/body"}]}},
        {"body": {"children": [{"$ref": "#/texts/7"}, {"$ref": "#/nothing/0"}]}},
        {"body": {"children": [{"$ref": "#/texts/0"}]}, "texts": ["not an item"]},
        {"body": {"children": [{"$ref": "#/texts/0"}]}, "texts": [{"label": []}]},
        {
            "body": {"children": [{"$ref": "#/texts/0"}]},
            "texts": [{"label": "text", "text": 5}],
        },
    ],
)
def test_a_garbled_document_links_nothing(document: dict[str, Any]):
    usual = {
        "body": {"children": [{"$ref": "#/texts/0"}]},
        "texts": [{"label": "text", "text": "cut off in the"}],
    }
    parts = [
        response({"status": "success", "document": {"json_content": content}})
        for content in (copy.deepcopy(usual), document, copy.deepcopy(usual))
    ]

    joined = join_responses(parts)

    # Only the two good ones can be tied to each other, across the garbled one.
    assert len(joined.continuations) <= 1


# Recorded from docling-serve 1.43.0: a four page PDF, whole and in two ranges.


def parts_of(document: ParsedDocument) -> list[tuple[str, str]]:
    """The text of every paragraph tied to an earlier one, with that one's text."""
    return [
        (element.text, element.split_from.text)
        for page in document.pages
        for element in page.elements
        if element.split_from is not None
    ]


def test_recorded_ranges_join_into_the_recorded_whole_conversion():
    whole = parse_conversion(recorded("whole"))
    joined = parse_conversion(
        join_responses([recorded("pages_1_2"), recorded("pages_3_on")])
    )

    assert joined.warnings == whole.warnings == []
    for ours, theirs in zip(joined.pages, whole.pages, strict=True):
        assert (ours.width, ours.height) == (theirs.width, theirs.height)
        assert ours.layout_confidence == theirs.layout_confidence
        assert ours.parse_confidence == theirs.parse_confidence
        described = [(e.label, e.text, e.box, e.linked_ref) for e in ours.elements]
        expected = [(e.label, e.text, e.box, e.linked_ref) for e in theirs.elements]
        # The one difference: docling joined the paragraph that runs from page 2 to
        # page 3, and put its second part first on page 3.
        assert sorted(described, key=repr) == sorted(expected, key=repr)
    refs = [e.ref for page in joined.pages for e in page.elements]
    assert len(refs) == len(set(refs))
    # Two items instead of one, yet the second is tied to the first in the same way.
    assert parts_of(joined) == parts_of(whole)
    assert len(parts_of(whole)) == 1


def test_the_recorded_refusal_past_the_end_is_recognised():
    server = Server(
        pages=4, answers={3: load_json("docling/real_range_past_the_end.json")}
    )

    joined = run(server, page_total=4, size=2)

    assert joined.status == "success"
    assert joined.errors == []


def test_the_recorded_unreadable_page_is_a_failed_page_not_a_failed_file():
    unreadable = load_json("docling/real_range_unreadable_page.json")
    server = Server(pages=4, answers={2: unreadable})

    parsed = parse_conversion(run(server, page_total=2, size=1))

    assert [page.status.value for page in parsed.pages] == ["ok", "failed"]
