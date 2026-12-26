"""Counts and timings of the work done, for Prometheus.

No label ever holds a trace id, document id or file name: every value comes from a
fixed set, so the number of series stays small and nothing about a document leaks.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from typing import TYPE_CHECKING, Final

from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest

if TYPE_CHECKING:
    from collections.abc import Generator
    from typing import Literal

    from foundry_unify.contracts.output import DoclingDOM, SourceTrack
    from foundry_unify.core.errors import ErrorCode

_SECONDS: Final = (0.1, 0.5, 1, 2, 5, 10, 30, 60, 120, 300, 600, 1800)
_SCORES: Final = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)


class Metrics:
    """The metrics of one service, in a registry of their own."""

    def __init__(self) -> None:
        self._registry = CollectorRegistry()
        self._documents = Counter(
            "unify_documents",
            "DoclingDOM files written",
            ["source_track", "tier", "status"],
            registry=self._registry,
        )
        self._failures = Counter(
            "unify_failures",
            "Requests that wrote nothing",
            ["source_track", "error_code"],
            registry=self._registry,
        )
        self._vlm_fallbacks = Counter(
            "unify_vlm_fallbacks",
            "VLM runs after which the standard pipeline was tried",
            ["reason"],
            registry=self._registry,
        )
        self._pages = Counter(
            "unify_pages", "Pages written", ["status"], registry=self._registry
        )
        self._warnings = Counter(
            "unify_warnings", "Warnings written", ["code"], registry=self._registry
        )
        self._seconds = Histogram(
            "unify_stage_seconds",
            "Time spent in each stage of processing",
            ["source_track", "stage"],
            buckets=_SECONDS,
            registry=self._registry,
        )
        self._confidence = Histogram(
            "unify_reading_order_confidence",
            "Reading order confidence of pages that have one",
            buckets=_SCORES,
            registry=self._registry,
        )

    @contextmanager
    def stage(self, source_track: SourceTrack, stage: str) -> Generator[None]:
        """Time a stage, whether it succeeds or not.

        Args:
            source_track (SourceTrack): Track of the document.
            stage (str): A fixed stage name.

        Yields:
            None: Run the stage.
        """
        started = time.perf_counter()
        try:
            yield
        finally:
            self._seconds.labels(source_track, stage).observe(
                time.perf_counter() - started
            )

    def document(self, dom: DoclingDOM) -> None:
        """Count a written DOM with its pages and warnings.

        Args:
            dom (DoclingDOM): What was written.
        """
        self._documents.labels(
            dom.source_track,
            dom.metadata.processing_tier.value,
            dom.processing_status.value,
        ).inc()
        for page in dom.pages:
            self._pages.labels(page.status.value).inc()
            if page.reading_order_confidence is not None:
                self._confidence.observe(page.reading_order_confidence)
        for warning in dom.warnings:
            self._warnings.labels(warning.code.value).inc()

    def failure(self, source_track: SourceTrack, code: ErrorCode) -> None:
        """Count a request that wrote nothing.

        Args:
            source_track (SourceTrack): Track of the document.
            code (ErrorCode): Why it failed.
        """
        self._failures.labels(source_track, code.value).inc()

    def vlm_fallback(
        self, reason: ErrorCode | Literal["failed_pages", "textless_pages"]
    ) -> None:
        """Count a VLM run that was not good enough to stand on its own.

        Args:
            reason (ErrorCode | Literal["failed_pages", "textless_pages"]): The error
                of the run, or what its result lacked: a lost page, or readable text
                on at least half of the pages.
        """
        self._vlm_fallbacks.labels(str(reason)).inc()

    def render(self) -> bytes:
        """Render every metric in the Prometheus text format.

        Returns:
            bytes: The exposition.
        """
        return generate_latest(self._registry)
