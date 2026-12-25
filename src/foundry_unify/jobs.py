"""Tracks which documents this process is working on.

The registry lives in memory. After a restart, or on another replica, only finished
work is visible, through the presence of ``DoclingDOM.json`` in storage. That is
enough for the single-replica deployment the spec describes; a second replica would
need a shared store here.
"""

from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from threading import Lock
from typing import TYPE_CHECKING

from foundry_unify.core.errors import ErrorCode, policy_for
from foundry_unify.core.exceptions import (
    BusinessLogicError,
    ExternalServiceError,
    ProjectBaseError,
)

if TYPE_CHECKING:
    from collections.abc import Generator

    from foundry_unify.contracts.output import (
        ProcessingStatus,
        ProcessingTier,
        SourceTrack,
    )
    from foundry_unify.core.config import Environment

_FAILURE_HISTORY = 1000

JobKey = tuple[str, str]


@dataclass(frozen=True, slots=True)
class ProcessingJob:
    """One request to process a document.

    Attributes:
        env (Environment): Pipeline environment.
        trace_id (str): Pipeline trace.
        document_id (str): Document within the trace.
        source_track (SourceTrack): Which upstream service prepared it.
    """

    env: Environment
    trace_id: str
    document_id: str
    source_track: SourceTrack


@dataclass(frozen=True, slots=True)
class ProcessingOutcome:
    """Result of a finished job.

    Attributes:
        output_path (str): URI of the written DoclingDOM.
        processing_tier (ProcessingTier): Tier that ran.
        processing_status (ProcessingStatus): Whether every page was converted.
    """

    output_path: str
    processing_tier: ProcessingTier
    processing_status: ProcessingStatus


class JobState(StrEnum):
    """Where a trace is in its life."""

    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class JobStatus:
    """What is known about a trace.

    Attributes:
        state (JobState): Current state.
        output_path (str | None): URI of the DoclingDOM, when one exists.
        error_code (ErrorCode | None): Why the last attempt failed.
    """

    state: JobState
    output_path: str | None = None
    error_code: ErrorCode | None = None


class JobRegistry:
    """Admits jobs and remembers the ones in flight or failed. Thread-safe.

    Args:
        max_concurrent (int): Jobs admitted at once; more are refused, not queued, so
            the caller can back off instead of holding a connection open.
    """

    def __init__(self, max_concurrent: int) -> None:
        self._max_concurrent = max_concurrent
        self._running: set[JobKey] = set()
        self._failed: OrderedDict[JobKey, ErrorCode] = OrderedDict()
        self._lock = Lock()

    @contextmanager
    def track(self, job: ProcessingJob) -> Generator[None]:
        """Hold a slot for the duration of a job and record how it ended.

        Args:
            job (ProcessingJob): The job about to run.

        Yields:
            None: Control, while the slot is held.

        Raises:
            BusinessLogicError: If the same trace is already being processed.
            ExternalServiceError: If every slot is taken.
            ProjectBaseError: Whatever the job raised, after its code was recorded.
        """
        key = (job.env, job.trace_id)
        # #CRITICAL: concurrency: two jobs for one trace would race on one output.
        # #VERIFY: check and claim the slot under a single lock.
        with self._lock:
            if key in self._running:
                msg = "This trace is already being processed"
                raise BusinessLogicError(msg, error_code=ErrorCode.ALREADY_PROCESSING)
            if len(self._running) >= self._max_concurrent:
                msg = "All processing slots are in use"
                raise ExternalServiceError(msg, error_code=ErrorCode.SERVICE_BUSY)
            self._running.add(key)
            self._failed.pop(key, None)
        failure: ErrorCode | None = ErrorCode.INTERNAL_ERROR
        try:
            yield
            failure = None
        except ProjectBaseError as exc:
            failure, _ = policy_for(exc.error_code)
            raise
        finally:
            with self._lock:
                self._running.discard(key)
                if failure is not None:
                    self._failed[key] = failure
                    if len(self._failed) > _FAILURE_HISTORY:
                        self._failed.popitem(last=False)

    def is_running(self, env: str, trace_id: str) -> bool:
        """Tell whether a trace is being processed right now.

        Args:
            env (str): Pipeline environment.
            trace_id (str): Pipeline trace.

        Returns:
            bool: True while a job for the trace holds a slot.
        """
        with self._lock:
            return (env, trace_id) in self._running

    def last_failure(self, env: str, trace_id: str) -> ErrorCode | None:
        """Look up why the most recent attempt failed.

        Args:
            env (str): Pipeline environment.
            trace_id (str): Pipeline trace.

        Returns:
            ErrorCode | None: The code, or None if the last attempt did not fail.
        """
        with self._lock:
            return self._failed.get((env, trace_id))
