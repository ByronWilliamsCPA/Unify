"""Document and transcript text never reaches the log, even at DEBUG."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from foundry_unify.adapters.local import LocalArtifactStore
from foundry_unify.app import create_app
from foundry_unify.contracts.output import DoclingDOM
from foundry_unify.core.config import Settings
from foundry_unify.service import DocumentService
from tests.support.fakes import FakeConverter
from tests.support.fixtures import load_json

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.integration, pytest.mark.security]

# Shorter strings, such as a page number, turn up in ids and timestamps by chance.
_TELLING_LENGTH = 12


def _put(path: Path, content: bytes | dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        content if isinstance(content, bytes) else json.dumps(content).encode()
    )


@pytest.mark.parametrize("track", ["document", "audio"])
def test_processing_logs_no_content(
    track: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    settings = Settings(
        _env_file=None,
        storage_backend="local",
        local_storage_root=tmp_path,
        log_level="DEBUG",
        json_logs=True,
    )
    converter = FakeConverter()
    converter.responses["annual-report.pdf"] = load_json(
        "docling/real_pdf_two_pages.json"
    )
    transcript = load_json("audio/two_speakers.json")
    trace, document_id = "trace-logs", "annual-report"
    if track == "audio":
        trace, document_id = transcript["trace_id"], transcript["document_id"]
    base = tmp_path / "rag-pipeline-dev" / trace
    if track == "audio":
        _put(base / "02-transcribed" / "TranscriptMetadata.json", transcript)
    else:
        _put(
            base / "01-preprocessed" / "DocumentMetadata.json",
            load_json("document/born_digital.json"),
        )
        _put(base / "00-source" / "annual-report.pdf", b"%PDF-1.7")
    service = DocumentService(
        LocalArtifactStore(tmp_path, settings.gcs_bucket_template), converter, settings
    )

    with TestClient(create_app(settings, service=service)) as client:
        response = client.post(
            "/v1/process",
            json={
                "trace_id": trace,
                "document_id": document_id,
                "source_track": track,
            },
        )

    assert response.status_code == 200, response.text
    written = DoclingDOM.model_validate_json(
        (base / "03-docling-dom" / "DoclingDOM.json").read_bytes()
    )
    texts = [
        element.text
        for page in written.pages
        for element in page.elements
        if len(element.text) >= _TELLING_LENGTH
    ]
    captured = capsys.readouterr()
    logs = captured.out + captured.err
    assert texts
    assert "processing_finished" in logs
    assert [text for text in texts if text[:_TELLING_LENGTH] in logs] == []
