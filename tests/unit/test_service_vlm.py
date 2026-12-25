"""The VLM tier runs only when enabled, and never costs the document."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from structlog.testing import capture_logs

from foundry_unify.adapters.docling_client import (
    DoclingClientConfig,
    DoclingServeClient,
)
from foundry_unify.adapters.local import LocalArtifactStore
from foundry_unify.contracts.docling import ConvertResponse
from foundry_unify.contracts.output import (
    DoclingDOM,
    ProcessingStatus,
    ProcessingTier,
    WarningCode,
)
from foundry_unify.core.config import Settings
from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import APIError, ValidationError
from foundry_unify.jobs import ProcessingJob
from foundry_unify.service import DocumentService
from tests.support.fixtures import load_json

if TYPE_CHECKING:
    from pathlib import Path

    from foundry_unify.routing.conversion import ConversionOptions, DocumentConverter

PICTURE = "<picture>"
FELL_BACK = "The VLM pipeline failed; the standard tier ran."
NO_PIPELINE = (
    "Tier vlm_assisted has no VLM pipeline for this file format; the standard tier ran."
)
RECOVERED = (
    "The standard pipeline recovered more pages than the VLM pipeline; the "
    "standard tier ran."
)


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


class Pipelines:
    """Gives each pipeline its own answer: a response body or an exception."""

    def __init__(self, *, vlm: Any, standard: Any) -> None:
        self.answers = {"vlm": vlm, "standard": standard}
        self.options: list[ConversionOptions] = []

    def convert(
        self, file_name: str, content: bytes, options: ConversionOptions
    ) -> ConvertResponse:
        self.options.append(options)
        answer = self.answers[options.pipeline]
        if isinstance(answer, Exception):
            raise answer
        return ConvertResponse.model_validate(answer)

    def check(self) -> None:
        """Always ready."""


def _reply(*pages: str | None) -> dict[str, Any]:
    """Build docling's answer from one entry per page.

    Text is the page's only paragraph, ``""`` a blank page, ``PICTURE`` a page with
    nothing but a picture, and None a page the pipeline lost.
    """
    texts: list[dict[str, Any]] = []
    pictures: list[dict[str, Any]] = []
    children: list[dict[str, str]] = []
    errors: list[dict[str, Any]] = []
    for number, text in enumerate(pages, start=1):
        if text is None:
            errors.append({"component_type": "model", "page_no": number})
            continue
        if not text:
            continue
        kind, items = ("pictures", pictures) if text == PICTURE else ("texts", texts)
        ref = f"#/{kind}/{len(items)}"
        item: dict[str, Any] = {"self_ref": ref, "prov": [{"page_no": number}]}
        if text == PICTURE:
            item |= {"label": "picture"}
        else:
            item |= {"label": "text", "text": text}
        items.append(item)
        children.append({"$ref": ref})
    size = {"size": {"width": 612, "height": 792}}
    numbers = range(1, len(pages) + 1)
    return {
        "status": "partial_success" if errors else "success",
        "errors": errors,
        # A page without scores would count as lost in a partial result.
        "confidence": {"pages": {str(n): {} for n in numbers if pages[n - 1] == ""}},
        "document": {
            "json_content": {
                "body": {"children": children},
                "texts": texts,
                "pictures": pictures,
                "pages": {str(n): size for n in numbers},
            }
        },
    }


def _service(
    tmp_path: Path,
    converter: DocumentConverter,
    tier: str,
    *,
    file_name: str = "annual-report.pdf",
    pages: int = 2,
    **settings: Any,
) -> tuple[DocumentService, Path]:
    """Store one born-digital document; return the service and where its DOM goes."""
    base = tmp_path / "rag-pipeline-dev" / "trace-1"
    (base / "01-preprocessed").mkdir(parents=True)
    (base / "00-source").mkdir()
    metadata = load_json("document/born_digital.json") | {
        "tier": tier,
        "file_name": file_name,
        "num_pages": pages,
    }
    metadata.pop("processing_recommendation", None)
    (base / "01-preprocessed" / "DocumentMetadata.json").write_text(
        json.dumps(metadata), encoding="utf-8"
    )
    (base / "00-source" / file_name).write_bytes(b"%PDF-1.7")
    config = Settings(
        _env_file=None,
        storage_backend="local",
        local_storage_root=tmp_path,
        **settings,
    )
    store = LocalArtifactStore(tmp_path, config.gcs_bucket_template)
    service = DocumentService(store, converter, config)
    return service, base / "03-docling-dom" / "DoclingDOM.json"


def _run(service: DocumentService, written: Path) -> DoclingDOM:
    service.process(
        ProcessingJob(
            env="dev",
            trace_id="trace-1",
            document_id="annual-report",
            source_track="document",
        )
    )
    return DoclingDOM.model_validate_json(written.read_bytes())


def _process(
    tmp_path: Path, converter: DocumentConverter, tier: str, **settings: Any
) -> DoclingDOM:
    return _run(*_service(tmp_path, converter, tier, **settings))


def _fallbacks(service: DocumentService) -> list[str]:
    lines = service.metrics.render().decode().splitlines()
    return [line for line in lines if line.startswith("unify_vlm_fallbacks_total{")]


def _counted(reason: str) -> list[str]:
    return [f'unify_vlm_fallbacks_total{{reason="{reason}"}} 1.0']


def _texts(dom: DoclingDOM) -> list[str]:
    return [element.text for page in dom.pages for element in page.elements]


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
    assert _tier_warnings(dom) == [FELL_BACK]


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


@pytest.mark.parametrize("fate", ["failure", "lost"])
def test_a_vlm_task_the_server_did_not_run_falls_back(fate: str, tmp_path: Path):
    submitted: list[str] = []

    def server(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/v1/convert/file/async"):
            vlm = b'name="pipeline"\r\n\r\nvlm\r\n' in request.read()
            submitted.append("vlm" if vlm else "standard")
            task = {"task_id": submitted[-1], "task_status": "pending"}
            return httpx.Response(200, json=task)
        if "/v1/result/" in path:
            return httpx.Response(
                200, json=load_json("docling/real_pdf_two_pages.json")
            )
        task_id = path.rsplit("/", 1)[-1]
        if task_id == "vlm" and fate == "lost":
            return httpx.Response(404)
        status = "failure" if task_id == "vlm" else "success"
        return httpx.Response(200, json={"task_id": task_id, "task_status": status})

    client = DoclingServeClient(
        httpx.Client(
            base_url="http://docling.test", transport=httpx.MockTransport(server)
        ),
        DoclingClientConfig(
            timeout_seconds=300.0,
            request_timeout_seconds=60.0,
            poll_interval_seconds=1.0,
            max_attempts=1,
            max_response_bytes=10_000_000,
        ),
        sleep=lambda _: None,
    )
    service, written = _service(tmp_path, client, "vlm_assisted", vlm_enabled=True)

    dom = _run(service, written)

    assert submitted == ["vlm", "vlm", "standard"]
    assert dom.metadata.processing_tier is ProcessingTier.STANDARD
    assert _tier_warnings(dom) == [FELL_BACK]
    assert _fallbacks(service) == _counted("DOCLING_UNAVAILABLE")


def test_a_word_file_is_not_claimed_as_vlm_assisted(tmp_path: Path):
    converter = Pipelines(
        vlm=AssertionError("Word files have no VLM pipeline"),
        standard=load_json("docling/real_docx_formatted.json"),
    )
    service, written = _service(
        tmp_path,
        converter,
        "vlm_assisted",
        file_name="report.docx",
        vlm_enabled=True,
    )

    dom = _run(service, written)

    assert [o.pipeline for o in converter.options] == ["standard"]
    assert dom.metadata.processing_tier is ProcessingTier.STANDARD
    assert "pipeline" not in dom.metadata.engine_options
    provenance = {e.ocr_engine_provenance for p in dom.pages for e in p.elements}
    assert "vlm" not in provenance
    assert _tier_warnings(dom) == [NO_PIPELINE]
    assert _fallbacks(service) == []


@pytest.mark.parametrize(
    ("vlm", "standard"),
    [
        (("One.", "Two.", None), ("", "", "")),
        (("From VLM.", None), (None, "From standard.")),
        (("One.", None), ("Uno.", "")),
    ],
)
def test_a_vlm_result_with_a_lost_page_is_kept_unless_standard_reads_more(
    vlm: tuple[str | None, ...], standard: tuple[str | None, ...], tmp_path: Path
):
    converter = Pipelines(vlm=_reply(*vlm), standard=_reply(*standard))
    service, written = _service(
        tmp_path, converter, "vlm_assisted", pages=len(vlm), vlm_enabled=True
    )

    dom = _run(service, written)

    assert [o.pipeline for o in converter.options] == ["vlm", "standard"]
    assert dom.metadata.processing_tier is ProcessingTier.VLM_ASSISTED
    assert dom.processing_status is ProcessingStatus.PARTIAL
    assert _texts(dom) == [text for text in vlm if text]
    assert _tier_warnings(dom) == []
    assert _fallbacks(service) == _counted("failed_pages")


def test_a_page_only_the_standard_run_converts_is_not_lost(tmp_path: Path):
    converter = Pipelines(vlm=_reply("One.", None), standard=_reply("Uno.", PICTURE))

    dom = _process(tmp_path, converter, "vlm_assisted", vlm_enabled=True)

    assert dom.metadata.processing_tier is ProcessingTier.STANDARD
    assert dom.processing_status is ProcessingStatus.COMPLETE
    assert _tier_warnings(dom) == [RECOVERED]


@pytest.mark.parametrize(
    ("vlm", "reason"),
    [
        (("One.", None, None), "failed_pages"),
        (("", "", ""), "no_text"),
        ((PICTURE, PICTURE, PICTURE), "no_text"),
    ],
)
def test_the_standard_result_is_used_when_it_reads_more_pages(
    vlm: tuple[str | None, ...], reason: str, tmp_path: Path
):
    converter = Pipelines(vlm=_reply(*vlm), standard=_reply("One.", "Two.", "Three."))
    service, written = _service(
        tmp_path, converter, "vlm_assisted", pages=3, vlm_enabled=True
    )

    with capture_logs() as records:
        dom = _run(service, written)

    assert dom.metadata.processing_tier is ProcessingTier.STANDARD
    assert _texts(dom) == ["One.", "Two.", "Three."]
    assert _tier_warnings(dom) == [RECOVERED]
    assert _fallbacks(service) == _counted(reason)
    logged = [r["reason"] for r in records if r["event"] == "vlm_fallback"]
    assert logged == [reason]


def test_a_document_that_is_blank_to_both_pipelines_stays_vlm(tmp_path: Path):
    converter = Pipelines(vlm=_reply("", ""), standard=_reply("", ""))

    dom = _process(tmp_path, converter, "vlm_assisted", vlm_enabled=True)

    assert [o.pipeline for o in converter.options] == ["vlm", "standard"]
    assert dom.metadata.processing_tier is ProcessingTier.VLM_ASSISTED
    assert _tier_warnings(dom) == []


def test_a_page_neither_pipeline_got_does_not_discard_the_vlm_result(
    tmp_path: Path,
):
    converter = Pipelines(vlm=_reply("One.", "Two."), standard=_reply("1.", "2."))

    dom = _process(tmp_path, converter, "vlm_assisted", pages=3, vlm_enabled=True)

    assert dom.metadata.processing_tier is ProcessingTier.VLM_ASSISTED
    assert _texts(dom) == ["One.", "Two."]
    assert _tier_warnings(dom) == []


@pytest.mark.parametrize("pages", [("One.", None), (PICTURE, None)])
def test_a_vlm_result_is_written_when_the_standard_run_cannot_convert(
    pages: tuple[str | None, ...], tmp_path: Path
):
    converter = Pipelines(vlm=_reply(*pages), standard={"status": "failure"})

    dom = _process(tmp_path, converter, "vlm_assisted", vlm_enabled=True)

    assert dom.metadata.processing_tier is ProcessingTier.VLM_ASSISTED
    assert dom.processing_status is ProcessingStatus.PARTIAL
    assert [
        w.message for w in dom.warnings if w.code is WarningCode.CONVERSION_ERROR
    ] == ["The standard pipeline failed; the VLM result was kept as it is."]


@pytest.mark.parametrize(
    ("vlm", "standard", "raised"),
    [
        # A retry may still do better, so nothing is written yet.
        (
            ("One.", None),
            APIError("down", error_code=ErrorCode.DOCLING_UNAVAILABLE),
            APIError,
        ),
        # The VLM run has nothing worth keeping.
        (("", ""), {"status": "failure"}, ValidationError),
    ],
)
def test_a_failed_standard_run_is_reported_when_vlm_cannot_stand_in(
    vlm: tuple[str | None, ...],
    standard: Any,
    raised: type[Exception],
    tmp_path: Path,
):
    converter = Pipelines(vlm=_reply(*vlm), standard=standard)
    service, written = _service(tmp_path, converter, "vlm_assisted", vlm_enabled=True)

    with pytest.raises(raised):
        _run(service, written)

    assert not written.exists()
    assert len(_fallbacks(service)) == 1


def test_a_vlm_failure_is_logged_with_its_code_and_status_only(tmp_path: Path):
    refused = APIError(
        "docling-serve rejected the request",
        status_code=422,
        details={"response": "unknown preset, server says secret"},
        error_code=ErrorCode.DOCLING_REJECTED,
    )
    converter = Pipelines(
        vlm=refused, standard=load_json("docling/real_pdf_two_pages.json")
    )
    service, written = _service(tmp_path, converter, "vlm_assisted", vlm_enabled=True)

    with capture_logs() as records:
        _run(service, written)

    [record] = [r for r in records if r["event"] == "vlm_fallback"]
    assert (record["error_code"], record["status_code"]) == ("DOCLING_REJECTED", 422)
    assert "secret" not in str(records)
    assert _fallbacks(service) == _counted("DOCLING_REJECTED")


def test_a_fallback_is_counted_although_the_standard_run_fails_too(tmp_path: Path):
    first, second = (
        APIError("slow", error_code=ErrorCode.DOCLING_TIMEOUT) for _ in range(2)
    )
    converter = Pipelines(vlm=first, standard=second)
    service, written = _service(tmp_path, converter, "vlm_assisted", vlm_enabled=True)

    with pytest.raises(APIError) as caught:
        _run(service, written)

    assert caught.value.__context__ is None
    assert _fallbacks(service) == _counted("DOCLING_TIMEOUT")
