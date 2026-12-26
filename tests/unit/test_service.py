"""Tests for taking a job from stored artifacts to a stored DoclingDOM.

Storage is the local backend on a temporary directory. docling-serve is replaced by
``FakeConverter``, which answers by file name.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from structlog.contextvars import bound_contextvars, get_contextvars
from structlog.testing import capture_logs

from foundry_unify.adapters.local import LocalArtifactStore
from foundry_unify.adapters.storage import ArtifactPath, Stage
from foundry_unify.contracts.docling import ConvertResponse
from foundry_unify.contracts.output import (
    DoclingDOM,
    PageStatus,
    ProcessingStatus,
    ProcessingTier,
    WarningCode,
)
from foundry_unify.core.config import Settings
from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import (
    APIError,
    AuthorizationError,
    ProjectBaseError,
    ValidationError,
)
from foundry_unify.jobs import JobState, JobStatus, ProcessingJob, ProcessingOutcome
from foundry_unify.processing.audio_normalizer import parse_transcript
from foundry_unify.service import DocumentService
from tests.support.fakes import FakeConverter
from tests.support.fixtures import load_json

if TYPE_CHECKING:
    from pathlib import Path

    from foundry_unify.contracts.output import SourceTrack
    from foundry_unify.routing.conversion import ConversionOptions

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
TWO_PAGES = load_json("docling/real_pdf_two_pages.json")
ONE_IMAGE = load_json("docling/real_png_page2.json")
BLANK = load_json("docling/synthetic_blank_page.json")
FAILURE: dict[str, Any] = {"status": "failure"}


def page_image(text: str) -> dict[str, Any]:
    """Build docling's answer for a one page image that holds ``text``."""
    return {
        "status": "success",
        "document": {
            "json_content": {
                "body": {"children": [{"$ref": "#/texts/0"}]},
                "texts": [
                    {
                        "self_ref": "#/texts/0",
                        "label": "text",
                        "text": text,
                        "prov": [{"page_no": 1}],
                    }
                ],
                "pages": {"1": {"size": {"width": 612, "height": 792}}},
            }
        },
    }


class Harness:
    """A service over a temporary bucket and a canned converter."""

    def __init__(
        self,
        root: Path,
        converter: FakeConverter | None = None,
        **settings: Any,
    ) -> None:
        self.store = LocalArtifactStore(root, "bucket-{env}")
        self.converter = converter or FakeConverter()
        self.root = root
        self.service = DocumentService(
            self.store,
            self.converter,
            Settings(**settings),
            clock=lambda: NOW,
        )

    def put(self, key: str, content: bytes | dict[str, Any] | list[Any]) -> None:
        path = self.root / "bucket-dev" / "t-1" / key
        path.parent.mkdir(parents=True, exist_ok=True)
        if not isinstance(content, bytes):
            content = json.dumps(content).encode()
        path.write_bytes(content)

    def put_metadata(self, **fields: Any) -> None:
        self.put(
            "01-preprocessed/DocumentMetadata.json",
            {"document_id": "doc-1", "file_name": "report.pdf"} | fields,
        )

    def put_born_digital(self, response: Any = TWO_PAGES, **fields: Any) -> None:
        self.put_metadata(pdf_type="born_digital", num_pages=2, **fields)
        self.put("00-source/report.pdf", b"%PDF")
        self.converter.responses["report.pdf"] = response

    def put_scan(self, *responses: Any) -> None:
        self.put_metadata(pdf_type="image_only", num_pages=len(responses))
        for index, response in enumerate(responses):
            name = f"page_{index:04d}.png"
            self.put(f"01-preprocessed/{name}", b"png")
            self.converter.responses[name] = response

    def process(self, source_track: SourceTrack = "document") -> ProcessingOutcome:
        return self.service.process(job(source_track))

    def dom(self) -> DoclingDOM:
        content = self.store.read(output(), max_bytes=10**7)
        return DoclingDOM.model_validate_json(content)

    def wrote_output(self) -> bool:
        return self.store.exists(output())

    def status(self) -> JobStatus | None:
        return self.service.status("dev", "t-1")


def job(source_track: SourceTrack = "document") -> ProcessingJob:
    return ProcessingJob(
        env="dev", trace_id="t-1", document_id="doc-1", source_track=source_track
    )


def output() -> ArtifactPath:
    return ArtifactPath("dev", "t-1", Stage.DOCLING_DOM, "DoclingDOM.json")


def codes(dom: DoclingDOM) -> list[WarningCode]:
    return [warning.code for warning in dom.warnings]


def refused(harness: Harness, source_track: SourceTrack = "document") -> str | None:
    """Run a job that must fail without output, and return its error code."""
    with pytest.raises(ProjectBaseError) as caught:
        harness.process(source_track)
    assert not harness.wrote_output()
    return caught.value.error_code


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


# Document track


def test_born_digital_document_is_written_as_a_dom(harness: Harness) -> None:
    harness.put_born_digital(
        source_mime="application/pdf",
        quality_assessment={"pre_ocr_risk": 0.2, "degradation_score": 0.9},
    )

    outcome = harness.process()

    dom = harness.dom()
    assert outcome == ProcessingOutcome(
        output_path=harness.store.uri(output()),
        processing_tier=ProcessingTier.STANDARD,
        processing_status=ProcessingStatus.COMPLETE,
    )
    assert (dom.document_id, dom.trace_id, dom.source_track) == (
        "doc-1",
        "t-1",
        "document",
    )
    assert dom.created_at == NOW
    assert [page.page_number for page in dom.pages] == [1, 2]
    assert dom.metadata.source.file_name == "report.pdf"
    assert dom.metadata.source.mime_type == "application/pdf"
    assert dom.metadata.source.uri == harness.store.uri(
        ArtifactPath("dev", "t-1", Stage.SOURCE, "report.pdf")
    )
    assert dom.metadata.quality.pre_ocr_risk == 0.2
    assert dom.metadata.quality.degradation_score == 0.9
    assert dom.metadata.ocr_applied is None
    assert [content for _, content, _ in harness.converter.calls] == [b"%PDF"]


def test_dom_records_the_options_that_were_sent(harness: Harness) -> None:
    harness.put_born_digital(
        docling_params={
            "ocr_force": True,
            "ocr_engine": "tesseract",
            "ocr_lang": "ara+fas",
            "tables_enabled": False,
            "psm": 6,
        }
    )

    harness.process()

    dom = harness.dom()
    assert dom.metadata.engine_options == {
        "do_ocr": "true",
        "force_ocr": "true",
        "do_table_structure": "false",
        "do_code_enrichment": "false",
        "do_formula_enrichment": "false",
        "ocr_preset": "tesseract",
        "table_mode": "accurate",
        "ocr_lang": ["ara", "fas"],
    }
    sent: ConversionOptions = harness.converter.calls[0][2]
    assert (sent.force_ocr, sent.ocr_lang) == (True, ("ara", "fas"))
    assert dom.metadata.ocr_applied is True
    assert WarningCode.ROUTING_PARAM_NOT_APPLIED in codes(dom)


@pytest.mark.parametrize(
    ("docling_params", "name"),
    [
        ({"table_mode": "zzsecret", "tables_enabled": False}, "table_mode"),
        ("zzsecret", "docling_params"),
    ],
    ids=["one_value", "whole_object"],
)
def test_unreadable_routing_value_is_reported_and_processing_succeeds(
    harness: Harness, docling_params: object, name: str
) -> None:
    harness.put_born_digital(docling_params=docling_params)

    outcome = harness.process()

    dom = harness.dom()
    assert outcome.processing_status is ProcessingStatus.COMPLETE
    reported = [
        warning.message
        for warning in dom.warnings
        if warning.code is WarningCode.ROUTING_PARAM_NOT_APPLIED
    ]
    assert reported == [
        f"Routing parameter {name} was not applied: its value could not be read."
    ]
    assert "zzsecret" not in dom.model_dump_json()
    assert dom.metadata.engine_options["table_mode"] == "accurate"


def test_tier_that_cannot_run_falls_back_and_says_so(harness: Harness) -> None:
    harness.put_born_digital(tier="vlm_assisted")

    outcome = harness.process()

    dom = harness.dom()
    assert outcome.processing_tier is ProcessingTier.STANDARD
    assert dom.metadata.requested_tier is ProcessingTier.VLM_ASSISTED
    assert codes(dom).count(WarningCode.TIER_FALLBACK) == 1


@pytest.mark.parametrize(
    "key",
    [
        "01-preprocessed/metadata.json",
        "01-preprocessed/doc-1/DocumentMetadata.json",
        "01-preprocessed/doc-1/metadata.json",
    ],
)
def test_metadata_is_found_under_its_other_names(harness: Harness, key: str) -> None:
    harness.put(key, {"document_id": "doc-1"})
    harness.put("00-source/upload.pdf", b"%PDF")
    harness.converter.responses["upload.pdf"] = TWO_PAGES

    assert harness.process().processing_status is ProcessingStatus.COMPLETE


def test_shared_metadata_file_wins_over_the_documents_own(harness: Harness) -> None:
    harness.put_born_digital()
    harness.put("01-preprocessed/doc-1/DocumentMetadata.json", b"not json")

    assert harness.process().processing_status is ProcessingStatus.COMPLETE


def test_missing_metadata_is_an_error(harness: Harness) -> None:
    harness.put("00-source/report.pdf", b"%PDF")

    assert refused(harness) == ErrorCode.ARTIFACT_NOT_FOUND


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(b'{"document_id": "doc-1"', id="cut-off"),
        pytest.param(b"\xff\xfe\x00", id="not-text"),
        pytest.param(b'{"document_id": "doc-1", "x": NaN}', id="nan"),
        pytest.param(b'{"document_id": "doc-1", "x": -Infinity}', id="infinity"),
        pytest.param(b"[" * 100_000, id="too-deep"),
        pytest.param(b'{"x": ' + b"9" * 5000 + b"}", id="huge-integer"),
        pytest.param(b'["doc-1"]', id="not-an-object"),
        pytest.param(b"{}", id="no-document-id"),
        pytest.param(b'{"document_id": "doc-1", "trace_id": 7}', id="type"),
    ],
)
def test_unreadable_metadata_is_refused_without_quoting_it(
    harness: Harness, content: bytes
) -> None:
    harness.put("01-preprocessed/DocumentMetadata.json", content)

    with pytest.raises(ValidationError) as caught:
        harness.process()

    assert caught.value.error_code == ErrorCode.INVALID_METADATA
    assert "doc-1" not in f"{caught.value.message} {caught.value.details}"
    # The decoder and pydantic keep their input; neither may ride along into a log.
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


@pytest.mark.parametrize("fields", [{"trace_id": "t-2"}, {"source_track": "audio"}])
def test_metadata_for_something_else_is_refused(
    harness: Harness, fields: dict[str, str]
) -> None:
    harness.put_born_digital(**fields)

    assert refused(harness) == ErrorCode.IDENTITY_MISMATCH
    assert harness.converter.calls == []


@pytest.mark.parametrize("halted", [False, True], ids=["converted", "halted"])
def test_document_named_differently_by_prepare_doc_is_processed_with_a_warning(
    harness: Harness, halted: bool
) -> None:
    fields: dict[str, Any] = {"document_id": "doc_report_20260101"}
    if halted:
        fields["processing_recommendation"] = "require_human_review"
    harness.put_born_digital(**fields)

    harness.process()

    dom = harness.dom()
    assert dom.document_id == "doc-1"
    mismatches = [
        warning
        for warning in dom.warnings
        if warning.code is WarningCode.DOCUMENT_ID_MISMATCH
    ]
    assert len(mismatches) == 1
    assert "doc_report" not in mismatches[0].message


def test_page_images_are_found_below_the_requested_document(harness: Harness) -> None:
    harness.put_metadata(document_id="made-up", pdf_type="image_only", num_pages=1)
    harness.put("01-preprocessed/doc-1/page_0000.png", b"png")
    harness.converter.responses["page_0000.png"] = TWO_PAGES

    harness.process()

    assert [call[0] for call in harness.converter.calls] == ["page_0000.png"]


def test_metadata_that_agrees_or_names_no_document_is_not_warned_about(
    harness: Harness,
) -> None:
    harness.put_born_digital(document_id="")

    harness.process()

    assert WarningCode.DOCUMENT_ID_MISMATCH not in codes(harness.dom())


def test_score_too_large_for_a_float_does_not_fail_the_document(
    harness: Harness,
) -> None:
    harness.put_born_digital(quality_assessment={"pre_ocr_risk": 10**400})

    harness.process()

    assert harness.dom().metadata.quality.pre_ocr_risk is None


def test_matching_identity_fields_are_accepted(harness: Harness) -> None:
    harness.put_born_digital(trace_id="t-1", source_track="document")

    assert harness.process().processing_status is ProcessingStatus.COMPLETE


def test_halted_document_gets_a_halted_dom_without_conversion(
    harness: Harness,
) -> None:
    harness.put_metadata(
        processing_status="halted",
        failure_reason="encryption_locked",
        tier="vlm_validated",
        num_pages=0,
    )

    outcome = harness.process()

    dom = harness.dom()
    assert outcome.processing_status is ProcessingStatus.HALTED
    assert dom.metadata.halt_reason == "encryption_locked"
    assert dom.metadata.requested_tier is ProcessingTier.VLM_VALIDATED
    assert dom.metadata.ocr_applied is False
    assert dom.pages == []
    assert dom.warnings == []
    assert harness.converter.calls == []


def test_half_a_surrogate_pair_in_upstream_text_does_not_stop_the_write(
    harness: Harness,
) -> None:
    harness.put_metadata(
        processing_status="halted",
        file_name="a\ud800.pdf",
        source_mime="x\udfff",
        failure_reason="bad \ud800",
    )

    harness.process()

    assert harness.dom().metadata.halt_reason == "bad \ufffd"
    assert harness.dom().metadata.source.file_name == "a\ufffd.pdf"


def test_page_images_are_converted_and_numbered(harness: Harness) -> None:
    harness.put_scan(page_image("first"), page_image("second"))

    harness.process()

    dom = harness.dom()
    assert [page.page_number for page in dom.pages] == [1, 2]
    assert [page.elements[0].text for page in dom.pages] == ["first", "second"]
    assert dom.metadata.ocr_applied is True
    assert dom.metadata.source.uri == harness.store.uri(
        ArtifactPath("dev", "t-1", Stage.PREPROCESSED)
    )


def test_page_image_that_cannot_be_converted_leaves_a_partial_dom(
    harness: Harness,
) -> None:
    harness.put_scan(page_image("first"), FAILURE, page_image("third"))

    outcome = harness.process()

    dom = harness.dom()
    assert outcome.processing_status is ProcessingStatus.PARTIAL
    assert [page.status for page in dom.pages] == [
        PageStatus.OK,
        PageStatus.FAILED,
        PageStatus.OK,
    ]
    assert WarningCode.PAGE_FAILED in codes(dom)


def test_pages_the_conversion_lost_are_listed_as_failed(harness: Harness) -> None:
    harness.put_born_digital()
    harness.put_metadata(pdf_type="born_digital", num_pages=3)

    harness.process()

    assert [page.status for page in harness.dom().pages] == [
        PageStatus.OK,
        PageStatus.OK,
        PageStatus.FAILED,
    ]


def test_format_without_pages_is_not_held_to_the_page_count(harness: Harness) -> None:
    unpaginated = page_image("Hello")
    content = unpaginated["document"]["json_content"]
    content["pages"] = {}
    content["texts"][0]["prov"] = []
    harness.put_metadata(file_name="letter.docx", num_pages=3)
    harness.put("00-source/letter.docx", b"PK")
    harness.converter.responses["letter.docx"] = unpaginated

    outcome = harness.process()

    assert outcome.processing_status is ProcessingStatus.COMPLETE
    assert [page.page_number for page in harness.dom().pages] == [1]


def test_blank_document_is_a_result(harness: Harness) -> None:
    harness.put_born_digital(BLANK)
    harness.put_metadata(pdf_type="born_digital", num_pages=1)

    assert harness.process().processing_status is ProcessingStatus.COMPLETE
    assert [page.status for page in harness.dom().pages] == [PageStatus.BLANK]


@pytest.mark.parametrize(
    "arrange",
    [
        pytest.param(lambda h: h.put_born_digital(FAILURE), id="file"),
        pytest.param(lambda h: h.put_scan(FAILURE, FAILURE), id="every-page"),
        pytest.param(
            lambda h: h.put_born_digital({"status": "success"}), id="no-content"
        ),
    ],
)
def test_document_without_a_usable_page_is_not_written(
    harness: Harness, arrange: Any
) -> None:
    arrange(harness)

    assert refused(harness) == ErrorCode.CONVERSION_FAILED


def test_failed_attempt_keeps_the_earlier_dom(harness: Harness) -> None:
    harness.put_born_digital()
    harness.process()
    earlier = harness.store.read(output(), max_bytes=10**7)
    harness.converter.responses["report.pdf"] = FAILURE

    with pytest.raises(ValidationError):
        harness.process()

    assert harness.store.read(output(), max_bytes=10**7) == earlier


class SlowPages(FakeConverter):
    """Takes a moment over every page that succeeds, as a server does."""

    def convert(
        self, file_name: str, content: bytes, options: ConversionOptions
    ) -> ConvertResponse:
        response = super().convert(file_name, content, options)
        time.sleep(0.05)
        return response


def test_service_failure_stops_the_job_before_the_remaining_pages(
    tmp_path: Path,
) -> None:
    # Without the pause the one worker can finish every page before the job is stopped.
    harness = Harness(tmp_path, SlowPages(), max_parallel_pages=1)
    broken = APIError("down", error_code=ErrorCode.DOCLING_UNAVAILABLE)
    harness.put_scan(broken, *[page_image("x")] * 20)

    assert refused(harness) == ErrorCode.DOCLING_UNAVAILABLE
    # The one worker may have picked up the next page before the rest were dropped.
    assert len(harness.converter.calls) < 20


class GatedConverter(FakeConverter):
    """Holds back one page until another has failed, to fix the order of events."""

    def __init__(self) -> None:
        super().__init__()
        self.other_failed = threading.Event()
        self.slow_page_finished = False

    def convert(
        self, file_name: str, content: bytes, options: ConversionOptions
    ) -> ConvertResponse:
        if file_name == "page_0000.png":
            assert self.other_failed.wait(timeout=5)
            self.slow_page_finished = True
            return ConvertResponse.model_validate(page_image("slow"))
        self.other_failed.set()
        msg = "down"
        raise APIError(msg, error_code=ErrorCode.DOCLING_TIMEOUT)


def test_running_conversions_are_waited_for_when_another_fails(
    tmp_path: Path,
) -> None:
    converter = GatedConverter()
    harness = Harness(tmp_path, converter, max_parallel_pages=2)
    harness.put_scan(page_image("slow"), page_image("broken"))

    assert refused(harness) == ErrorCode.DOCLING_TIMEOUT
    assert converter.slow_page_finished


class BarrierConverter(FakeConverter):
    """Answers only once two conversions are in flight, and notes their context."""

    def __init__(self) -> None:
        super().__init__()
        self.barrier = threading.Barrier(2)
        self.correlation_ids: list[str] = []

    def convert(
        self, file_name: str, content: bytes, options: ConversionOptions
    ) -> ConvertResponse:
        self.barrier.wait(timeout=5)
        self.correlation_ids.append(get_contextvars()["correlation_id"])
        return super().convert(file_name, content, options)


def test_pages_are_converted_in_parallel_with_the_callers_context(
    tmp_path: Path,
) -> None:
    converter = BarrierConverter()
    harness = Harness(tmp_path, converter, max_parallel_pages=2)
    harness.put_scan(page_image("a"), page_image("b"))

    with bound_contextvars(correlation_id="abc"):
        harness.process()

    assert converter.correlation_ids == ["abc", "abc"]


def test_missing_source_is_an_error(harness: Harness) -> None:
    harness.put_metadata()

    assert refused(harness) == ErrorCode.ARTIFACT_NOT_FOUND


def test_source_above_the_size_limit_is_an_error(tmp_path: Path) -> None:
    harness = Harness(tmp_path, max_source_bytes=2)
    harness.put_born_digital()

    assert refused(harness) == ErrorCode.ARTIFACT_TOO_LARGE


# Audio track


def put_transcript(harness: Harness, **fields: Any) -> None:
    harness.put(
        "02-transcribed/TranscriptMetadata.json",
        load_json("audio/two_speakers.json")
        | {"document_id": "doc-1", "trace_id": "t-1"}
        | fields,
    )


def test_transcript_becomes_a_dom_without_any_conversion(harness: Harness) -> None:
    put_transcript(harness)

    outcome = harness.process("audio")

    dom = harness.dom()
    assert outcome.processing_status is ProcessingStatus.COMPLETE
    assert dom.source_track == "audio"
    assert dom.created_at == NOW
    assert dom.metadata.ocr_applied is False
    assert dom.metadata.source.uri == (
        "gs://rag-pipeline-dev/9b7e4d02-1c36-4f8a-b5e9-2a6c0d9f3e44/"
        "00-source/meeting.wav"
    )
    assert dom.metadata.source.file_name == "meeting.wav"
    assert dom.pages[0].elements
    assert harness.converter.calls == []


@pytest.mark.parametrize(
    "source_file",
    [None, "meeting.wav", "https://example.test/meeting.wav", "gs://bucket-only/"],
)
def test_recording_that_is_no_storage_object_leaves_the_transcript_as_source(
    harness: Harness, source_file: str | None
) -> None:
    put_transcript(harness, source_file=source_file)

    harness.process("audio")

    source = harness.dom().metadata.source
    assert source.file_name == source_file
    assert source.uri == harness.store.uri(
        ArtifactPath("dev", "t-1", Stage.TRANSCRIBED, "TranscriptMetadata.json")
    )


def test_transcript_of_another_document_is_refused(harness: Harness) -> None:
    put_transcript(harness, document_id="doc-2")

    with pytest.raises(ValidationError) as caught:
        harness.process("audio")

    assert caught.value.error_code == ErrorCode.IDENTITY_MISMATCH


def test_low_signal_to_noise_is_carried_and_warned_about(tmp_path: Path) -> None:
    harness = Harness(tmp_path, audio_snr_warning_db=99.0)
    put_transcript(harness, audio_quality={"snr_db": 12.5})

    harness.process("audio")

    assert harness.dom().metadata.quality.audio_snr_db == 12.5
    assert WarningCode.AUDIO_QUALITY_LOW in codes(harness.dom())


def test_oversized_speaker_list_is_cut_and_costs_no_transcript() -> None:
    payload = load_json("audio/two_speakers.json")
    named = [{"id": number, "label": f"S{number}"} for number in range(5_000)]

    transcript = parse_transcript(payload | {"speakers": ["not one", *named]})

    assert [speaker.label for speaker in transcript.speakers[:2]] == ["S0", "S1"]
    assert len(transcript.speakers) == 1_000


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param(
            {"docling_document": {"texts": [{"text": "a"}] * 50_001}}, id="texts"
        ),
        pytest.param(
            {"docling_document": {"texts": [{}] * 30_000, "groups": [{}] * 30_000}},
            id="all-lists-together",
        ),
    ],
)
def test_transcript_with_too_many_items_is_refused(
    harness: Harness, fields: dict[str, Any]
) -> None:
    put_transcript(harness, **fields)

    assert refused(harness, "audio") == ErrorCode.INVALID_METADATA


@pytest.mark.parametrize("fields", [{"trace_id": "t-2"}, {"document_id": "doc-2"}])
def test_transcript_for_something_else_is_refused(
    harness: Harness, fields: dict[str, str]
) -> None:
    put_transcript(harness, **fields)

    assert refused(harness, "audio") == ErrorCode.IDENTITY_MISMATCH


def test_transcript_without_identity_is_accepted(harness: Harness) -> None:
    put_transcript(harness, trace_id=None, document_id=None)

    harness.process("audio")

    assert harness.dom().document_id == "doc-1"


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (None, ErrorCode.ARTIFACT_NOT_FOUND),
        (b"{", ErrorCode.INVALID_METADATA),
        (b"[1]", ErrorCode.INVALID_METADATA),
        (b'{"source_track": "document"}', ErrorCode.MISSING_SOURCE_TRACK),
    ],
)
def test_unusable_transcript_is_an_error(
    harness: Harness, content: bytes | None, code: ErrorCode
) -> None:
    if content is not None:
        harness.put("02-transcribed/TranscriptMetadata.json", content)

    assert refused(harness, "audio") == code


# Admission, status and readiness


def test_environment_that_is_not_served_is_refused_before_storage(
    tmp_path: Path,
) -> None:
    harness = Harness(tmp_path / "absent", allowed_environments=("staging",))

    with pytest.raises(AuthorizationError) as processing:
        harness.process()
    with pytest.raises(AuthorizationError) as asking:
        harness.status()

    assert processing.value.error_code == ErrorCode.ENVIRONMENT_NOT_ALLOWED
    assert asking.value.error_code == ErrorCode.ENVIRONMENT_NOT_ALLOWED


def _failure_lines(service: DocumentService) -> list[str]:
    lines = service.metrics.render().decode().splitlines()
    return sorted(line for line in lines if line.startswith("unify_failures_total{"))


def _failures(code: str, count: float = 1.0) -> str:
    labels = f'error_code="{code}",source_track="document"'
    return f"unify_failures_total{{{labels}}} {count}"


def test_requests_refused_at_admission_are_counted_as_failures(
    tmp_path: Path,
) -> None:
    refused: list[str | None] = []

    class AskingAgain(FakeConverter):
        def convert(
            self, file_name: str, content: bytes, options: ConversionOptions
        ) -> ConvertResponse:
            for trace_id in ("t-1", "t-2"):
                with pytest.raises(ProjectBaseError) as caught:
                    harness.service.process(replace(job(), trace_id=trace_id))
                refused.append(caught.value.error_code)
            return super().convert(file_name, content, options)

    harness = Harness(tmp_path, AskingAgain(), max_concurrent_documents=1)
    harness.put_born_digital()

    harness.process()

    assert refused == ["ALREADY_PROCESSING", "SERVICE_BUSY"]
    assert _failure_lines(harness.service) == [
        _failures("ALREADY_PROCESSING"),
        _failures("SERVICE_BUSY"),
    ]


def test_a_request_for_another_environment_is_counted_as_a_failure(
    tmp_path: Path,
) -> None:
    harness = Harness(tmp_path, allowed_environments=("staging",))

    with pytest.raises(AuthorizationError):
        harness.process()

    assert _failure_lines(harness.service) == [_failures("ENVIRONMENT_NOT_ALLOWED")]


def test_a_failure_of_an_admitted_job_is_counted_once(harness: Harness) -> None:
    harness.put_born_digital(FAILURE)

    with pytest.raises(ValidationError):
        harness.process()

    assert _failure_lines(harness.service) == [_failures("CONVERSION_FAILED")]


def test_unknown_trace_has_no_status(harness: Harness) -> None:
    assert harness.status() is None


def test_status_of_a_malformed_trace_id_is_an_error(harness: Harness) -> None:
    with pytest.raises(ValidationError) as caught:
        harness.service.status("dev", "../etc")

    assert caught.value.error_code == ErrorCode.INVALID_REQUEST


def test_status_follows_a_job_from_running_to_completed(tmp_path: Path) -> None:
    seen: list[JobStatus | None] = []

    class Watching(FakeConverter):
        def convert(
            self, file_name: str, content: bytes, options: ConversionOptions
        ) -> ConvertResponse:
            seen.append(harness.status())
            return super().convert(file_name, content, options)

    harness = Harness(tmp_path, Watching())
    harness.put_born_digital()

    harness.process()

    assert seen == [JobStatus(JobState.PROCESSING)]
    assert harness.status() == JobStatus(
        JobState.COMPLETED, output_path=harness.store.uri(output())
    )


def test_status_of_a_failed_job_names_the_code_and_any_earlier_dom(
    harness: Harness,
) -> None:
    harness.put_born_digital(FAILURE)
    with pytest.raises(ValidationError):
        harness.process()
    assert harness.status() == JobStatus(
        JobState.FAILED, error_code=ErrorCode.CONVERSION_FAILED
    )

    harness.converter.responses["report.pdf"] = TWO_PAGES
    harness.process()
    harness.converter.responses["report.pdf"] = FAILURE
    with pytest.raises(ValidationError):
        harness.process()

    assert harness.status() == JobStatus(
        JobState.FAILED,
        output_path=harness.store.uri(output()),
        error_code=ErrorCode.CONVERSION_FAILED,
    )


def test_default_clock_stamps_the_dom_in_utc(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.put_born_digital()
    service = DocumentService(harness.store, harness.converter, Settings())

    before = datetime.now(UTC)
    service.process(job())

    assert before <= harness.dom().created_at <= datetime.now(UTC)
    assert harness.dom().created_at.utcoffset() == timedelta(0)


def test_readiness_checks_pass_the_adapters_answer_on(tmp_path: Path) -> None:
    harness = Harness(tmp_path / "absent")
    harness.converter.check_error = APIError(
        "down", error_code=ErrorCode.DOCLING_UNAVAILABLE
    )

    with pytest.raises(ProjectBaseError) as storage:
        harness.service.check_storage()
    with pytest.raises(APIError):
        harness.service.check_converter()

    assert storage.value.error_code == ErrorCode.STORAGE_DENIED


# Logging


def test_job_is_logged_at_start_and_end_without_its_content(harness: Harness) -> None:
    harness.put_born_digital()

    with capture_logs() as records:
        harness.process()

    started, finished = (r for r in records if r["event"].startswith("processing_"))
    assert started["event"] == "processing_started"
    assert finished["event"] == "processing_finished"
    assert finished["status"] == "complete"
    assert finished["tier"] == "standard"
    assert finished["pages"] == 2
    assert finished["elements"] == sum(len(p.elements) for p in harness.dom().pages)
    assert finished["duration_ms"] >= 0
    longest = max((e.text for p in harness.dom().pages for e in p.elements), key=len)
    assert longest not in str(records)


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (FAILURE, "CONVERSION_FAILED"),
        (RuntimeError("secret"), "INTERNAL_ERROR"),
    ],
)
def test_failed_job_is_logged_with_its_code_only(
    harness: Harness, response: Any, code: str
) -> None:
    harness.put_born_digital(response)

    with capture_logs() as records, pytest.raises((ProjectBaseError, RuntimeError)):
        harness.process()

    last = records[-1]
    assert (last["event"], last["error_code"]) == ("processing_failed", code)
    assert "secret" not in str(records)
