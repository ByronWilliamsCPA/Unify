"""Behaviour of the audio track: contract checks and transcript normalization."""

from __future__ import annotations

from typing import Any

import pytest

from foundry_unify.contracts.output import (
    ElementType,
    PageDOM,
    ParasiticType,
    WarningCode,
)
from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import ValidationError
from foundry_unify.processing.audio_normalizer import (
    NormalizedAudio,
    normalize_audio,
    parse_transcript,
)
from tests.support.fixtures import load_json

_SNR_WARNING_DB = 10.0


def _fixture(name: str) -> dict[str, Any]:
    return load_json(f"audio/{name}.json")


def _item(text: str = "words", label: str = "paragraph", **meta: object) -> dict:
    """One docling item; keyword arguments become ``audio__`` metadata."""
    item: dict[str, Any] = {"label": label, "text": text}
    if meta:
        item["meta"] = {f"audio__{key}": value for key, value in meta.items()}
    return item


def _said(text: str, start: object, speaker: object = 0, **meta: object) -> dict:
    end = start + 100 if isinstance(start, int) else None
    return _item(text, start_ms=start, end_ms=end, speaker_id=speaker, **meta)


def _payload(*items: object, **overrides: object) -> dict[str, Any]:
    """A minimal envelope around a flat document holding the given texts."""
    payload: dict[str, Any] = {
        "source_track": "audio",
        "audio_quality": {"snr_db": 40},
        "transcription": {"full_text": "words"},
        "docling_document": {"texts": list(items)},
    }
    payload.update(overrides)
    return payload


def _tree(texts: list[dict], body: list[int], children: dict[int, list[int]]) -> dict:
    """A document whose hierarchy is given by indexes into ``texts``."""
    for index, item in enumerate(texts):
        item["self_ref"] = f"#/texts/{index}"
        item["children"] = [{"$ref": f"#/texts/{i}"} for i in children.get(index, [])]
    refs = [{"$ref": f"#/texts/{i}"} for i in body]
    return {"texts": texts, "body": {"children": refs}}


def _normalize(payload: object, threshold: float = _SNR_WARNING_DB) -> NormalizedAudio:
    return normalize_audio(parse_transcript(payload), snr_warning_db=threshold)


def _codes(result: NormalizedAudio) -> list[WarningCode]:
    return [warning.code for warning in result.warnings]


def _texts(page: PageDOM) -> list[str]:
    return [element.text for element in page.elements]


def _element(page: PageDOM, text: str):
    return next(element for element in page.elements if element.text == text)


# Contract checks


@pytest.mark.parametrize("payload", [None, [], "text", 7])
def test_parse_rejects_non_object_as_invalid_metadata(payload):
    with pytest.raises(ValidationError) as caught:
        parse_transcript(payload)

    assert caught.value.error_code == ErrorCode.INVALID_METADATA


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"source_track": None}, ErrorCode.MISSING_SOURCE_TRACK),
        ({"source_track": ""}, ErrorCode.MISSING_SOURCE_TRACK),
        ({"source_track": "document"}, ErrorCode.MISSING_SOURCE_TRACK),
        ({"source_track": ["audio"]}, ErrorCode.MISSING_SOURCE_TRACK),
        ({"docling_document": None}, ErrorCode.MISSING_DOCLING_DOM),
        ({"docling_document": "dom"}, ErrorCode.MISSING_DOCLING_DOM),
        ({"docling_document": {}}, ErrorCode.MISSING_DOCLING_DOM),
        ({"docling_document": {"texts": []}}, ErrorCode.MISSING_DOCLING_DOM),
        ({"docling_document": {"texts": "words"}}, ErrorCode.MISSING_DOCLING_DOM),
        ({"transcription": None}, ErrorCode.EMPTY_TRANSCRIPT),
        ({"transcription": {}}, ErrorCode.EMPTY_TRANSCRIPT),
        ({"transcription": {"full_text": None}}, ErrorCode.EMPTY_TRANSCRIPT),
        ({"transcription": {"full_text": "  \n "}}, ErrorCode.EMPTY_TRANSCRIPT),
        ({"transcription": {"full_text": 3}}, ErrorCode.EMPTY_TRANSCRIPT),
        ({"document_id": 5}, ErrorCode.INVALID_METADATA),
        ({"trace_id": ["a"]}, ErrorCode.INVALID_METADATA),
    ],
)
def test_parse_reports_the_contract_code(overrides, code):
    with pytest.raises(ValidationError) as caught:
        parse_transcript(_payload(_item(), **overrides))

    assert caught.value.error_code == code
    assert caught.value.details["violations"] == [code]


def test_parse_lists_every_violation_with_the_first_in_contract_order():
    payload = _payload(docling_document=None, transcription=None, trace_id=1)
    del payload["source_track"]

    with pytest.raises(ValidationError) as caught:
        parse_transcript(payload)

    expected = [
        ErrorCode.MISSING_SOURCE_TRACK,
        ErrorCode.MISSING_DOCLING_DOM,
        ErrorCode.EMPTY_TRANSCRIPT,
        ErrorCode.INVALID_METADATA,
    ]
    assert caught.value.error_code == expected[0]
    assert caught.value.details["violations"] == expected
    assert all(code in caught.value.message for code in expected[1:])


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("missing_dom", ErrorCode.MISSING_DOCLING_DOM),
        ("empty_transcript", ErrorCode.EMPTY_TRANSCRIPT),
        ("missing_source_track", ErrorCode.MISSING_SOURCE_TRACK),
    ],
)
def test_parse_rejects_the_recorded_failure_cases(name, code):
    with pytest.raises(ValidationError) as caught:
        parse_transcript(_fixture(name))

    assert caught.value.error_code == code


@pytest.mark.parametrize(
    "overrides",
    [
        {"audio_properties": "wav"},
        {"audio_properties": {"duration_seconds": 10**400}},
        {"audio_quality": [1]},
        {"deepgram_metadata": None},
        {"deepgram_metadata": {"model": 2}},
        {"speakers": "two"},
        {"speakers": [1, {"id": {"nested": 1}, "label": 4}]},
        {"summary": 12},
        {"source_file": {"uri": "x"}},
        {"transcription": {"full_text": "words", "summary": [], "words": 10**30}},
        {"unexpected": {"deeply": ["ignored"]}},
    ],
)
def test_unusable_optional_field_does_not_cost_the_transcript(overrides):
    result = _normalize(_payload(_item("kept"), **overrides))

    assert _texts(result.page) == ["kept"]


def test_lone_surrogates_are_replaced_so_the_page_can_be_saved():
    payload = _payload(_said("bad \ud800 text", 5, speaker="who\udfff"))

    page = _normalize(payload).page

    assert "bad \ufffd text" in _texts(page)
    assert page.model_dump_json().encode("utf-8")


# Order, turns and element shape


def test_utterances_are_reordered_into_the_order_they_were_spoken():
    page = _normalize(_fixture("two_speakers")).page

    spoken = [e for e in page.elements if e.docling_ref is not None]
    assert [e.docling_ref for e in spoken] == [
        f"#/texts/{index}" for index in (1, 2, 6, 3, 7, 4)
    ]


def test_every_speaker_turn_gets_a_heading_spanning_the_turn():
    page = _normalize(_fixture("two_speakers")).page

    turns = [
        (e.text, e.audio_fields.start_ms, e.audio_fields.end_ms)
        for e in page.elements
        if e.element_type == ElementType.SECTION_HEADER
        and not e.audio_fields.is_summary
    ]
    assert turns == [
        ("Speaker 1", 240, 5880),
        ("Speaker 2", 6100, 9450),
        ("Speaker 1", 9700, 11020),
        ("Speaker 2", 11300, 15860),
        ("Speaker 1", 16050, 17920),
    ]


def test_elements_are_numbered_on_one_page_without_positions():
    page = _normalize(_fixture("two_speakers")).page

    numbers = range(1, len(page.elements) + 1)
    assert (page.page_number, page.width, page.height) == (1, None, None)
    assert [e.reading_order for e in page.elements] == list(numbers)
    assert [e.element_id for e in page.elements] == [f"p1-e{n}" for n in numbers]
    assert all(e.bbox is None and not e.is_parasitic for e in page.elements)


def test_utterance_carries_its_text_and_audio_fields_unchanged():
    source = _fixture("two_speakers")["docling_document"]["texts"][1]

    page = _normalize(_fixture("two_speakers")).page

    element = _element(page, source["text"])
    fields = element.audio_fields
    assert element.element_type == ElementType.TEXT
    assert element.source_label == "paragraph"
    assert element.confidence == fields.confidence == 0.9871
    assert (fields.start_ms, fields.end_ms) == (240, 3120)
    assert (fields.speaker_id, fields.speaker_label) == ("speaker_0", "Speaker 1")
    assert fields.playback_url == source["meta"]["audio__playback_url"]
    assert fields.utterance_id == source["meta"]["audio__utterance_id"]


def test_producer_field_names_give_the_same_page_as_contract_names():
    native = _normalize(_fixture("producer_native")).page
    contract = _normalize(_fixture("two_speakers")).page

    ignored = {"audio_fields": {"utterance_id"}}
    assert [e.model_dump(exclude=ignored) for e in native.elements] == [
        e.model_dump(exclude=ignored) for e in contract.elements
    ]


def test_untimed_utterance_stays_next_to_its_neighbour_in_the_section():
    texts = [
        _item("Speaker 1", "section_header", speaker_id=0),
        _said("first", None),
        _said("second", 3000),
        _said("third", None),
        _item("Speaker 2", "section_header", speaker_id=1),
        _said("reply", 2000, speaker=1),
        _said("late reply", 4000, speaker=1),
    ]
    document = _tree(texts, [0, 4], {0: [1, 2, 3], 4: [5, 6]})

    page = _normalize(_payload(docling_document=document)).page

    spoken = [e.text for e in page.elements if e.element_type == ElementType.TEXT]
    assert spoken == ["reply", "first", "second", "third", "late reply"]


def test_section_without_any_times_goes_last():
    texts = [
        _item("Speaker 1", "section_header", speaker_id=0),
        _said("untimed", None),
        _item("Speaker 2", "section_header", speaker_id=1),
        _said("timed", 2000, speaker=1),
    ]
    document = _tree(texts, [0, 2], {0: [1], 2: [3]})

    result = _normalize(_payload(docling_document=document))

    assert _texts(result.page) == ["Speaker 2", "timed", "Speaker 1", "untimed"]
    assert result.page.reading_order_confidence == 0.5
    assert _codes(result) == [WarningCode.TIMING_MISSING]


@pytest.mark.parametrize(
    ("items", "confidence"),
    [
        ([_said("a", None), _said("b", 5)], 1.0),
        ([_said("a", 1), _said("b", 2, speaker=1)], 1.0),
        ([_said("a", None), _said("b", None, speaker=1)], 0.0),
        ([_item("a note")], None),
    ],
)
def test_order_confidence_is_the_share_of_timed_utterances(items, confidence):
    page = _normalize(_payload(*items)).page

    assert page.reading_order_confidence == confidence


# Speakers


@pytest.mark.parametrize(
    ("speaker", "speaker_id", "label"),
    [
        (0, "speaker_0", "Speaker 1"),
        ("2", "speaker_2", "Speaker 3"),
        ("speaker_4", "speaker_4", "Speaker 5"),
        (" alice ", "alice", "alice"),
        ("unknown", "unknown", "Unknown Speaker"),
        (True, "unknown", "Unknown Speaker"),
        (-1, "unknown", "Unknown Speaker"),
        (10**30, "unknown", "Unknown Speaker"),
        ("9" * 50, "9" * 50, "9" * 50),
        ("x" * 201, "unknown", "Unknown Speaker"),
    ],
)
def test_speaker_ids_are_brought_into_one_form(speaker, speaker_id, label):
    page = _normalize(_payload(_said("hello", 10, speaker=speaker))).page

    fields = _element(page, "hello").audio_fields
    assert (fields.speaker_id, fields.speaker_label) == (speaker_id, label)


@pytest.mark.parametrize(
    ("heading", "speakers", "label"),
    [
        (_item("Ann", "section_header", speaker_id=0), [], "Ann"),
        (
            _item("Ann", "section_header", speaker_id=0),
            [{"id": "speaker_0", "label": "Envelope"}],
            "Ann",
        ),
        (_item("", "section_header"), [{"id": 0, "label": "Envelope"}], "Envelope"),
        (
            _item("Bo", "section_header", speaker_id=0, speaker_label="Bo"),
            [],
            "Bo",
        ),
    ],
)
def test_speaker_name_comes_from_the_heading_then_the_envelope(
    heading, speakers, label
):
    document = _tree([heading, _said("hello", 10)], [0], {0: [1]})

    page = _normalize(_payload(docling_document=document, speakers=speakers)).page

    assert _texts(page) == [label, "hello"]


@pytest.mark.parametrize(
    "heading",
    [
        _item("Budget review", "section_header", speaker_id=0, speaker_label="Ann"),
        _item("y" * 500, "section_header", speaker_id=0),
    ],
)
def test_heading_that_says_more_than_the_name_is_kept(heading):
    document = _tree([heading, _said("hello", 10)], [0], {0: [1]})

    page = _normalize(_payload(docling_document=document)).page

    assert heading["text"] in _texts(page)


def test_overlong_names_are_not_copied_onto_elements():
    payload = _payload(
        _said("hello", 10, speaker=0),
        speakers=[{"id": 0, "label": "n" * 10_000}],
        deepgram_metadata={"model": "m" * 10_000},
    )

    page = _normalize(payload).page

    assert len(page.model_dump_json()) < 2_000


@pytest.mark.parametrize(
    ("model", "engine"),
    [
        (None, "deepgram"),
        ("nova-2", "deepgram-nova-2"),
        ("deepgram-nova-3", "deepgram-nova-3"),
    ],
)
def test_provenance_names_the_transcription_model(model, engine):
    payload = _payload(_item(), deepgram_metadata={"model": model})

    page = _normalize(payload).page

    assert page.elements[0].ocr_engine_provenance == engine


# Timing and confidence


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (0, 500, (0, 500)),
        (10.9, 20.2, (10, 20)),
        (0, 0, (None, None)),
        (0, None, (None, None)),
        (None, 500, (None, None)),
        (100, 50, (100, None)),
        (100, None, (100, None)),
        (-5, 500, (None, None)),
        (True, 500, (None, None)),
        ("100", 500, (None, None)),
        (float("nan"), 500, (None, None)),
        (float("inf"), 500, (None, None)),
        (10**400, 500, (None, None)),
        (100, 2**60, (100, None)),
    ],
)
def test_impossible_times_are_left_out_rather_than_invented(start, end, expected):
    utterance = _item("hello", speaker_id=0, start_ms=start, end_ms=end)

    page = _normalize(_payload(utterance)).page

    fields = _element(page, "hello").audio_fields
    assert (fields.start_ms, fields.end_ms) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (0.5, 0.5),
        (1, 1.0),
        (0, None),
        (1.5, None),
        (-0.2, None),
        (True, None),
        ("0.9", None),
        (float("nan"), None),
    ],
)
def test_confidence_is_only_reported_when_it_was_measured(raw, expected):
    page = _normalize(_payload(_said("hello", 10, confidence=raw))).page

    element = _element(page, "hello")
    assert (element.confidence, element.audio_fields.confidence) == (expected, expected)


@pytest.mark.parametrize(
    "item",
    [
        {"meta": {"audio__start_ms": 7, "audio__speaker_id": 0}},
        {"meta": {"start_ms": 7, "speaker_id": "speaker_0"}},
        {"meta": {"audio": {"start_ms": 7, "speaker_id": 0}}},
        {"start_ms": 7, "speaker_id": 0},
    ],
)
def test_audio_attributes_are_found_wherever_a_producer_put_them(item):
    page = _normalize(_payload({**item, "label": "paragraph", "text": "hello"})).page

    fields = _element(page, "hello").audio_fields
    assert (fields.start_ms, fields.speaker_id) == (7, "speaker_0")


# Quality warnings


def test_noisy_recording_is_flagged():
    result = _normalize(_fixture("low_snr"))

    assert _codes(result) == [WarningCode.AUDIO_QUALITY_LOW]
    assert "2.15 dB" in result.warnings[0].message


@pytest.mark.parametrize(
    ("snr_db", "codes"),
    [
        (9.9, [WarningCode.AUDIO_QUALITY_LOW]),
        (10.0, []),
        (None, [WarningCode.AUDIO_QUALITY_UNKNOWN]),
        (float("nan"), [WarningCode.AUDIO_QUALITY_UNKNOWN]),
        (False, [WarningCode.AUDIO_QUALITY_UNKNOWN]),
        ("40", [WarningCode.AUDIO_QUALITY_UNKNOWN]),
        (10**400, [WarningCode.AUDIO_QUALITY_UNKNOWN]),
    ],
)
def test_snr_is_compared_with_the_threshold_when_it_was_measured(snr_db, codes):
    payload = _payload(_item(), audio_quality={"snr_db": snr_db})

    assert _codes(_normalize(payload)) == codes


# Summary


@pytest.mark.parametrize(
    "overrides",
    [
        {"summary": "The gist."},
        {"summary": {"text": "The gist."}},
        {"summary": {"short": "The gist."}},
        {"transcription": {"full_text": "words", "summary": "The gist."}},
    ],
)
def test_envelope_summary_leads_the_page(overrides):
    payload = _payload(
        _said("hello", 10), audio_properties={"duration_seconds": 2.5}, **overrides
    )

    page = _normalize(payload).page

    heading, passage = page.elements[:2]
    assert (heading.text, passage.text) == ("Summary", "The gist.")
    assert heading.element_type == ElementType.SECTION_HEADER
    assert passage.element_type == ElementType.TEXT
    for element in (heading, passage):
        fields = element.audio_fields
        assert (fields.is_summary, fields.speaker_id) == (True, None)
        assert (fields.start_ms, fields.end_ms) == (0, 2500)
        assert element.ocr_engine_provenance == "deepgram-summarize-v2"


@pytest.mark.parametrize("duration", [None, 0, -3, 1e308])
def test_summary_has_no_times_without_a_usable_duration(duration):
    payload = _payload(
        _item(), summary="The gist.", audio_properties={"duration_seconds": duration}
    )

    fields = _normalize(payload).page.elements[0].audio_fields

    assert (fields.start_ms, fields.end_ms) == (None, None)


def test_document_summary_wins_over_the_envelope_and_appears_once():
    payload = _fixture("edge_cases")
    payload["summary"] = "Envelope summary."

    page = _normalize(payload).page

    summary = [e for e in page.elements if e.audio_fields.is_summary]
    assert [(e.text, e.docling_ref) for e in summary] == [
        ("Summary", "#/texts/11"),
        ("Contract-style summary held in the DOM.", "#/texts/12"),
    ]
    assert "Envelope summary." not in _texts(page)


@pytest.mark.parametrize(
    ("items", "envelope", "expected"),
    [
        ([_item("It went well.", "section_header", is_summary=True)], None, "new"),
        ([_item("It went well.", is_summary=True)], None, "new"),
        ([_item("Summary", "section_header", is_summary=True)], "It went well.", "new"),
        ([_item("Summary", "section_header", is_summary=True)], None, "none"),
    ],
)
def test_summary_layouts_a_document_may_use(items, envelope, expected):
    payload = _payload(*items, _said("hello", 10), summary=envelope)

    texts = _texts(_normalize(payload).page)

    summary = ["Summary", "It went well."] if expected == "new" else []
    assert texts == [*summary, "Speaker 1", "hello"]


# Content that must not be lost, and hostile documents


def test_edge_case_fixture_keeps_all_text_and_reports_what_it_could_not_use():
    result = _normalize(_fixture("edge_cases"))

    texts = _texts(result.page)
    assert "Speaker 3" not in texts
    assert texts[-1] == "Item with a label Unify does not know."
    assert result.page.elements[-1].source_label == "future_label"
    assert result.page.elements[-1].element_type == ElementType.TEXT
    assert result.page.reading_order_confidence == 0.8
    assert _codes(result) == [
        WarningCode.BLANK_ELEMENTS_DROPPED,
        WarningCode.UNKNOWN_ELEMENT_TYPE,
        WarningCode.TIMING_MISSING,
    ]


@pytest.mark.parametrize(
    "items",
    [
        [_item("  "), _item("")],
        [_item("Summary text", is_summary=True)],
        [5, "words", None],
    ],
)
def test_document_without_a_usable_transcript_is_rejected(items):
    with pytest.raises(ValidationError) as caught:
        _normalize(_payload(*items))

    assert caught.value.error_code == ErrorCode.MISSING_DOCLING_DOM


def test_table_and_form_cells_are_kept_as_text():
    table = {"label": "table", "data": {"table_cells": [{"text": "A"}, {"text": "B"}]}}
    form = {"label": "key_value_region", "graph": {"cells": [{"text": "C"}, {}]}}
    picture = {"label": "picture"}
    document = {"texts": [_said("hello", 10)], "tables": [table]}
    document |= {"form_items": [form], "pictures": [picture]}
    document["groups"] = [{"label": "list"}]

    result = _normalize(_payload(docling_document=document))

    kept = {e.element_type: e.text for e in result.page.elements}
    assert kept[ElementType.TABLE] == "A\nB"
    assert kept[ElementType.KEY_VALUE] == "C"
    assert result.warnings[0].message.endswith(": 1")


@pytest.mark.parametrize(
    "item",
    [
        {"label": "text", "text": "Page 3", "content_layer": "furniture"},
        {"label": "page_footer", "text": "Page 3"},
    ],
)
def test_page_furniture_is_kept_and_marked_parasitic(item):
    page = _normalize(_payload(_said("hello", 10), item)).page

    assert _element(page, "Page 3").is_parasitic
    assert _element(page, "Page 3").parasitic_type is ParasiticType.OTHER
    assert not _element(page, "hello").is_parasitic
    assert _element(page, "hello").parasitic_type is None


@pytest.mark.parametrize(("level", "expected"), [(2, 2), (0, None), (True, None)])
def test_heading_of_the_source_document_keeps_its_level(level, expected):
    heading = {"label": "section_header", "text": "Agenda", "level": level}

    page = _normalize(_payload(heading, _item("point"))).page

    assert _element(page, "Agenda").heading_level == expected


@pytest.mark.parametrize(
    "body",
    [
        None,
        "broken",
        {"children": [{"$ref": "#/texts/99"}, {"$ref": 4}, "junk", None]},
        {"children": [{"cref": "#/texts/1"}]},
    ],
)
def test_broken_hierarchy_loses_no_text(body):
    document = {"texts": [_item("one"), _item("two")], "body": body}

    page = _normalize(_payload(docling_document=document)).page

    assert sorted(_texts(page)) == ["one", "two"]


def test_cyclic_references_emit_each_item_once():
    texts = [_item("one"), _item("two")]
    document = _tree(texts, [0, 0], {0: [1, 0], 1: [0, 1]})

    page = _normalize(_payload(docling_document=document)).page

    assert _texts(page) == ["one", "two"]


def test_deeply_nested_document_does_not_exhaust_the_stack():
    depth = 5_000
    texts = [_item(f"level {i}", "section_header") for i in range(depth)]
    document = _tree(texts, [0], {i: [i + 1] for i in range(depth - 1)})

    page = _normalize(_payload(docling_document=document)).page

    assert len(page.elements) == depth


def test_many_summary_headings_are_handled_in_linear_time():
    headings = [_item("Summary", "section_header", is_summary=True)] * 20_000

    page = _normalize(_payload(*headings, _item(), summary="The gist.")).page

    assert len(page.elements) == 20_002
