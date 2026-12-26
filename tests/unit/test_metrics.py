"""Metrics say what was done and nothing about the documents."""

from __future__ import annotations

import pytest

from foundry_unify.contracts.output import (
    DoclingDOM,
    PageDOM,
    ProcessingWarning,
    WarningCode,
)
from foundry_unify.core.errors import ErrorCode
from foundry_unify.metrics import Metrics
from tests.support.fixtures import FIXTURES


def _dom() -> DoclingDOM:
    path = FIXTURES / "doclingdom" / "doclingdom-1.0.0.json"
    dom = DoclingDOM.model_validate_json(path.read_text(encoding="utf-8"))
    dom.pages = [PageDOM(page_number=1, reading_order_confidence=0.95)]
    dom.warnings = [ProcessingWarning(code=WarningCode.TIER_FALLBACK, message="x")]
    return dom


def _lines(metrics: Metrics) -> list[str]:
    return metrics.render().decode().splitlines()


def test_a_written_dom_is_counted_with_its_pages_and_warnings():
    metrics, dom = Metrics(), _dom()

    metrics.document(dom)

    lines = _lines(metrics)
    assert (
        'unify_documents_total{source_track="document",status="complete",'
        'tier="standard"} 1.0' in lines
    )
    assert 'unify_pages_total{status="ok"} 1.0' in lines
    assert 'unify_warnings_total{code="TIER_FALLBACK"} 1.0' in lines
    assert "unify_reading_order_confidence_count 1.0" in lines
    text = "\n".join(lines)
    assert dom.trace_id not in text
    assert dom.document_id not in text


def test_failures_are_counted_by_code():
    metrics = Metrics()

    metrics.failure("audio", ErrorCode.EMPTY_TRANSCRIPT)

    assert (
        'unify_failures_total{error_code="EMPTY_TRANSCRIPT",source_track="audio"} 1.0'
        in _lines(metrics)
    )


def test_vlm_fallbacks_are_counted_by_reason():
    metrics = Metrics()

    metrics.vlm_fallback(ErrorCode.DOCLING_REJECTED)
    metrics.vlm_fallback("failed_pages")
    metrics.vlm_fallback("failed_pages")

    lines = _lines(metrics)
    assert 'unify_vlm_fallbacks_total{reason="DOCLING_REJECTED"} 1.0' in lines
    assert 'unify_vlm_fallbacks_total{reason="failed_pages"} 2.0' in lines


def test_a_stage_is_timed_even_when_it_raises():
    metrics = Metrics()

    with pytest.raises(RuntimeError), metrics.stage("document", "convert"):
        raise RuntimeError

    assert (
        'unify_stage_seconds_count{source_track="document",stage="convert"} 1.0'
        in _lines(metrics)
    )
