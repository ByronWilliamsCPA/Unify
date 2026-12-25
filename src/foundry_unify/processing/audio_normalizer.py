"""Turns Prepare-Audio's transcript into a page of the DoclingDOM.

Prepare-Audio groups its document by speaker: everything the first speaker said, then
everything the second one said. Read in that order, a conversation makes no sense. The
normalizer therefore sorts utterances by start time and builds one section per speaker
turn. It never changes what was said, and it never invents a time or a confidence.

The embedded document is walked as plain JSON. ``docling-core`` would reject a document
written by a newer version of itself, and the metadata keys the contract specifies.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from itertools import groupby
from typing import TYPE_CHECKING, Final, cast

from foundry_unify.contracts.audio import (
    TranscriptMetadata,
    number_or_none,
    text_or_none,
)
from foundry_unify.contracts.output import (
    AudioFields,
    ElementType,
    LayoutElement,
    PageDOM,
    ParasiticType,
    ProcessingWarning,
    WarningCode,
)
from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import ValidationError

if TYPE_CHECKING:
    from collections.abc import Iterator

_COLLECTIONS = (
    "texts",
    "tables",
    "pictures",
    "groups",
    "key_value_items",
    "form_items",
)
_HEADING_LABELS = frozenset({"section_header", "title"})
_FURNITURE_LABELS = frozenset({"page_header", "page_footer"})
_ELEMENT_TYPES: Final[dict[str | None, ElementType]] = {
    "title": ElementType.TITLE,
    "section_header": ElementType.SECTION_HEADER,
    "text": ElementType.TEXT,
    "paragraph": ElementType.TEXT,
    "list_item": ElementType.LIST_ITEM,
    "table": ElementType.TABLE,
    "picture": ElementType.PICTURE,
    "formula": ElementType.FORMULA,
    "code": ElementType.CODE,
    "caption": ElementType.CAPTION,
    "footnote": ElementType.FOOTNOTE,
    "page_header": ElementType.PAGE_HEADER,
    "page_footer": ElementType.PAGE_FOOTER,
    "handwritten_text": ElementType.HANDWRITING,
    "form": ElementType.FORM,
    "key_value_region": ElementType.KEY_VALUE,
}

_UNKNOWN_SPEAKER = "unknown"
_SUMMARY_TITLE = "Summary"
_SUMMARY_ENGINE = "deepgram-summarize-v2"

# Larger integers lose digits in JSON readers that store numbers as doubles.
_MAX_EXACT_INT = 2**53 - 1
_MAX_SPEAKER_DIGITS = 9
# Speaker names and the model name are copied onto every element they apply to.
_MAX_NAME_CHARS = 200


@dataclass(frozen=True, slots=True)
class NormalizedAudio:
    """The audio track's share of a DoclingDOM.

    Attributes:
        page (PageDOM): The whole transcript, as page 1.
        warnings (list[ProcessingWarning]): Conditions a consumer may act on.
        envelope (TranscriptMetadata): The transcript the page was built from.
    """

    page: PageDOM
    warnings: list[ProcessingWarning]
    envelope: TranscriptMetadata


@dataclass(frozen=True, slots=True)
class _Node:
    """One item of the source document.

    Attributes:
        pointer (str): JSON pointer to the item, such as ``#/texts/3``.
        collection (str): The document list that holds the item.
        raw (dict[str, object]): The item itself.
        label (str | None): docling's label.
        text (str | None): Text content, or None when there is nothing to read.
    """

    pointer: str
    collection: str
    raw: dict[str, object]
    label: str | None
    text: str | None

    @property
    def is_heading(self) -> bool:
        """Whether docling labels the item as a heading.

        Returns:
            bool: True for section headers and titles.
        """
        return self.label in _HEADING_LABELS

    @property
    def is_furniture(self) -> bool:
        """Whether the item is page furniture rather than content.

        Returns:
            bool: True for the furniture layer and for page headers and footers.
        """
        layer = self.raw.get("content_layer")
        return layer == "furniture" or self.label in _FURNITURE_LABELS

    @property
    def heading_level(self) -> int | None:
        """The level docling gave a heading.

        Returns:
            int | None: The level, or None without a usable one.
        """
        level = self.raw.get("level")
        if not self.is_heading or not isinstance(level, int) or isinstance(level, bool):
            return None
        return level if 0 < level <= _MAX_EXACT_INT else None

    @property
    def element_type(self) -> ElementType:
        """The output type for the item's label.

        Returns:
            ElementType: The matching type, or Text for a label Unify does not know.
        """
        return _ELEMENT_TYPES.get(self.label, ElementType.TEXT)

    def audio(self, name: str) -> object:
        """Look up an audio attribute wherever a producer may have put it.

        docling-core only stores custom metadata under ``audio__`` keys, while the
        contract documents plain names.

        Args:
            name (str): Attribute name from the contract, such as ``start_ms``.

        Returns:
            object: The raw value, or None when the item has no such attribute.
        """
        meta = _mapping(self.raw.get("meta"))
        candidates = (
            meta.get(f"audio__{name}"),
            meta.get(name),
            _mapping(meta.get("audio")).get(name),
            self.raw.get(name),
        )
        return next((value for value in candidates if value is not None), None)


@dataclass(frozen=True, slots=True)
class _Scope:
    """What an item passes on to the items below it.

    Attributes:
        section (int | None): Position of the outermost heading, None outside of one.
        speaker (str | None): Speaker of the section.
        is_summary (bool): Whether the section is the AI summary.
    """

    section: int | None = None
    speaker: str | None = None
    is_summary: bool = False


@dataclass(frozen=True, slots=True)
class _Row:
    """An item that goes into the output, before ordering.

    Attributes:
        node (_Node): The source item.
        text (str): Its text.
        section (int | None): Section the item belongs to.
        speaker (str | None): Who said it; None when it is not speech.
        start_ms (int | None): Start time.
        end_ms (int | None): End time.
    """

    node: _Node
    text: str
    section: int | None
    speaker: str | None
    start_ms: int | None
    end_ms: int | None


@dataclass(frozen=True, slots=True)
class _Draft:
    """An output element that has no position yet.

    Attributes:
        element_type (ElementType): Output type.
        text (str): Text content.
        engine (str): Engine that produced the text.
        audio (AudioFields): Timing and speaker data.
        node (_Node | None): The source item, or None for elements Unify adds.
        heading_level (int | None): Level, for headings.
    """

    element_type: ElementType
    text: str
    engine: str
    audio: AudioFields
    node: _Node | None = None
    heading_level: int | None = None


@dataclass(slots=True)
class _Content:
    """Everything of interest in the source document, in document order.

    Attributes:
        rows (list[_Row]): Utterances and other text.
        summary (list[tuple[_Node, str]]): Items that make up the AI summary, each
            with its text.
        labels (dict[str, str]): Display name per speaker.
        blank_count (int): Items dropped because they had no text.
    """

    rows: list[_Row] = field(default_factory=list)
    summary: list[tuple[_Node, str]] = field(default_factory=list)
    labels: dict[str, str] = field(default_factory=dict)
    blank_count: int = 0

    def add(self, node: _Node, scope: _Scope) -> None:
        """Sort one item into the summary, the rows or neither.

        Args:
            node (_Node): The item.
            scope (_Scope): What applies to the item, inherited or its own.
        """
        if not scope.is_summary and self._is_speaker_heading(node):
            return
        if node.text is None:
            self.blank_count += node.collection != "groups"
        elif scope.is_summary:
            self.summary.append((node, node.text))
        else:
            self.rows.append(_row(node, node.text, scope))

    def _is_speaker_heading(self, node: _Node) -> bool:
        """Learn a speaker's name from a heading, and tell if that is all it holds.

        Args:
            node (_Node): Any item.

        Returns:
            bool: True when the heading can go, since turns get headings of their own.
        """
        speaker = _speaker_id(node.audio("speaker_id"))
        if speaker is None or not node.is_heading:
            return False
        label = _name_or_none(node.audio("speaker_label")) or _name_or_none(node.text)
        if label is None:
            return False
        known = self.labels.setdefault(speaker, label)
        return node.text is None or node.text.strip() == known


def parse_transcript(payload: object) -> TranscriptMetadata:
    """Check a transcript against the contract and read it.

    Args:
        payload (object): Parsed content of ``TranscriptMetadata.json``.

    Returns:
        TranscriptMetadata: The transcript.

    Raises:
        ValidationError: If a required field is missing or unusable. The error code is
            the first violation in contract order; ``details["violations"]`` has all.
    """
    if not isinstance(payload, dict):
        msg = "TranscriptMetadata.json must hold a JSON object"
        raise ValidationError(
            msg,
            details={"violations": [ErrorCode.INVALID_METADATA]},
            error_code=ErrorCode.INVALID_METADATA,
        )
    envelope = cast("dict[str, object]", payload)
    violations = _violations(envelope)
    if violations:
        first, *others = violations
        msg = violations[first]
        if others:
            msg = f"{msg} (also failed: {', '.join(others)})"
        raise ValidationError(
            msg, details={"violations": list(violations)}, error_code=first
        )
    return TranscriptMetadata.model_validate(envelope)


def normalize_audio(
    transcript: TranscriptMetadata, *, snr_warning_db: float
) -> NormalizedAudio:
    """Build the output page for a transcript.

    Args:
        transcript (TranscriptMetadata): A transcript from :func:`parse_transcript`.
        snr_warning_db (float): Warn when the signal-to-noise ratio is below this.

    Returns:
        NormalizedAudio: The page and any warnings.

    Raises:
        ValidationError: If the embedded document has no text besides a summary.
    """
    content = _Content()
    for node, scope in _walk(transcript.docling_document):
        content.add(node, scope)
    if not content.rows:
        msg = "docling_document has no usable text"
        raise ValidationError(
            msg,
            details={
                "violations": [ErrorCode.MISSING_DOCLING_DOM],
                "blank_elements": content.blank_count,
            },
            error_code=ErrorCode.MISSING_DOCLING_DOM,
        )
    rows = _in_spoken_order(content.rows)
    labels = _envelope_labels(transcript) | content.labels
    drafts = [
        *_summary_drafts(content.summary, transcript),
        *_turn_drafts(rows, labels, _engine(transcript)),
    ]
    page = PageDOM(
        page_number=1,
        elements=[_element(number, draft) for number, draft in enumerate(drafts, 1)],
        reading_order_confidence=_reading_order_confidence(rows),
    )
    warnings = [
        *_content_warnings(content),
        *_quality_warnings(transcript.audio_quality.snr_db, snr_warning_db),
    ]
    return NormalizedAudio(page=page, warnings=warnings, envelope=transcript)


def _violations(envelope: dict[str, object]) -> dict[ErrorCode, str]:
    """Check the fields whose absence has an agreed error code.

    A silent recording fails two checks at once. Reporting only the first would send
    the reader looking for a bug in Prepare-Audio's document builder.

    Args:
        envelope (dict[str, object]): The raw transcript.

    Returns:
        dict[ErrorCode, str]: The problem found per code, in the contract's order.
    """
    found: dict[ErrorCode, str] = {}
    if envelope.get("source_track") != "audio":
        found[ErrorCode.MISSING_SOURCE_TRACK] = (
            'source_track is missing or is not "audio"'
        )
    texts = _mapping(envelope.get("docling_document")).get("texts")
    if not isinstance(texts, list) or not texts:
        found[ErrorCode.MISSING_DOCLING_DOM] = (
            "docling_document is missing or has no texts"
        )
    transcription = _mapping(envelope.get("transcription"))
    if text_or_none(transcription.get("full_text")) is None:
        found[ErrorCode.EMPTY_TRANSCRIPT] = (
            "transcription.full_text is missing or empty"
        )
    # #CRITICAL: data-integrity: an id of the wrong type must not read as "absent",
    # because the caller skips its wrong-artifact check for absent ids.
    # #VERIFY: reject it here; the caller compares the ids that are present.
    identifiers = (envelope.get("document_id"), envelope.get("trace_id"))
    if not all(value is None or isinstance(value, str) for value in identifiers):
        found[ErrorCode.INVALID_METADATA] = "document_id and trace_id must be strings"
    return found


def _mapping(value: object) -> dict[str, object]:
    return cast("dict[str, object]", value) if isinstance(value, dict) else {}


def _list(value: object) -> list[object]:
    return cast("list[object]", value) if isinstance(value, list) else []


def _walk(document: dict[str, object]) -> Iterator[tuple[_Node, _Scope]]:
    """Visit every item once, parents before children.

    Items the body does not reach follow at the end, so a broken tree loses no text.

    Args:
        document (dict[str, object]): The embedded DoclingDocument.

    Yields:
        tuple[_Node, _Scope]: An item and what applies to it.
    """
    nodes = [
        _node(f"#/{collection}/{index}", collection, cast("dict[str, object]", item))
        for collection in _COLLECTIONS
        for index, item in enumerate(_list(document.get(collection)))
        if isinstance(item, dict)
    ]
    positions = {node.pointer: position for position, node in enumerate(nodes)}
    roots = [*_children(_mapping(document.get("body")), positions), *range(len(nodes))]
    # #CRITICAL: security: references come from outside, so they can form cycles or
    # chains deeper than the interpreter's stack.
    # #VERIFY: use an explicit stack and visit each item once.
    stack = [(position, _Scope()) for position in reversed(roots)]
    seen: set[int] = set()
    while stack:
        position, parent = stack.pop()
        if position in seen:
            continue
        seen.add(position)
        node = nodes[position]
        children = _children(node.raw, positions)
        opens_section = parent.section is None and node.is_heading and bool(children)
        scope = _Scope(
            section=position if opens_section else parent.section,
            speaker=_speaker_id(node.audio("speaker_id")) or parent.speaker,
            is_summary=parent.is_summary or node.audio("is_summary") is True,
        )
        yield node, scope
        stack.extend((child, scope) for child in reversed(children))


def _node(pointer: str, collection: str, raw: dict[str, object]) -> _Node:
    return _Node(
        pointer=pointer,
        collection=collection,
        raw=raw,
        label=text_or_none(raw.get("label")),
        text=text_or_none(raw.get("text")) or _cell_text(raw),
    )


def _cell_text(raw: dict[str, object]) -> str | None:
    """Read the text of a table or form, which only its cells hold.

    Args:
        raw (dict[str, object]): Any item.

    Returns:
        str | None: One line per cell, or None when the item has no cells with text.
    """
    cells = [
        *_list(_mapping(raw.get("data")).get("table_cells")),
        *_list(_mapping(raw.get("graph")).get("cells")),
    ]
    texts = (text_or_none(_mapping(cell).get("text")) for cell in cells)
    return "\n".join(text for text in texts if text is not None) or None


def _children(raw: dict[str, object], positions: dict[str, int]) -> list[int]:
    references = (
        _mapping(child).get("$ref") or _mapping(child).get("cref")
        for child in _list(raw.get("children"))
    )
    return [
        positions[reference]
        for reference in references
        if isinstance(reference, str) and reference in positions
    ]


def _row(node: _Node, text: str, scope: _Scope) -> _Row:
    start_ms, end_ms = _timing(node)
    is_speech = not node.is_heading and (
        scope.speaker is not None
        or start_ms is not None
        or node.audio("utterance_id") is not None
    )
    return _Row(
        node=node,
        text=text,
        section=scope.section,
        speaker=(scope.speaker or _UNKNOWN_SPEAKER) if is_speech else None,
        start_ms=start_ms,
        end_ms=end_ms,
    )


def _timing(node: _Node) -> tuple[int | None, int | None]:
    """Read an item's time span, leaving out what cannot be true.

    Args:
        node (_Node): The item.

    Returns:
        tuple[int | None, int | None]: Start and end in milliseconds.
    """
    start_ms = _milliseconds(node.audio("start_ms"))
    end_ms = _milliseconds(node.audio("end_ms"))
    # #ASSUME: data-integrity: 0 to 0 means "no timing". Prepare-Audio writes zeros
    # when Deepgram returns none, and no real utterance lasts 0 ms.
    # #VERIFY: drop the rule once Prepare-Audio leaves missing times out.
    if start_ms is None or (start_ms == 0 and not end_ms):
        return None, None
    return start_ms, end_ms if end_ms is not None and end_ms >= start_ms else None


def _milliseconds(value: object) -> int | None:
    number = number_or_none(value)
    if number is None or not 0 <= number <= _MAX_EXACT_INT:
        return None
    return int(number)


def _confidence(node: _Node) -> float | None:
    """Read an utterance's confidence.

    Args:
        node (_Node): The item.

    Returns:
        float | None: The score, or None when it was not measured.
    """
    # #ASSUME: data-integrity: 0 means "not measured". Prepare-Audio writes 0 when
    # Deepgram returns no confidence, and null says so without condemning the text.
    # #VERIFY: drop the rule once Prepare-Audio leaves missing confidences out.
    score = number_or_none(node.audio("confidence"))
    return score if score is not None and 0 < score <= 1 else None


def _name_or_none(value: object) -> str | None:
    """Read a short name, such as a speaker's.

    Args:
        value (object): The raw JSON value.

    Returns:
        str | None: The trimmed name, or None when there is none or it is too long.
    """
    # #CRITICAL: security: a name is repeated on many elements, so an unbounded one
    # turns a small transcript into an artifact too large to hold or store.
    # #VERIFY: ignore anything too long to be a name.
    text = text_or_none(value)
    if text is None:
        return None
    name = text.strip()
    return name if len(name) <= _MAX_NAME_CHARS else None


def _speaker_index(value: object) -> int | None:
    if isinstance(value, str):
        digits = value.strip()
        is_index = digits.isascii() and digits.isdecimal()
        # int() refuses very long strings, and those are no speaker numbers anyway.
        return int(digits) if is_index and len(digits) <= _MAX_SPEAKER_DIGITS else None
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value <= _MAX_EXACT_INT else None


def _speaker_id(value: object) -> str | None:
    """Bring a speaker id into the contract's form, such as ``speaker_0``.

    Args:
        value (object): The raw id: a number in practice, a string in the contract.

    Returns:
        str | None: The id, or None when the value identifies nobody.
    """
    index = _speaker_index(value)
    return _name_or_none(value) if index is None else f"speaker_{index}"


def _default_label(speaker: str) -> str:
    if speaker == _UNKNOWN_SPEAKER:
        return "Unknown Speaker"
    index = _speaker_index(speaker.removeprefix("speaker_"))
    return speaker if index is None else f"Speaker {index + 1}"


def _envelope_labels(transcript: TranscriptMetadata) -> dict[str, str]:
    return {
        identifier: label
        for speaker in transcript.speakers
        if (label := _name_or_none(speaker.label))
        and (identifier := _speaker_id(speaker.id))
    }


def _engine(transcript: TranscriptMetadata) -> str:
    model = _name_or_none(transcript.deepgram_metadata.model) or "deepgram"
    return model if model.startswith("deepgram") else f"deepgram-{model}"


def _in_spoken_order(rows: list[_Row]) -> list[_Row]:
    """Sort by start time, keeping rows without one next to their neighbours.

    Such a row goes after the previous timed row of its section, or before the next
    one. A section without any times goes last, in document order.

    Args:
        rows (list[_Row]): Rows in document order.

    Returns:
        list[_Row]: The rows in the order they were spoken.
    """
    # #CRITICAL: data-integrity: the document lists utterances by speaker, not by time.
    # #VERIFY: never pass document order through; sort by start time.
    keys: list[float | None] = [row.start_ms for row in rows]
    for positions in (range(len(rows)), reversed(range(len(rows)))):
        nearest: dict[int | None, int] = {}
        for position in positions:
            row = rows[position]
            if row.start_ms is not None:
                nearest[row.section] = row.start_ms
            elif keys[position] is None:
                keys[position] = nearest.get(row.section)
    order = sorted(
        range(len(rows)),
        key=lambda position: math.inf if (key := keys[position]) is None else key,
    )
    return [rows[position] for position in order]


def _reading_order_confidence(rows: list[_Row]) -> float | None:
    """Score how much of the order rests on real times.

    Args:
        rows (list[_Row]): All rows.

    Returns:
        float | None: Share of utterances with a start time. A single speaker's
            utterances are listed as spoken, so they score 1.0. None without speech.
    """
    speech = [row for row in rows if row.speaker is not None]
    if not speech:
        return None
    if len({row.speaker for row in speech}) == 1:
        return 1.0
    timed = sum(row.start_ms is not None for row in speech)
    return round(timed / len(speech), 4)


def _summary_drafts(
    items: list[tuple[_Node, str]], transcript: TranscriptMetadata
) -> Iterator[_Draft]:
    """Lay out the AI summary, taken from the document or else from the envelope.

    Args:
        items (list[tuple[_Node, str]]): Summary items found in the document.
        transcript (TranscriptMetadata): The transcript.

    Yields:
        _Draft: A heading, then the summary. Nothing when there is no summary.
    """
    titles = [item for item in items if item[0].is_heading]
    found = [item for item in items if not item[0].is_heading]
    if not found:
        # The contract also allows one section item that is itself the summary.
        own = _SUMMARY_TITLE.casefold()
        found = [item for item in titles if item[1].strip().casefold() != own]
        titles = [item for item in titles if item[1].strip().casefold() == own]
    passages: list[tuple[_Node | None, str]] = list(found)
    envelope_text = transcript.summary or transcript.transcription.summary
    if not passages and envelope_text is not None:
        passages = [(None, envelope_text)]
    if not passages:
        return
    # The summary describes the whole recording, so that is the span it gets.
    duration_ms = _duration_ms(transcript.audio_properties.duration_seconds)
    span = AudioFields(
        start_ms=None if duration_ms is None else 0,
        end_ms=duration_ms,
        is_summary=True,
    )
    for node, text in titles or [(None, _SUMMARY_TITLE)]:
        yield _Draft(
            element_type=ElementType.SECTION_HEADER,
            text=text,
            engine=_SUMMARY_ENGINE,
            audio=span.model_copy(),
            node=node,
            heading_level=1 if node is None else node.heading_level,
        )
    for node, text in passages:
        yield _Draft(
            element_type=(
                ElementType.TEXT
                if node is None or node.is_heading
                else node.element_type
            ),
            text=text,
            engine=_SUMMARY_ENGINE,
            audio=span.model_copy(),
            node=node,
        )


def _duration_ms(seconds: float | None) -> int | None:
    if seconds is None or seconds <= 0:
        return None
    return _milliseconds(seconds * 1000)


def _turn_drafts(
    rows: list[_Row], labels: dict[str, str], engine: str
) -> Iterator[_Draft]:
    """Give every speaker turn a heading, followed by what was said.

    Args:
        rows (list[_Row]): Rows in spoken order.
        labels (dict[str, str]): Display name per speaker.
        engine (str): Engine that produced the transcript.

    Yields:
        _Draft: Headings and their rows, in output order.
    """
    for speaker, run in groupby(rows, key=lambda row: row.speaker):
        turn = list(run)
        label = None
        if speaker is not None:
            label = labels.get(speaker) or _default_label(speaker)
            yield _turn_heading(turn, speaker, label, engine)
        for row in turn:
            yield _row_draft(row, label, engine)


def _turn_heading(turn: list[_Row], speaker: str, label: str, engine: str) -> _Draft:
    starts = (row.start_ms for row in turn if row.start_ms is not None)
    ends = (row.end_ms for row in turn if row.end_ms is not None)
    return _Draft(
        element_type=ElementType.SECTION_HEADER,
        text=label,
        engine=engine,
        audio=AudioFields(
            start_ms=min(starts, default=None),
            end_ms=max(ends, default=None),
            speaker_id=speaker,
            speaker_label=label,
        ),
        heading_level=1,
    )


def _row_draft(row: _Row, label: str | None, engine: str) -> _Draft:
    node = row.node
    return _Draft(
        element_type=node.element_type,
        text=row.text,
        engine=engine,
        audio=AudioFields(
            start_ms=row.start_ms,
            end_ms=row.end_ms,
            speaker_id=row.speaker,
            speaker_label=label,
            confidence=_confidence(node),
            playback_url=text_or_none(node.audio("playback_url")),
            utterance_id=text_or_none(node.audio("utterance_id")),
        ),
        node=node,
        heading_level=node.heading_level,
    )


def _element(number: int, draft: _Draft) -> LayoutElement:
    node = draft.node
    return LayoutElement(
        element_id=f"p1-e{number}",
        element_type=draft.element_type,
        source_label=None if node is None else node.label,
        text=draft.text,
        reading_order=number,
        heading_level=draft.heading_level,
        is_parasitic=node is not None and node.is_furniture,
        parasitic_type=(
            ParasiticType.OTHER if node is not None and node.is_furniture else None
        ),
        ocr_engine_provenance=draft.engine,
        confidence=draft.audio.confidence,
        audio_fields=draft.audio,
        docling_ref=None if node is None else text_or_none(node.raw.get("self_ref")),
    )


def _content_warnings(content: _Content) -> Iterator[ProcessingWarning]:
    """Report what was dropped, guessed at or missing.

    Args:
        content (_Content): What the document held.

    Yields:
        ProcessingWarning: One per kind of problem, with a count.
    """
    if content.blank_count:
        yield ProcessingWarning(
            code=WarningCode.BLANK_ELEMENTS_DROPPED,
            message=f"Items without text that were dropped: {content.blank_count}",
        )
    nodes = [row.node for row in content.rows] + [node for node, _ in content.summary]
    unknown = sum(node.label not in _ELEMENT_TYPES for node in nodes)
    if unknown:
        yield ProcessingWarning(
            code=WarningCode.UNKNOWN_ELEMENT_TYPE,
            message=f"Items with an unknown label that were kept as Text: {unknown}",
        )
    speech = [row for row in content.rows if row.speaker is not None]
    untimed = sum(row.start_ms is None or row.end_ms is None for row in speech)
    if untimed:
        yield ProcessingWarning(
            code=WarningCode.TIMING_MISSING,
            message=f"Utterances lacking a start or end time: {untimed}",
        )


def _quality_warnings(
    snr_db: float | None, threshold_db: float
) -> Iterator[ProcessingWarning]:
    if snr_db is None:
        yield ProcessingWarning(
            code=WarningCode.AUDIO_QUALITY_UNKNOWN,
            message="No usable signal-to-noise ratio, so audio quality is unchecked",
        )
    elif snr_db < threshold_db:
        yield ProcessingWarning(
            code=WarningCode.AUDIO_QUALITY_LOW,
            message=(
                f"Signal-to-noise ratio of {snr_db:.2f} dB is below {threshold_db:g} dB"
            ),
        )
