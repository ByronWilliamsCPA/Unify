"""Takes one job from the stored upstream artifacts to a stored ``DoclingDOM.json``.

The output is written once, after everything else has succeeded. A failed attempt
therefore never replaces a DOM that an earlier attempt produced.
"""

from __future__ import annotations

import json
import time
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from contextvars import copy_context
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import PurePosixPath
from threading import Event
from typing import TYPE_CHECKING, Final, NoReturn, cast

import pydantic

from foundry_unify.adapters.storage import ArtifactPath, Stage
from foundry_unify.contracts.document import DocumentMetadata
from foundry_unify.contracts.output import (
    DocumentQuality,
    PageStatus,
    ProcessingTier,
    ProcessingWarning,
    SourceInfo,
    WarningCode,
)
from foundry_unify.contracts.values import text_or_none
from foundry_unify.core.errors import ErrorCode, policy_for
from foundry_unify.core.exceptions import (
    AuthorizationError,
    ConversionTaskError,
    ProjectBaseError,
    ResourceNotFoundError,
    ValidationError,
)
from foundry_unify.jobs import JobRegistry, JobState, JobStatus, ProcessingOutcome
from foundry_unify.metrics import Metrics
from foundry_unify.processing.audio_normalizer import (
    normalize_audio,
    parse_transcript,
)
from foundry_unify.processing.docling_parser import merge_documents, parse_conversion
from foundry_unify.processing.dom_assembler import (
    DocumentContext,
    assemble_audio,
    assemble_document,
    assemble_halted,
)
from foundry_unify.processing.layout import analyse_layout
from foundry_unify.processing.upstream_marks import read_marks
from foundry_unify.processing.vlm_choice import (
    combine,
    reason_to_compare,
    vlm_stands_in,
)
from foundry_unify.routing.docling_options import (
    is_right_to_left,
    map_routing_params,
)
from foundry_unify.routing.page_ranges import (
    convert_in_ranges,
    in_page_ranges,
    is_pdf,
)
from foundry_unify.routing.source_planner import StageListing, plan_conversion
from foundry_unify.routing.tier_router import (
    keep_vlm,
    partly_standard,
    select_tier,
    use_vlm,
    vlm_failed,
)
from foundry_unify.utils.logging import get_logger

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from foundry_unify.adapters.storage import ArtifactStore
    from foundry_unify.contracts.docling import ConvertResponse
    from foundry_unify.contracts.output import DoclingDOM
    from foundry_unify.core.config import Environment, Settings
    from foundry_unify.jobs import ProcessingJob
    from foundry_unify.processing.parsed import ParsedDocument
    from foundry_unify.routing.conversion import (
        ConversionOptions,
        ConversionPlan,
        ConversionUnit,
        DocumentConverter,
    )

logger = get_logger(__name__)

_METADATA_NAMES: Final = ("DocumentMetadata.json", "metadata.json")
_TRANSCRIPT_NAME: Final = "TranscriptMetadata.json"
_OUTPUT_NAME: Final = "DoclingDOM.json"
# Failures of a VLM run that the standard pipeline may well not have, besides a
# ConversionTaskError. An unreachable docling-serve is not one of them.
_VLM_FAILURES: Final = frozenset(
    {
        ErrorCode.ARTIFACT_TOO_LARGE,
        ErrorCode.CONVERSION_FAILED,
        ErrorCode.DOCLING_BAD_RESPONSE,
        ErrorCode.DOCLING_REJECTED,
        ErrorCode.DOCLING_TIMEOUT,
    }
)


def _utc_now() -> datetime:
    """Read the wall clock, with its time zone."""
    return datetime.now(UTC)


class DocumentService:
    """Processes documents and reports on them. Safe to share between threads.

    Args:
        store (ArtifactStore): Where upstream artifacts and results live.
        converter (DocumentConverter): Converts document files.
        settings (Settings): Service settings.
        clock (Callable[[], datetime]): Current time, timezone aware.
    """

    def __init__(
        self,
        store: ArtifactStore,
        converter: DocumentConverter,
        settings: Settings,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._store = store
        self._converter = converter
        self._settings = settings
        self._clock = clock
        self._jobs = JobRegistry(settings.max_concurrent_documents)
        self.metrics = Metrics()

    def process(self, job: ProcessingJob) -> ProcessingOutcome:
        """Build a document's DoclingDOM and write it. Blocks until done.

        Args:
            job (ProcessingJob): What to process.

        Returns:
            ProcessingOutcome: Where the DOM is and how complete it is.

        Raises:
            ProjectBaseError: The job was refused or failed. It is one of the
                exceptions of :mod:`foundry_unify.core.exceptions`, each with an
                ``ErrorCode``.
        """
        admitted = False
        try:
            self._require_allowed(job.env)
            with self._jobs.track(job):
                admitted = True
                return self._run(job)
        except ProjectBaseError as exc:
            # _run counts its own failures. This counts the requests it never got.
            if not admitted:
                self.metrics.failure(job.source_track, policy_for(exc.error_code)[0])
            raise

    def status(self, env: Environment, trace_id: str) -> JobStatus | None:
        """Report what is known about a trace.

        Args:
            env (Environment): Pipeline environment.
            trace_id (str): Pipeline trace.

        Returns:
            JobStatus | None: None when this process has no record of the trace and
                no DOM is stored for it.
        """
        self._require_allowed(env)
        output = ArtifactPath(env, trace_id, Stage.DOCLING_DOM, _OUTPUT_NAME)
        if self._jobs.is_running(env, trace_id):
            return JobStatus(JobState.PROCESSING)
        failure = self._jobs.last_failure(env, trace_id)
        stored = self._store.uri(output) if self._store.exists(output) else None
        if failure is not None:
            return JobStatus(JobState.FAILED, output_path=stored, error_code=failure)
        if stored is None:
            return None
        return JobStatus(JobState.COMPLETED, output_path=stored)

    def check_storage(self) -> None:
        """Raise if storage cannot be used."""
        self._store.check()

    def check_converter(self) -> None:
        """Raise if the converter is not ready."""
        self._converter.check()

    def _require_allowed(self, env: Environment) -> None:
        """Refuse environments this deployment does not serve."""
        # #CRITICAL: security: env comes from the request and selects the bucket.
        # #VERIFY: refuse it before any storage call.
        if env not in self._settings.allowed_environments:
            msg = "This deployment does not serve the requested environment"
            raise AuthorizationError(msg, error_code=ErrorCode.ENVIRONMENT_NOT_ALLOWED)

    def _run(self, job: ProcessingJob) -> ProcessingOutcome:
        """Build and write the DOM, with one log line before and one after."""
        log = logger.bind(
            env=job.env,
            trace_id=job.trace_id,
            document_id=job.document_id,
            source_track=job.source_track,
        )
        log.info("processing_started")
        started = time.monotonic()
        try:
            build = (
                self._build_audio
                if job.source_track == "audio"
                else self._build_document
            )
            with self.metrics.stage(job.source_track, "build"):
                dom = build(job)
            output = ArtifactPath(
                job.env, job.trace_id, Stage.DOCLING_DOM, _OUTPUT_NAME
            )
            with self.metrics.stage(job.source_track, "write"):
                uri = self._store.write_json(output, dom.model_dump_json().encode())
        except Exception as exc:
            code = exc.error_code if isinstance(exc, ProjectBaseError) else None
            error_code = policy_for(code)[0]
            self.metrics.failure(job.source_track, error_code)
            log.warning(
                "processing_failed",
                error_code=error_code.value,
                duration_ms=_elapsed_ms(started),
            )
            raise
        self.metrics.document(dom)
        log.info(
            "processing_finished",
            status=dom.processing_status.value,
            tier=dom.metadata.processing_tier.value,
            pages=len(dom.pages),
            failed_pages=sum(page.status is PageStatus.FAILED for page in dom.pages),
            elements=sum(len(page.elements) for page in dom.pages),
            warnings=len(dom.warnings),
            duration_ms=_elapsed_ms(started),
        )
        return ProcessingOutcome(
            output_path=uri,
            processing_tier=dom.metadata.processing_tier,
            processing_status=dom.processing_status,
        )

    def _build_audio(self, job: ProcessingJob) -> DoclingDOM:
        """Turn the transcript into a DOM, without any conversion."""
        path = ArtifactPath(job.env, job.trace_id, Stage.TRANSCRIBED, _TRANSCRIPT_NAME)
        payload = self._read_json(path)
        try:
            transcript = parse_transcript(payload)
        except pydantic.ValidationError as exc:
            # pydantic quotes its input, which is upstream content: no chaining.
            raise _contract_violation(_TRANSCRIPT_NAME, exc) from None
        _check_identity(
            job, trace_id=transcript.trace_id, document_id=transcript.document_id
        )
        normalized = normalize_audio(
            transcript, snr_warning_db=self._settings.audio_snr_warning_db
        )
        context = DocumentContext(
            document_id=job.document_id,
            trace_id=job.trace_id,
            created_at=self._clock(),
            source=_recording_source(transcript.source_file, self._store.uri(path)),
            quality=DocumentQuality(audio_snr_db=transcript.audio_quality.snr_db),
        )
        return assemble_audio(normalized.page, context, normalized.warnings)

    def _build_document(self, job: ProcessingJob) -> DoclingDOM:
        """Turn Prepare-Doc's output into a DOM."""
        preprocessed = self._list_stage(job, Stage.PREPROCESSED)
        metadata = self._read_metadata(job, preprocessed)
        # document_id is not checked here: see _document_id_warnings.
        _check_identity(
            job, trace_id=metadata.trace_id, source_track=metadata.source_track
        )
        context = DocumentContext(
            document_id=job.document_id,
            trace_id=job.trace_id,
            created_at=self._clock(),
            source=SourceInfo(
                file_name=text_or_none(metadata.file_name),
                mime_type=text_or_none(metadata.source_mime),
            ),
            quality=DocumentQuality(
                pre_ocr_risk=metadata.pre_ocr_risk,
                degradation_score=metadata.degradation_score,
                structural_complexity_score=metadata.structural_complexity_score,
                text_layer_quality=metadata.text_layer_quality,
            ),
        )
        if metadata.is_halted:
            halted = replace(
                context,
                requested_tier=select_tier(metadata).requested,
                halt_reason=text_or_none(metadata.failure_reason),
            )
            return assemble_halted(
                halted, _document_id_warnings(job, metadata.document_id)
            )
        return self._convert_document(job, metadata, preprocessed, context)

    def _convert_document(
        self,
        job: ProcessingJob,
        metadata: DocumentMetadata,
        preprocessed: StageListing,
        context: DocumentContext,
    ) -> DoclingDOM:
        """Plan, convert and assemble a document that was not halted."""
        options, option_warnings = map_routing_params(
            metadata.docling_params, unreadable=metadata.routing_unreadable
        )
        originals = self._list_stage(job, Stage.SOURCE)
        plan = plan_conversion(metadata, originals, preprocessed, options)
        plan = in_page_ranges(
            plan, metadata.page_total, self._settings.docling_page_range_size
        )
        with self.metrics.stage("document", "convert"):
            parsed, plan = self._run_plan(plan, metadata)
        first = plan.units[0]
        source = first.source if first.page_number is None else preprocessed.directory
        context = replace(
            context,
            requested_tier=plan.requested_tier,
            tier=plan.tier,
            ocr_applied=plan.ocr_applied,
            source=context.source.model_copy(update={"uri": self._store.uri(source)}),
            # Units of one plan differ in their files, never in their options. Only
            # the first can be a PDF that is converted in page ranges.
            engine_options=_engine_options(first),
        )
        layout_warnings = analyse_layout(
            parsed.pages,
            right_to_left=is_right_to_left(metadata.docling_params),
            marks=read_marks(metadata.pages),
        )
        warnings = _document_id_warnings(job, metadata.document_id)
        return assemble_document(
            parsed,
            context,
            [*warnings, *option_warnings, *plan.warnings, *layout_warnings],
        )

    def _run_plan(
        self, plan: ConversionPlan, metadata: DocumentMetadata
    ) -> tuple[ParsedDocument, ConversionPlan]:
        """Convert with the VLM pipeline where asked and possible, else standard.

        Args:
            plan (ConversionPlan): What the standard tier would do.
            metadata (DocumentMetadata): Prepare-Doc's description of the document.

        Returns:
            tuple[ParsedDocument, ConversionPlan]: The pages, and the plan that
                produced them.
        """
        if self._settings.vlm_enabled and plan.requested_tier is not (
            ProcessingTier.STANDARD
        ):
            vlm = use_vlm(plan, self._settings.vlm_preset)
            if vlm.tier is ProcessingTier.VLM_ASSISTED:
                return self._run_vlm(vlm, plan, metadata)
            plan = vlm  # The format has no VLM pipeline.
        return _merge(self._convert(plan.units), metadata.page_total), plan

    def _run_vlm(
        self,
        vlm: ConversionPlan,
        standard: ConversionPlan,
        metadata: DocumentMetadata,
    ) -> tuple[ParsedDocument, ConversionPlan]:
        """Run the VLM pipeline; a failed run is replaced by a standard one.

        Args:
            vlm (ConversionPlan): The plan for the VLM pipeline.
            standard (ConversionPlan): The plan for the standard tier.
            metadata (DocumentMetadata): Prepare-Doc's description of the document.

        Returns:
            tuple[ParsedDocument, ConversionPlan]: The pages, and the plan that
                produced them.

        Raises:
            ProjectBaseError: A failure that the standard pipeline would share.
        """
        try:
            parsed = _merge(self._convert(vlm.units), metadata.page_total)
        except ProjectBaseError as exc:
            failed_task = isinstance(exc, ConversionTaskError)
            # Storage refuses a source over the limit before any pipeline sees it.
            refused_source = exc.error_code is ErrorCode.ARTIFACT_TOO_LARGE and (
                isinstance(exc, ValidationError)
            )
            if refused_source or (
                not failed_task and exc.error_code not in _VLM_FAILURES
            ):
                raise
            code = policy_for(exc.error_code)[0]
            self.metrics.vlm_fallback(code)
            # details may also hold the server's response text, which is not logged.
            logger.warning(
                "vlm_fallback",
                requested=standard.requested_tier.value,
                error_code=code.value,
                status_code=exc.details.get("status_code"),
            )
        else:
            return self._complete_vlm(parsed, vlm, standard, metadata)
        # Outside the handler, so a failure of this run is not chained to the VLM one.
        plan = vlm_failed(standard)
        return _merge(self._convert(plan.units), metadata.page_total), plan

    def _complete_vlm(
        self,
        parsed: ParsedDocument,
        vlm: ConversionPlan,
        standard: ConversionPlan,
        metadata: DocumentMetadata,
    ) -> tuple[ParsedDocument, ConversionPlan]:
        """Try the standard pipeline too if the VLM result leaves something out.

        :mod:`foundry_unify.processing.vlm_choice` states when that is and which
        pages of the two results are used.

        Args:
            parsed (ParsedDocument): What the VLM pipeline returned.
            vlm (ConversionPlan): The plan that produced it.
            standard (ConversionPlan): The plan for the standard tier.
            metadata (DocumentMetadata): Prepare-Doc's description of the document.

        Returns:
            tuple[ParsedDocument, ConversionPlan]: The pages to use, and the plan that
                produced them. Pages that another plan produced carry their own
                options.

        Raises:
            ProjectBaseError: One of the standard run, when the VLM result cannot
                stand in for it.
        """
        marks = read_marks(metadata.pages)
        reason = reason_to_compare(parsed, marks)
        if reason is None:
            return parsed, vlm
        self.metrics.vlm_fallback(reason)
        logger.warning(
            "vlm_fallback", requested=standard.requested_tier.value, reason=reason
        )
        try:
            other = _merge(self._convert(standard.units), metadata.page_total)
        except ProjectBaseError as exc:
            if not vlm_stands_in(parsed, exc):
                raise
            return parsed, keep_vlm(vlm)
        combined, taken = combine(parsed, other, marks)
        if not taken:
            return parsed, vlm
        options = _engine_options(standard.units[0])
        from_vlm = False
        for page in combined.pages:
            if page.page_number in taken:
                page.engine_options = options
            elif page.status is PageStatus.OK:
                from_vlm = True
        if from_vlm:
            return combined, partly_standard(vlm, taken)
        message = (
            "The standard pipeline read more of the document than the VLM pipeline; "
            "the standard tier ran."
        )
        return combined, vlm_failed(standard, message)

    def _list_stage(self, job: ProcessingJob, stage: Stage) -> StageListing:
        """List what is stored for one stage of the job's trace."""
        directory = ArtifactPath(job.env, job.trace_id, stage)
        return StageListing(
            directory, self._store.list_names(directory), job.document_id
        )

    def _read_metadata(
        self, job: ProcessingJob, preprocessed: StageListing
    ) -> DocumentMetadata:
        """Find Prepare-Doc's metadata under any of its names and read it."""
        found = next(
            (
                name
                for prefix in ("", f"{job.document_id}/")
                for file_name in _METADATA_NAMES
                if (name := f"{prefix}{file_name}") in preprocessed.names
            ),
            None,
        )
        if found is None:
            msg = "DocumentMetadata.json was not found"
            raise ResourceNotFoundError(msg, error_code=ErrorCode.ARTIFACT_NOT_FOUND)
        payload = self._read_json(preprocessed.directory.child(found))
        try:
            return DocumentMetadata.model_validate(payload)
        except pydantic.ValidationError as exc:
            # pydantic quotes its input, which is upstream content: no chaining.
            raise _contract_violation(_METADATA_NAMES[0], exc) from None

    def _read_json(self, path: ArtifactPath) -> object:
        """Read an upstream JSON file, refusing anything that is not JSON."""
        content = self._store.read(path, max_bytes=self._settings.max_metadata_bytes)
        # #CRITICAL: data-integrity: another service wrote this file; it may be cut
        # off, hold NaN, or be nested deeply enough to exhaust the stack.
        # #VERIFY: every way json.loads can fail becomes INVALID_METADATA.
        try:
            return cast("object", json.loads(content, parse_constant=_reject_constant))
        except (ValueError, RecursionError) as exc:
            msg = f"{PurePosixPath(path.name).name} is not valid JSON"
            # The decoder keeps the whole input on its error: no chaining.
            raise ValidationError(
                msg,
                details={"reason": type(exc).__name__},
                error_code=ErrorCode.INVALID_METADATA,
            ) from None

    def _convert(self, units: Sequence[ConversionUnit]) -> list[ParsedDocument]:
        """Convert every unit, several at a time.

        The first exception stops the job: units not yet started are dropped, the
        running ones are waited for, and the exception is raised.

        Args:
            units (Sequence[ConversionUnit]): Files to convert, at least one.

        Returns:
            list[ParsedDocument]: One result per unit, in the order of the units.
        """
        workers = min(self._settings.max_parallel_pages, len(units))
        stop = Event()
        pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="convert")
        try:
            # Each thread gets its own copy of the context, which carries the
            # correlation id into its log lines.
            futures = [
                pool.submit(copy_context().run, self._convert_unit, unit, stop)
                for unit in units
            ]
            finished, _ = wait(futures, return_when=FIRST_EXCEPTION)
            # result() raises what the unit raised. Only finished units are asked at
            # first, so a failure is not held back behind a slow earlier unit.
            for future in futures:
                if future in finished:
                    future.result()
            return [future.result() for future in futures]
        finally:
            # A file converted in page ranges would otherwise go on to its end.
            stop.set()
            pool.shutdown(cancel_futures=True)

    def _convert_unit(self, unit: ConversionUnit, stop: Event) -> ParsedDocument:
        """Read, convert and parse one file."""
        # Read here, so that only the files being converted are held in memory.
        content = self._store.read(
            unit.source, max_bytes=self._settings.max_source_bytes
        )
        name = PurePosixPath(unit.source.name).name

        def convert(options: ConversionOptions) -> ConvertResponse:
            return self._converter.convert(name, content, options)

        if unit.page_ranges and is_pdf(content):
            response = convert_in_ranges(
                convert,
                unit,
                max_bytes=self._settings.max_docling_response_bytes,
                stop=stop,
            )
        else:
            response = convert(unit.options)
        return parse_conversion(response, page_number=unit.page_number)


def _contract_violation(name: str, exc: pydantic.ValidationError) -> ValidationError:
    """Describe a file that does not match its contract, naming fields only.

    Args:
        name (str): Name of the file in the contract.
        exc (pydantic.ValidationError): What the model rejected.

    Returns:
        ValidationError: The failure to raise, with no upstream content in it.
    """
    fields = {str(error["loc"][0]) for error in exc.errors() if error["loc"]}
    return ValidationError(
        f"{name} does not match the contract",
        details={"fields": sorted(fields)},
        error_code=ErrorCode.INVALID_METADATA,
    )


def _check_identity(
    job: ProcessingJob,
    *,
    trace_id: str | None,
    document_id: str | None = None,
    source_track: str | None = None,
) -> None:
    """Refuse upstream data that describes something other than the request.

    Args:
        job (ProcessingJob): The request.
        trace_id (str | None): Trace named by the upstream file, if any.
        document_id (str | None): Document named by the upstream file, if any.
        source_track (str | None): Track named by the upstream file, if any.

    Raises:
        ValidationError: If a value that is present differs from the request.
    """
    pairs = {
        "trace_id": (trace_id, job.trace_id),
        "document_id": (document_id, job.document_id),
        "source_track": (source_track, job.source_track),
    }
    wrong = [name for name, (found, asked) in pairs.items() if found and found != asked]
    if wrong:
        msg = f"The stored metadata differs from the request in: {', '.join(wrong)}"
        raise ValidationError(msg, error_code=ErrorCode.IDENTITY_MISMATCH)


def _document_id_warnings(job: ProcessingJob, found: str) -> list[ProcessingWarning]:
    """Note that Prepare-Doc named the document differently than the request did.

    Prepare-Doc makes up its own id and does not keep the one Ingest assigned, so a
    difference is normal and no sign of a wrong file: the trace selects the folder.

    Args:
        job (ProcessingJob): The request.
        found (str): ``document_id`` of the metadata.

    Returns:
        list[ProcessingWarning]: One warning when the ids differ, otherwise none.
    """
    if not found or found == job.document_id:
        return []
    # The stored id is upstream text, so it is not repeated.
    return [
        ProcessingWarning(
            code=WarningCode.DOCUMENT_ID_MISMATCH,
            message="The metadata names another document_id; the request's id is used.",
        )
    ]


def _recording_source(source_file: str | None, transcript_uri: str) -> SourceInfo:
    """Say where the content of a transcript came from.

    Args:
        source_file (str | None): The recording, as Prepare-Audio names it.
        transcript_uri (str): Where the transcript is stored.

    Returns:
        SourceInfo: The recording, when ``source_file`` names a storage object.
            Otherwise the transcript, with ``source_file`` as the file name.
    """
    # #CRITICAL: security: source_file is upstream text, and consumers may open uri.
    # #VERIFY: only a gs:// object is promoted to uri.
    if source_file is not None and source_file.startswith("gs://"):
        _, _, key = source_file.removeprefix("gs://").partition("/")
        if name := key.rsplit("/", 1)[-1]:
            return SourceInfo(file_name=name, uri=source_file)
    return SourceInfo(file_name=source_file, uri=transcript_uri)


def _merge(parts: Sequence[ParsedDocument], page_total: int | None) -> ParsedDocument:
    """Combine the conversions and make sure something came of them.

    Args:
        parts (Sequence[ParsedDocument]): One result per converted file.
        page_total (int | None): Number of pages the producer reported.

    Returns:
        ParsedDocument: The document, with at least one usable page.

    Raises:
        ValidationError: If no page could be converted.
    """
    # Word and similar formats have no pages in docling's output. Holding them to the
    # producer's page count would report pages as lost that never existed.
    paginated = any(page.width is not None for part in parts for page in part.pages)
    parsed = merge_documents(parts, page_total=page_total if paginated else None)
    if all(page.status is PageStatus.FAILED for page in parsed.pages):
        msg = "No page of the document could be converted"
        raise ValidationError(
            msg,
            details={"files": len(parts), "pages": len(parsed.pages)},
            error_code=ErrorCode.CONVERSION_FAILED,
        )
    return parsed


def _engine_options(unit: ConversionUnit) -> dict[str, str | list[str]]:
    """Record the options under the names docling-serve gives them.

    ``page_range_size`` is Unify's own: the size of the ranges planned for the file,
    with one ``page_range`` per request. A file named ``.pdf`` that is not a PDF is
    sent whole all the same.

    Args:
        unit (ConversionUnit): A planned conversion.

    Returns:
        dict[str, str | list[str]]: The options as text, for audit and replay.
    """
    options = unit.options
    flags = {
        "do_ocr": options.do_ocr,
        "force_ocr": options.force_ocr,
        "do_table_structure": options.do_table_structure,
        "do_code_enrichment": options.do_code_enrichment,
        "do_formula_enrichment": options.do_formula_enrichment,
    }
    recorded: dict[str, str | list[str]] = {
        name: "true" if on else "false" for name, on in flags.items()
    }
    recorded |= {"ocr_preset": options.ocr_preset, "table_mode": options.table_mode}
    if options.pipeline != "standard":
        recorded["pipeline"] = options.pipeline
    if options.vlm_preset:
        recorded["vlm_pipeline_preset"] = options.vlm_preset
    if options.ocr_lang:
        recorded["ocr_lang"] = list(options.ocr_lang)
    if unit.page_ranges:
        recorded["page_range_size"] = str(unit.page_ranges[0][1])
    return recorded


def _reject_constant(name: str) -> NoReturn:
    """Refuse ``NaN`` and ``Infinity``, which Python reads but JSON does not allow.

    Args:
        name (str): The constant found.

    Raises:
        ValueError: Always.
    """
    raise ValueError(name)


def _elapsed_ms(started: float) -> int:
    """Measure the time since a ``time.monotonic`` reading."""
    return round((time.monotonic() - started) * 1000)
