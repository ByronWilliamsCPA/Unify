"""A long PDF converted in page ranges gives the DOM of a whole-file conversion."""

from __future__ import annotations

import json
import sys
import threading
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from foundry_unify.adapters.docling_client import (
    DoclingClientConfig,
    DoclingServeClient,
)
from foundry_unify.contracts.docling import ConvertResponse
from foundry_unify.contracts.output import (
    DoclingDOM,
    PageStatus,
    ProcessingStatus,
    ProcessingTier,
    WarningCode,
)
from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import APIError
from tests.support.fakes import (
    FakeConverter,
    PagedPdfConverter,
    docling_answer,
    paged_answer,
)
from tests.support.fixtures import load_json
from tests.unit.test_service import Harness, codes, page_image, refused

if TYPE_CHECKING:
    from pathlib import Path

    from foundry_unify.routing.conversion import ConversionOptions

OPEN_END = sys.maxsize
PDF = b"%PDF-1.7 synthetic"


def service(
    root: Path,
    converter: FakeConverter,
    *,
    size: int,
    num_pages: int,
    content: bytes = PDF,
    file_name: str = "report.pdf",
    **metadata: Any,
) -> Harness:
    """A service with a born-digital PDF stored and page ranges of ``size``."""
    harness = Harness(root, converter, docling_page_range_size=size)
    harness.put_metadata(
        pdf_type="born_digital",
        num_pages=num_pages,
        file_name=file_name,
        **metadata,
    )
    harness.put(f"00-source/{file_name}", content)
    return harness


def processed(harness: Harness) -> DoclingDOM:
    harness.process()
    return harness.dom()


def without_options(dom: DoclingDOM) -> dict[str, Any]:
    body = dom.model_dump()
    del body["metadata"]["engine_options"]
    return body


def test_a_long_pdf_is_converted_in_ranges_into_the_same_dom(tmp_path: Path) -> None:
    whole = PagedPdfConverter(pages=7)
    ranged = PagedPdfConverter(pages=7)

    expected = processed(service(tmp_path / "off", whole, size=0, num_pages=7))
    actual = processed(service(tmp_path / "on", ranged, size=3, num_pages=7))

    assert whole.ranges == [None]
    assert ranged.ranges == [(1, 3), (4, 6), (7, OPEN_END)]
    # The bucket's directory differs, so only the source URI may too.
    actual.metadata.source.uri = expected.metadata.source.uri
    assert without_options(actual) == without_options(expected)
    assert actual.metadata.engine_options == {
        **expected.metadata.engine_options,
        "page_range_size": "3",
    }


def test_nothing_changes_while_the_setting_is_off(tmp_path: Path) -> None:
    converter = PagedPdfConverter(pages=400)

    dom = processed(service(tmp_path, converter, size=0, num_pages=400))

    assert converter.ranges == [None]
    assert "page_range_size" not in dom.metadata.engine_options


def test_the_source_is_read_once_and_shared_by_every_range(tmp_path: Path) -> None:
    converter = PagedPdfConverter(pages=6)

    processed(service(tmp_path, converter, size=2, num_pages=6))

    contents = [content for _, content, _ in converter.calls]
    assert len(contents) == 3
    assert all(content is contents[0] for content in contents)


@pytest.mark.parametrize(
    ("fields", "num_pages"),
    [
        ({}, 3),  # not longer than a range
        ({"content": b"PK\x03\x04 a Word file named .pdf"}, 9),
        ({"file_name": "report.docx"}, 9),
    ],
    ids=["short", "not_a_pdf", "other_format"],
)
def test_other_files_are_converted_whole(
    tmp_path: Path, fields: dict[str, Any], num_pages: int
) -> None:
    converter = PagedPdfConverter(pages=num_pages)

    processed(service(tmp_path, converter, size=3, num_pages=num_pages, **fields))

    assert converter.ranges == [None]


@pytest.mark.parametrize("reported", [2 + 1, 8])
def test_a_wrong_page_count_is_reported_as_without_ranges(
    tmp_path: Path, reported: int
) -> None:
    whole = PagedPdfConverter(pages=5)
    ranged = PagedPdfConverter(pages=5)

    expected = processed(service(tmp_path / "off", whole, size=0, num_pages=reported))
    actual = processed(service(tmp_path / "on", ranged, size=2, num_pages=reported))

    assert actual.processing_status == expected.processing_status
    assert actual.warnings == expected.warnings
    assert [(p.page_number, p.status) for p in actual.pages] == [
        (p.page_number, p.status) for p in expected.pages
    ]
    assert len(actual.pages) == max(5, reported)


def test_a_count_far_too_high_costs_one_request_past_the_end(tmp_path: Path) -> None:
    converter = PagedPdfConverter(pages=4)

    dom = processed(service(tmp_path, converter, size=2, num_pages=900))

    assert converter.ranges == [(1, 2), (3, 4), (5, 6)]
    assert dom.processing_status is ProcessingStatus.PARTIAL
    assert WarningCode.CONVERSION_ERROR not in codes(dom)


def test_unreadable_pages_fail_alone(tmp_path: Path) -> None:
    converter = PagedPdfConverter(pages=4, unreadable=frozenset({3, 4}))

    dom = processed(service(tmp_path, converter, size=2, num_pages=4))

    assert [page.status for page in dom.pages] == [
        PageStatus.OK,
        PageStatus.OK,
        PageStatus.FAILED,
        PageStatus.FAILED,
    ]
    assert dom.processing_status is ProcessingStatus.PARTIAL


def test_a_document_of_only_unreadable_pages_is_not_written(tmp_path: Path) -> None:
    converter = PagedPdfConverter(pages=4, unreadable=frozenset({1, 2, 3, 4}))
    harness = service(tmp_path, converter, size=2, num_pages=4)

    assert refused(harness) == ErrorCode.CONVERSION_FAILED


class FailsFrom(PagedPdfConverter):
    """Breaks from the range that starts at ``first`` on, as told."""

    def __init__(self, first: int, broken: APIError | None) -> None:
        super().__init__(pages=8)
        self.first = first
        self.broken = broken

    def convert(
        self, file_name: str, content: bytes, options: ConversionOptions
    ) -> ConvertResponse:
        answer = super().convert(file_name, content, options)
        if options.page_range is None or options.page_range[0] != self.first:
            return answer
        if self.broken is not None:
            raise self.broken
        return ConvertResponse(status="failure")


@pytest.mark.parametrize(
    ("broken", "code"),
    [
        (
            APIError("late", error_code=ErrorCode.DOCLING_TIMEOUT),
            ErrorCode.DOCLING_TIMEOUT,
        ),
        (None, ErrorCode.CONVERSION_FAILED),
    ],
    ids=["service_failure", "failed_conversion"],
)
def test_a_failed_range_fails_the_document(
    tmp_path: Path, broken: APIError | None, code: ErrorCode
) -> None:
    converter = FailsFrom(3, broken)
    harness = service(tmp_path, converter, size=2, num_pages=8)

    assert refused(harness) == code
    assert converter.ranges == [(1, 2), (3, 4)]


def test_results_too_large_together_are_refused(tmp_path: Path) -> None:
    class Bulky(PagedPdfConverter):
        def convert(
            self, file_name: str, content: bytes, options: ConversionOptions
        ) -> ConvertResponse:
            answer = super().convert(file_name, content, options)
            answer.wire_bytes = 600
            return answer

    harness = Harness(
        tmp_path,
        Bulky(pages=4),
        docling_page_range_size=2,
        max_docling_response_bytes=1000,
    )
    harness.put_metadata(pdf_type="born_digital", num_pages=4)
    harness.put("00-source/report.pdf", PDF)

    assert refused(harness) == ErrorCode.ARTIFACT_TOO_LARGE


class FailsWhileConverting(PagedPdfConverter):
    """Holds the first range until the service no longer wants the result."""

    def __init__(self, abandoned: threading.Event) -> None:
        super().__init__(pages=40)
        self.abandoned = abandoned
        self.range_running = threading.Event()

    def convert(
        self, file_name: str, content: bytes, options: ConversionOptions
    ) -> ConvertResponse:
        if file_name.endswith(".png"):
            assert self.range_running.wait(timeout=5)
            msg = "down"
            raise APIError(msg, error_code=ErrorCode.DOCLING_TIMEOUT)
        self.range_running.set()
        assert self.abandoned.wait(timeout=5)
        return super().convert(file_name, content, options)


def test_no_more_ranges_once_another_file_has_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    abandoned = threading.Event()
    monkeypatch.setattr("foundry_unify.service.Event", lambda: abandoned)
    converter = FailsWhileConverting(abandoned)
    harness = Harness(
        tmp_path, converter, docling_page_range_size=2, max_parallel_pages=2
    )
    harness.put_metadata(
        pdf_type="hybrid", num_pages=40, page_type_map={"0": "scanned"}
    )
    harness.put("00-source/report.pdf", PDF)
    harness.put("01-preprocessed/page_0000.png", b"png")

    assert refused(harness) == ErrorCode.DOCLING_TIMEOUT
    assert converter.ranges == [(1, 2)]


def test_page_images_of_a_hybrid_document_still_replace_their_pages(
    tmp_path: Path,
) -> None:
    converter = PagedPdfConverter(pages=4)
    harness = Harness(tmp_path, converter, docling_page_range_size=2)
    harness.put_metadata(pdf_type="hybrid", num_pages=4, page_type_map={"2": "scanned"})
    harness.put("00-source/report.pdf", PDF)
    harness.put("01-preprocessed/page_0002.png", b"png")
    converter.responses["page_0002.png"] = page_image("Read from the page image " * 9)

    dom = processed(harness)

    assert converter.ranges.count(None) == 1
    assert sorted(r for r in converter.ranges if r) == [(1, 2), (3, OPEN_END)]
    assert dom.pages[2].elements[0].text.startswith("Read from the page image")
    assert dom.pages[3].elements[0].text == "4. Part 4"
    assert dom.metadata.engine_options["page_range_size"] == "2"


class VlmFails(PagedPdfConverter):
    """Has no working VLM pipeline."""

    def convert(
        self, file_name: str, content: bytes, options: ConversionOptions
    ) -> ConvertResponse:
        if options.pipeline == "vlm":
            self.calls.append((file_name, content, options))
            msg = "no model"
            raise APIError(msg, error_code=ErrorCode.DOCLING_TIMEOUT)
        return super().convert(file_name, content, options)


def test_vlm_gets_the_whole_file_and_its_fallback_the_ranges(tmp_path: Path) -> None:
    converter = VlmFails(pages=4)
    harness = Harness(tmp_path, converter, docling_page_range_size=2, vlm_enabled=True)
    harness.put_metadata(pdf_type="born_digital", num_pages=4, tier="vlm_assisted")
    harness.put("00-source/report.pdf", PDF)

    dom = processed(harness)

    assert converter.ranges == [None, (1, 2), (3, OPEN_END)]
    assert dom.metadata.processing_tier is ProcessingTier.STANDARD
    assert dom.metadata.engine_options["page_range_size"] == "2"
    assert len(dom.pages) == 4


class Recorded(FakeConverter):
    """Replays what docling-serve 1.43.0 returned for a four page PDF."""

    def convert(
        self, file_name: str, content: bytes, options: ConversionOptions
    ) -> ConvertResponse:
        self.calls.append((file_name, content, options))
        name = {None: "whole", (1, 2): "pages_1_2", (3, OPEN_END): "pages_3_on"}
        return ConvertResponse.model_validate(
            load_json(f"docling/real_range_{name[options.page_range]}.json")
        )


def test_recorded_ranges_give_the_dom_of_the_recorded_whole(tmp_path: Path) -> None:
    whole = processed(service(tmp_path / "off", Recorded(), size=0, num_pages=4))
    split = processed(service(tmp_path / "on", Recorded(), size=2, num_pages=4))

    assert split.processing_status == whole.processing_status
    assert split.warnings == whole.warnings == []
    for ours, theirs in zip(split.pages, whole.pages, strict=True):
        for mine, original in zip(ours.elements, theirs.elements, strict=True):
            # docling joined one paragraph across pages 2 and 3, so the items of
            # docling's own document are numbered one differently from there on.
            assert mine.model_copy(update={"docling_ref": None}) == (
                original.model_copy(update={"docling_ref": None})
            )
    refs = [e.docling_ref for page in split.pages for e in page.elements]
    assert len(refs) == len(set(refs))
    # The paragraph cut by the range boundary is still linked to its first part.
    page_two, page_three = split.pages[1].elements, split.pages[2].elements
    links = [e.continues_from for e in page_three if e.continues_from]
    assert links == [e.element_id for e in page_two if e.text.endswith("found a mark")]


def links(dom: DoclingDOM) -> list[tuple[str, str]]:
    """The text of every element that continues another, with that one's text."""
    elements = [element for page in dom.pages for element in page.elements]
    texts = {element.element_id: element.text for element in elements}
    return [
        (element.text, texts[element.continues_from])
        for element in elements
        if element.continues_from is not None
    ]


class RecordedBoundaries(FakeConverter):
    """Replays docling-serve 1.43.0 on eight pages with three cut paragraphs.

    The paragraphs run from page 2 to page 3, where the second part begins with a
    capital; from page 4 to page 5, which opens with a table; and from page 6 to
    page 8, over a blank page. Each is cut by the end of a range of two pages.
    """

    def convert(
        self, file_name: str, content: bytes, options: ConversionOptions
    ) -> ConvertResponse:
        self.calls.append((file_name, content, options))
        names = {
            None: "whole",
            (1, 2): "pages_1_2",
            (3, 4): "pages_3_4",
            (5, 6): "pages_5_6",
            (7, OPEN_END): "pages_7_on",
        }
        return ConvertResponse.model_validate(
            load_json(f"docling/real_boundaries_{names[options.page_range]}.json")
        )


def test_recorded_links_across_ranges_are_those_of_the_whole(tmp_path: Path) -> None:
    whole = processed(
        service(tmp_path / "off", RecordedBoundaries(), size=0, num_pages=8)
    )
    split = processed(
        service(tmp_path / "on", RecordedBoundaries(), size=2, num_pages=8)
    )

    pairs = [(after.split()[0], before.split()[-1]) for after, before in links(split)]
    assert pairs == [("Northwind", "as"), ("external", "the"), ("finance", "the")]
    assert links(split) == links(whole)
    assert [page.status for page in split.pages] == [p.status for p in whole.pages]
    assert split.pages[6].status is PageStatus.BLANK
    # Linked, not merged or moved: the page that opens with a table still does, where
    # the whole conversion put the joined paragraph, and so its second part, first.
    assert [e.source_label for e in split.pages[4].elements] == ["table", "text"]
    assert [e.source_label for e in whole.pages[4].elements] == ["text", "table"]
    assert sorted(e.text for page in split.pages for e in page.elements) == sorted(
        e.text for page in whole.pages for e in page.elements
    )


class ByPage(FakeConverter):
    """Answers each range of one page with what that page holds."""

    def __init__(self, *pages: list[tuple[str, str]]) -> None:
        super().__init__()
        self.pages = dict(enumerate(pages, 1))

    def convert(
        self, file_name: str, content: bytes, options: ConversionOptions
    ) -> ConvertResponse:
        self.calls.append((file_name, content, options))
        wanted = self.pages
        if options.page_range is not None:
            first = options.page_range[0]
            wanted = {first: self.pages[first]}
        return ConvertResponse.model_validate(docling_answer(wanted))


def links_of(
    tmp_path: Path, *pages: list[tuple[str, str]], size: int = 1
) -> list[tuple[str, str]]:
    converter = ByPage(*pages)
    dom = processed(service(tmp_path, converter, size=size, num_pages=len(pages)))
    assert len(converter.calls) == (len(pages) if size else 1)
    return links(dom)


OPEN = ("text", "It was signed by the director of the company known as")
NEXT = ("text", "Northwind Holdings Limited of London.")


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (OPEN, NEXT),
        (("text", "It was signed by the secretary, namely,"), NEXT),
        (("text", "It was signed for each of the subsi-"), ("text", "diaries too.")),
        (("text", "It was signed for each of the subsi\u00ad"), NEXT),
        (OPEN, ("text", "\u00c9mile Durand, who was then its chair.")),
    ],
    ids=["capital", "comma", "hyphen", "soft_hyphen", "accented_capital"],
)
def test_a_paragraph_cut_by_a_range_end_is_linked(
    tmp_path: Path, before: tuple[str, str], after: tuple[str, str]
) -> None:
    assert links_of(tmp_path, [before], [after]) == [(after[1], before[1])]


@pytest.mark.parametrize(
    "label", ["table", "picture", "caption", "footnote", "page_header", "page_footer"]
)
def test_what_docling_looks_past_does_not_part_a_paragraph(
    tmp_path: Path, label: str
) -> None:
    # On both sides of the boundary, and ending as an unfinished sentence would.
    between = (label, "Annual report of the")

    found = links_of(tmp_path, [OPEN, between], [between, NEXT])

    assert found == [(NEXT[1], OPEN[1])]


def test_a_range_holding_only_a_table_is_looked_past(tmp_path: Path) -> None:
    found = links_of(tmp_path, [OPEN], [("table", "")], [NEXT])

    assert found == [(NEXT[1], OPEN[1])]


def test_a_paragraph_over_three_ranges_is_linked_throughout(tmp_path: Path) -> None:
    middle = ("text", "Northwind Holdings Limited, which is a part of the")
    last = ("text", "Southwind group of companies.")

    found = links_of(tmp_path, [OPEN], [middle], [last])

    assert found == [(middle[1], OPEN[1]), (last[1], middle[1])]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        # A finished sentence, and endings docling does not take for unfinished.
        ([("text", "It was signed by the director.")], [NEXT]),
        ([("text", "It was signed by the director:")], [NEXT]),
        ([("text", "It was signed by the director of NASA")], [NEXT]),
        # Openings docling does not take for a continuation.
        ([OPEN], [("text", "2024 was the year in question.")]),
        ([OPEN], [("text", '"Northwind" is its short name.')]),
        ([OPEN], [("text", "\u0634\u0631\u0643\u0629")]),
        # A heading on either side.
        ([OPEN], [("section_header", "Further matters"), NEXT]),
        ([OPEN, ("section_header", "Annex to the")], [NEXT]),
        ([OPEN], [("title", "Further matters")]),
        # A list item on either side.
        ([OPEN], [("list_item", "Northwind Holdings Limited")]),
        ([OPEN, ("list_item", "the matter raised by the")], [NEXT]),
        # A form between them.
        ([OPEN, ("form_area", "Signed by the")], [NEXT]),
        # Furniture is never an end of a link, unfinished as it may look.
        (
            [("text", "It was signed."), ("page_footer", "Continued with the")],
            [("page_header", "annual report"), NEXT],
        ),
    ],
    ids=[
        "full_stop",
        "colon",
        "upper_case_end",
        "digit",
        "quote",
        "not_latin",
        "heading_after",
        "heading_before",
        "title",
        "list_after",
        "list_before",
        "form_before",
        "furniture",
    ],
)
def test_other_neighbours_across_a_range_end_are_not_linked(
    tmp_path: Path, before: list[tuple[str, str]], after: list[tuple[str, str]]
) -> None:
    assert links_of(tmp_path, before, after) == []


def test_the_rule_of_docling_is_applied_between_ranges_only(tmp_path: Path) -> None:
    # Two items that a whole conversion left apart stay apart: docling has judged.
    assert links_of(tmp_path, [OPEN], [NEXT], size=0) == []


def test_an_over_limit_document_is_refused_while_it_arrives(tmp_path: Path) -> None:
    class Pieces(httpx.SyncByteStream):
        def __init__(self, body: bytes) -> None:
            self.body = body
            self.taken = 0

        def __iter__(self):
            for start in range(0, len(self.body), 100):
                self.taken += 100
                yield self.body[start : start + 100]

    # Padded, as a real result is far larger than the room that is always left.
    bodies = [
        json.dumps(paged_answer(6, pages)).encode() + b" " * 8000
        for pages in [(1, 2), (3, 4), (5, OPEN_END)]
    ]
    streams = [Pieces(body) for body in bodies]
    results = iter(streams)

    def docling_serve(request: httpx.Request) -> httpx.Response:
        if "/v1/result/" in request.url.path:
            return httpx.Response(200, stream=next(results))
        state = {"task_id": "t", "task_status": "success"}
        return httpx.Response(200, json=state)

    # Room for two ranges and a little of the third.
    limit = len(bodies[0]) + len(bodies[1]) + 250
    client = DoclingServeClient(
        httpx.Client(
            base_url="http://docling.test",
            transport=httpx.MockTransport(docling_serve),
        ),
        DoclingClientConfig(
            timeout_seconds=60,
            request_timeout_seconds=60,
            poll_interval_seconds=0,
            max_attempts=1,
            max_response_bytes=limit,
        ),
    )
    harness = Harness(
        tmp_path,
        client,  # pyright: ignore[reportArgumentType]
        docling_page_range_size=2,
        max_docling_response_bytes=limit,
    )
    harness.put_metadata(pdf_type="born_digital", num_pages=6)
    harness.put("00-source/report.pdf", PDF)

    assert refused(harness) == ErrorCode.ARTIFACT_TOO_LARGE
    assert not harness.wrote_output()
    assert [stream.taken >= len(stream.body) for stream in streams] == [
        True,
        True,
        False,
    ]
    assert streams[2].taken == 4100  # cut off as soon as it passed the room left
