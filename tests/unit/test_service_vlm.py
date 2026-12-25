"""The VLM tier runs only when enabled, and never costs the document."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from foundry_unify.adapters.local import LocalArtifactStore
from foundry_unify.contracts.docling import ConvertResponse
from foundry_unify.contracts.output import DoclingDOM, ProcessingTier, WarningCode
from foundry_unify.core.config import Settings
from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import APIError
from foundry_unify.jobs import ProcessingJob
from foundry_unify.service import DocumentService
from tests.support.fixtures import load_json

if TYPE_CHECKING:
    from pathlib import Path

    from foundry_unify.routing.conversion import ConversionOptions


class VlmAwareConverter:
    """Answers the standard pipeline; the VLM pipeline does as told."""

    def __init__(self, vlm: str) -> None:
        self.vlm = vlm
        self.options: list[ConversionOptions] = []

    def convert(
        self, file_name: str, content: bytes, options: ConversionOptions
    ) -> ConvertResponse:
        self.options.append(options)
        if options.pipeline == "vlm":
            if self.vlm == "failure":
                return ConvertResponse.model_validate({"status": "failure"})
            if self.vlm != "ok":
                msg = "docling-serve failed"
                raise APIError(msg, error_code=ErrorCode(self.vlm))
        return ConvertResponse.model_validate(
            load_json("docling/real_pdf_two_pages.json")
        )

    def check(self) -> None:
        """Always ready."""


def _process(
    tmp_path: Path, converter: VlmAwareConverter, tier: str, **settings: Any
) -> DoclingDOM:
    base = tmp_path / "rag-pipeline-dev" / "trace-1"
    (base / "01-preprocessed").mkdir(parents=True)
    (base / "00-source").mkdir()
    metadata = load_json("document/born_digital.json") | {"tier": tier}
    metadata.pop("processing_recommendation", None)
    (base / "01-preprocessed" / "DocumentMetadata.json").write_text(
        json.dumps(metadata), encoding="utf-8"
    )
    (base / "00-source" / "annual-report.pdf").write_bytes(b"%PDF-1.7")
    config = Settings(
        _env_file=None,
        storage_backend="local",
        local_storage_root=tmp_path,
        **settings,
    )
    store = LocalArtifactStore(tmp_path, config.gcs_bucket_template)
    service = DocumentService(store, converter, config)
    service.process(
        ProcessingJob(
            env="dev",
            trace_id="trace-1",
            document_id="annual-report",
            source_track="document",
        )
    )
    written = base / "03-docling-dom" / "DoclingDOM.json"
    return DoclingDOM.model_validate_json(written.read_bytes())


def _tier_warnings(dom: DoclingDOM) -> list[str]:
    return [w.message for w in dom.warnings if w.code is WarningCode.TIER_FALLBACK]


def test_the_vlm_pipeline_runs_for_a_document_that_asks_for_it(tmp_path: Path):
    converter = VlmAwareConverter("ok")

    dom = _process(
        tmp_path, converter, "vlm_assisted", vlm_enabled=True, vlm_preset="model-x"
    )

    assert [(o.pipeline, o.vlm_preset) for o in converter.options] == [
        ("vlm", "model-x")
    ]
    assert dom.metadata.processing_tier is ProcessingTier.VLM_ASSISTED
    assert dom.metadata.ocr_applied is None
    assert dom.metadata.engine_options["pipeline"] == "vlm"
    assert dom.metadata.engine_options["vlm_pipeline_preset"] == "model-x"
    assert dom.pages[0].elements[0].ocr_engine_provenance == "vlm:model-x"
    assert _tier_warnings(dom) == []


def test_validation_is_not_claimed(tmp_path: Path):
    dom = _process(tmp_path, VlmAwareConverter("ok"), "vlm_validated", vlm_enabled=True)

    assert dom.metadata.processing_tier is ProcessingTier.VLM_ASSISTED
    assert dom.metadata.requested_tier is ProcessingTier.VLM_VALIDATED
    assert _tier_warnings(dom) == [
        "Tier vlm_validated is not available; vlm_assisted ran."
    ]
    assert dom.pages[0].elements[0].ocr_engine_provenance == "vlm"


@pytest.mark.parametrize(
    "failure",
    ["failure", "DOCLING_TIMEOUT", "DOCLING_REJECTED", "DOCLING_BAD_RESPONSE"],
)
def test_a_failed_vlm_run_falls_back_to_the_standard_tier(failure: str, tmp_path: Path):
    converter = VlmAwareConverter(failure)

    dom = _process(tmp_path, converter, "vlm_assisted", vlm_enabled=True)

    assert [o.pipeline for o in converter.options] == ["vlm", "standard"]
    assert dom.metadata.processing_tier is ProcessingTier.STANDARD
    assert "pipeline" not in dom.metadata.engine_options
    assert _tier_warnings(dom) == ["The VLM pipeline failed; the standard tier ran."]


def test_an_unreachable_docling_serve_is_not_retried_as_standard(tmp_path: Path):
    converter = VlmAwareConverter("DOCLING_UNAVAILABLE")

    with pytest.raises(APIError):
        _process(tmp_path, converter, "vlm_assisted", vlm_enabled=True)

    assert [o.pipeline for o in converter.options] == ["vlm"]


@pytest.mark.parametrize(
    ("tier", "enabled"), [("vlm_assisted", False), ("standard", True)]
)
def test_the_vlm_pipeline_stays_off_unless_enabled_and_asked_for(
    tier: str, enabled: bool, tmp_path: Path
):
    converter = VlmAwareConverter("ok")

    dom = _process(tmp_path, converter, tier, vlm_enabled=enabled)

    assert [o.pipeline for o in converter.options] == ["standard"]
    assert dom.metadata.processing_tier is ProcessingTier.STANDARD
