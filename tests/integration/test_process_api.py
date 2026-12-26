"""The spec's gate tests: requests in, ``DoclingDOM.json`` out.

The whole application runs over a local artifact store. Only docling-serve is
replaced, by ``FakeConverter``.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Event
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from foundry_unify.adapters.local import LocalArtifactStore
from foundry_unify.app import create_app
from foundry_unify.contracts.output import DoclingDOM, ProcessingStatus
from foundry_unify.core.config import Settings
from foundry_unify.service import DocumentService
from tests.support.fakes import FakeConverter
from tests.support.fixtures import load_json

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator
    from pathlib import Path

    from foundry_unify.contracts.docling import ConvertResponse
    from foundry_unify.routing.conversion import ConversionOptions

pytestmark = pytest.mark.integration

TRACE = "9b7e4d02-1c36-4f8a-b5e9-2a6c0d9f3e44"
AUDIO_DOCUMENT = "3f0c2a5e-8d4b-4c1e-9a57-6b2d1e0f7a11"
# Only a failing run waits this long: every wait ends as soon as its event is set.
WAIT_SECONDS = 10


@dataclass
class Pipeline:
    """A running service and the bucket it shares with its neighbours."""

    client: TestClient
    converter: FakeConverter
    root: Path

    @property
    def bucket(self) -> Path:
        return self.root / "rag-pipeline-dev"

    def put(self, key: str, content: bytes | dict[str, Any]) -> None:
        path = self.bucket / TRACE / key
        path.parent.mkdir(parents=True, exist_ok=True)
        if not isinstance(content, bytes):
            content = json.dumps(content).encode()
        path.write_bytes(content)

    def put_born_digital(self, **changes: Any) -> None:
        metadata = load_json("document/born_digital.json") | changes
        self.put("01-preprocessed/DocumentMetadata.json", metadata)
        self.put("00-source/annual-report.pdf", b"%PDF-1.7")
        self.converter.responses["annual-report.pdf"] = load_json(
            "docling/real_pdf_two_pages.json"
        )

    def put_transcript(self, fixture: str) -> None:
        self.put(
            "02-transcribed/TranscriptMetadata.json",
            load_json(f"audio/{fixture}.json"),
        )

    def process(self, source_track: str | None, document_id: str) -> Any:
        body = {"trace_id": TRACE, "document_id": document_id}
        if source_track is not None:
            body["source_track"] = source_track
        return self.client.post("/v1/process", json=body)

    def dom_file(self) -> Path:
        return self.bucket / TRACE / "03-docling-dom" / "DoclingDOM.json"

    def dom(self) -> DoclingDOM:
        return DoclingDOM.model_validate_json(self.dom_file().read_bytes())

    def status(self) -> Any:
        return self.client.get(f"/v1/status/{TRACE}").json()


@contextmanager
def running(root: Path, converter: FakeConverter) -> Generator[Pipeline]:
    """Run the application over a local store below ``root``."""
    settings = Settings(
        _env_file=None, storage_backend="local", local_storage_root=root
    )
    service = DocumentService(
        LocalArtifactStore(root, settings.gcs_bucket_template),
        converter,
        settings,
    )
    with TestClient(create_app(settings, service=service)) as client:
        yield Pipeline(client, converter, root)


@pytest.fixture
def pipeline(tmp_path: Path) -> Iterator[Pipeline]:
    with running(tmp_path, FakeConverter()) as active:
        yield active


def test_born_digital_document_becomes_a_valid_dom(pipeline: Pipeline) -> None:
    pipeline.put_born_digital()

    response = pipeline.process("document", "annual-report")

    assert response.status_code == 200
    body = response.json()
    assert body["output_path"] == pipeline.dom_file().as_uri()
    assert body["processing_tier"] == "standard"
    assert body["processing_status"] == "complete"
    dom = pipeline.dom()
    assert (dom.trace_id, dom.document_id) == (TRACE, "annual-report")
    assert dom.source_track == "document"
    assert dom.processing_status is ProcessingStatus.COMPLETE
    assert [page.page_number for page in dom.pages] == [1, 2]
    assert all(page.elements for page in dom.pages)
    assert pipeline.status() == {
        "trace_id": TRACE,
        "status": "completed",
        "output_path": body["output_path"],
        "error_code": None,
    }


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        (
            {"ocr_enabled": False, "tables_enabled": True, "table_mode": "fast"},
            {"do_ocr": False, "do_table_structure": True, "table_mode": "fast"},
        ),
        (
            {
                "ocr_enabled": True,
                "ocr_force": True,
                "ocr_engine": "tesseract",
                "ocr_lang": "ara+fas",
                "tables_enabled": False,
                "enrich_code": True,
                "enrich_formula": True,
            },
            {
                "do_ocr": True,
                "force_ocr": True,
                "ocr_preset": "tesseract",
                "ocr_lang": ("ara", "fas"),
                "do_table_structure": False,
                "do_code_enrichment": True,
                "do_formula_enrichment": True,
            },
        ),
    ],
    ids=["text-layer", "scanned-arabic"],
)
def test_routing_params_reach_the_converter(
    pipeline: Pipeline, params: dict[str, Any], expected: dict[str, Any]
) -> None:
    pipeline.put_born_digital(docling_params=params)

    assert pipeline.process("document", "annual-report").status_code == 200

    ((_, content, options),) = pipeline.converter.calls
    assert content == b"%PDF-1.7"
    assert {name: getattr(options, name) for name in expected} == expected


def test_audio_passes_through_without_ocr(pipeline: Pipeline) -> None:
    pipeline.put_transcript("two_speakers")

    response = pipeline.process("audio", AUDIO_DOCUMENT)

    assert response.status_code == 200
    assert pipeline.converter.calls == []
    dom = pipeline.dom()
    assert dom.source_track == "audio"
    assert dom.metadata.ocr_applied is False
    assert dom.pages[0].elements
    assert any(element.audio_fields for element in dom.pages[0].elements)


def assert_refused(pipeline: Pipeline, response: Any, code: str) -> None:
    assert response.status_code == 422
    assert response.json()["error_code"] == code
    assert response.json()["trace_id"] == TRACE
    assert response.json()["retryable"] is False
    assert not pipeline.dom_file().exists()


def test_request_without_source_track_is_refused(pipeline: Pipeline) -> None:
    pipeline.put_born_digital()

    response = pipeline.process(None, "annual-report")

    assert_refused(pipeline, response, "MISSING_SOURCE_TRACK")


@pytest.mark.parametrize(
    ("fixture", "code"),
    [
        ("missing_source_track", "MISSING_SOURCE_TRACK"),
        ("empty_transcript", "EMPTY_TRANSCRIPT"),
        ("missing_dom", "MISSING_DOCLING_DOM"),
    ],
)
def test_unusable_transcript_is_refused_with_its_code(
    pipeline: Pipeline, fixture: str, code: str
) -> None:
    pipeline.put_transcript(fixture)

    response = pipeline.process("audio", AUDIO_DOCUMENT)

    assert_refused(pipeline, response, code)
    assert pipeline.status()["status"] == "failed"
    assert pipeline.status()["error_code"] == code


@dataclass
class HeldConverter(FakeConverter):
    """Holds every conversion until the test lets it go.

    Attributes:
        started (Event): Set once a conversion is under way.
        release (Event): Set by the test to let it finish.
    """

    started: Event = field(default_factory=Event)
    release: Event = field(default_factory=Event)

    def convert(
        self, file_name: str, content: bytes, options: ConversionOptions
    ) -> ConvertResponse:
        self.started.set()
        # A liveness answer that waited for this conversion would end up here.
        assert self.release.wait(WAIT_SECONDS), "the test never released this"
        return super().convert(file_name, content, options)


def test_liveness_answers_while_a_conversion_is_running(tmp_path: Path) -> None:
    converter = HeldConverter()
    with running(tmp_path, converter) as active, ThreadPoolExecutor(1) as caller:
        active.put_born_digital()
        conversion = caller.submit(active.process, "document", "annual-report")
        try:
            assert converter.started.wait(WAIT_SECONDS)
            live = active.client.get("/health/live")
            state = active.status()["status"]
            answered_during_conversion = not conversion.done()
        finally:
            converter.release.set()
        response = conversion.result(WAIT_SECONDS)

    assert answered_during_conversion
    assert state == "processing"
    assert live.status_code == 200
    assert live.json()["status"] == "ok"
    assert response.status_code == 200


def test_application_wired_from_settings_processes_audio(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        storage_backend="local",
        local_storage_root=tmp_path,
        api_key="key",
        # Nothing listens there: the audio track must not need it.
        docling_serve_url="http://127.0.0.1:9",
    )

    with TestClient(create_app(settings)) as client:
        pipeline = Pipeline(client, FakeConverter(), tmp_path)
        pipeline.put_transcript("two_speakers")
        client.headers["X-API-Key"] = "key"

        response = pipeline.process("audio", AUDIO_DOCUMENT)

    assert response.status_code == 200
    assert pipeline.dom().source_track == "audio"


def test_metrics_are_off_unless_enabled(pipeline: Pipeline) -> None:
    assert pipeline.client.get("/metrics").status_code == 404


def test_metrics_count_what_the_service_did(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        storage_backend="local",
        local_storage_root=tmp_path,
        metrics_enabled=True,
    )
    service = DocumentService(
        LocalArtifactStore(tmp_path, settings.gcs_bucket_template),
        FakeConverter(),
        settings,
    )
    with TestClient(create_app(settings, service=service)) as client:
        client.post(
            "/v1/process",
            json={"trace_id": TRACE, "document_id": "x", "source_track": "audio"},
        )
        response = client.get("/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert 'unify_failures_total{error_code="ARTIFACT_NOT_FOUND"' in response.text
    assert TRACE not in response.text
