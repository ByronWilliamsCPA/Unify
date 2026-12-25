"""Input contract for the audio track, ``TranscriptMetadata.json``.

The shape follows ``prepare-audio-unify-contract.md``. No released audio-processor
writes this envelope yet, so only the fields with contractual error codes are
enforced, and :func:`foundry_unify.processing.audio_normalizer.parse_transcript` does
that on the raw JSON. Every other field turns into ``None`` or an empty value when it
cannot be used, because a missing extra must not cost a transcript.
"""

from __future__ import annotations

import sys
from itertools import islice
from typing import Annotated, Final, Literal, cast

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from foundry_unify.contracts.values import text_or_none

# #CRITICAL: security: every speaker and docling node becomes several objects, and
# the transcript is upstream input.
# #VERIFY: refuse a transcript far larger than any recording produces.
MAX_SPEAKERS: Final = 1_000
MAX_DOCUMENT_ITEMS: Final = 50_000


def number_or_none(value: object) -> float | None:
    """Keep a number that a float can hold.

    Args:
        value (object): The raw JSON value.

    Returns:
        float | None: The number, or None for booleans, NaN, infinities, integers
            beyond the float range and anything that is not a number.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value if abs(value) <= sys.float_info.max else None


def _object_or_empty(value: object) -> object:
    return cast("object", value) if isinstance(value, dict) else {}


def _speaker_objects(value: object) -> list[object]:
    """Keep the speaker entries that are objects, up to MAX_SPEAKERS.

    The list only names speakers, so the rest of an oversized one is dropped rather
    than costing the transcript.

    Args:
        value (object): The raw JSON value.

    Returns:
        list[object]: The first entries that are objects, or an empty list.
    """
    if not isinstance(value, list):
        return []
    entries = cast("list[object]", value)
    return list(islice(filter(_is_object, entries), MAX_SPEAKERS))


def _is_object(value: object) -> bool:
    """Tell whether a JSON value is an object.

    Args:
        value (object): The raw JSON value.

    Returns:
        bool: True for an object.
    """
    return isinstance(value, dict)


def _within_item_limit(value: object) -> object:
    """Refuse a DoclingDocument with more items than a recording can produce.

    Args:
        value (object): The raw JSON value.

    Returns:
        object: The value, unchanged.

    Raises:
        ValueError: If its lists hold more than MAX_DOCUMENT_ITEMS entries together.
    """
    if isinstance(value, dict):
        fields = cast("dict[str, object]", value)
        total = sum(
            len(cast("list[object]", entries))
            for entries in fields.values()
            if isinstance(entries, list)
        )
        if total > MAX_DOCUMENT_ITEMS:
            msg = f"more than {MAX_DOCUMENT_ITEMS} items"
            raise ValueError(msg)
    return cast("object", value)


def _summary_text(value: object) -> str | None:
    """Read a summary given as a string or as Deepgram's summary object.

    Args:
        value (object): The raw JSON value.

    Returns:
        str | None: The summary, or None when there is none.
    """
    if not isinstance(value, dict):
        return text_or_none(value)
    fields = cast("dict[str, object]", value)
    return text_or_none(fields.get("text")) or text_or_none(fields.get("short"))


OptionalText = Annotated[str | None, BeforeValidator(text_or_none)]
OptionalNumber = Annotated[float | None, BeforeValidator(number_or_none)]
OptionalSummary = Annotated[str | None, BeforeValidator(_summary_text)]


class AudioInputModel(BaseModel):
    """Base for audio input models: unknown fields are ignored."""

    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)


class AudioProperties(AudioInputModel):
    """Container level facts about the recording."""

    duration_seconds: OptionalNumber = None


class AudioQuality(AudioInputModel):
    """Signal quality measured by Prepare-Audio."""

    snr_db: OptionalNumber = None


class DeepgramMetadata(AudioInputModel):
    """Transcription engine details."""

    model: OptionalText = None


class Transcription(AudioInputModel):
    """Transcript text. ``full_text`` is contractually required."""

    full_text: Annotated[str, BeforeValidator(text_or_none)]
    summary: OptionalSummary = None


class Speaker(AudioInputModel):
    """A diarized speaker. Producers have used both int and string ids."""

    id: object = None
    label: OptionalText = None


class TranscriptMetadata(AudioInputModel):
    """The audio track envelope."""

    source_track: Literal["audio"]
    document_id: OptionalText = None
    trace_id: OptionalText = None
    source_file: OptionalText = None
    audio_properties: Annotated[AudioProperties, BeforeValidator(_object_or_empty)] = (
        Field(default_factory=AudioProperties)
    )
    audio_quality: Annotated[AudioQuality, BeforeValidator(_object_or_empty)] = Field(
        default_factory=AudioQuality
    )
    deepgram_metadata: Annotated[
        DeepgramMetadata, BeforeValidator(_object_or_empty)
    ] = Field(default_factory=DeepgramMetadata)
    transcription: Transcription
    speakers: Annotated[list[Speaker], BeforeValidator(_speaker_objects)] = Field(
        default_factory=list
    )
    summary: OptionalSummary = None
    docling_document: Annotated[dict[str, object], BeforeValidator(_within_item_limit)]
