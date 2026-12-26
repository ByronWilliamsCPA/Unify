"""Tests for the mapping of Prepare-Doc's routing parameters."""

from __future__ import annotations

import pytest

from foundry_unify.adapters import docling_client
from foundry_unify.contracts.document import DoclingRoutingParams, DocumentMetadata
from foundry_unify.contracts.output import WarningCode
from foundry_unify.routing.conversion import ConversionOptions
from foundry_unify.routing.docling_options import map_routing_params
from tests.support.fixtures import load_json


def options_for(**params):
    options, _ = map_routing_params(DoclingRoutingParams(**params))
    return options


def dropped_parameters(**params):
    _, warnings = map_routing_params(DoclingRoutingParams(**params))
    assert all(w.code is WarningCode.ROUTING_PARAM_NOT_APPLIED for w in warnings)
    return [w.message.split()[2] for w in warnings]


def test_no_parameters_means_docling_defaults_with_ocr_on() -> None:
    options, warnings = map_routing_params(None)

    assert options == ConversionOptions()
    assert options.do_ocr is True
    assert warnings == ()


def test_default_parameters_are_applied_without_warnings() -> None:
    options, warnings = map_routing_params(DoclingRoutingParams())

    assert options == ConversionOptions()
    assert warnings == ()


def test_every_parameter_with_an_equivalent_is_carried_over() -> None:
    options = options_for(
        ocr_enabled=True,
        ocr_force=True,
        ocr_engine="rapidocr",
        ocr_lang="korean",
        tables_enabled=False,
        table_mode="fast",
        enrich_code=True,
        enrich_formula=True,
    )

    assert options == ConversionOptions(
        do_ocr=True,
        force_ocr=True,
        ocr_preset="rapidocr",
        ocr_lang=("korean",),
        do_table_structure=False,
        table_mode="fast",
        do_code_enrichment=True,
        do_formula_enrichment=True,
    )


def test_disabled_ocr_wins_over_forced_ocr_and_says_so() -> None:
    options = options_for(ocr_enabled=False, ocr_force=True)

    assert (options.do_ocr, options.force_ocr) == (False, False)
    assert dropped_parameters(ocr_enabled=False, ocr_force=True) == ["ocr_force"]


@pytest.mark.parametrize(
    ("engine", "hint", "preset", "codes"),
    [
        ("tesseract", "ara+fas+urd", "tesseract", ("ara", "fas", "urd")),
        ("tesseract", "heb", "tesseract", ("heb",)),
        ("tesseract", " ARA + ara ", "tesseract", ("ara",)),
        ("rapidocr", "ch", "rapidocr", ("ch",)),
        ("rapidocr", "chinese_cht", "rapidocr", ("chinese_cht",)),
        ("rapidocr", "japan", "rapidocr", ("japan",)),
        ("rapidocr", "devanagari", "rapidocr", ("devanagari",)),
        ("rapidocr", "tamil", "rapidocr", ("ta",)),
        ("rapidocr", "telugu", "rapidocr", ("te",)),
        ("rapidocr", "thai", "rapidocr", ("th",)),
        (" RapidOCR ", "en", "rapidocr", ("en",)),
        ("auto", "korean", "auto", ("korean",)),
    ],
)
def test_language_hints_are_translated_for_the_engine(
    engine: str, hint: str, preset: str, codes: tuple[str, ...]
) -> None:
    options, warnings = map_routing_params(
        DoclingRoutingParams(ocr_engine=engine, ocr_lang=hint)
    )

    assert (options.ocr_preset, options.ocr_lang) == (preset, codes)
    assert warnings == ()


@pytest.mark.parametrize(
    ("engine", "hint", "codes"),
    [
        ("rapidocr", "bengali", ()),
        ("rapidocr", "myanmar", ()),
        ("rapidocr", "khmer", ()),
        ("rapidocr", "heb", ()),
        ("auto", "ara+fas", ()),
        ("tesseract", "ara+xyz", ("ara",)),
    ],
)
def test_languages_without_a_model_are_left_out_and_reported_once(
    engine: str, hint: str, codes: tuple[str, ...]
) -> None:
    params = DoclingRoutingParams(ocr_engine=engine, ocr_lang=hint)

    options, warnings = map_routing_params(params)

    assert options.ocr_lang == codes
    assert dropped_parameters(ocr_engine=engine, ocr_lang=hint) == ["ocr_lang"]
    assert len(warnings) == 1


@pytest.mark.parametrize("hint", [None, "", "+"])
def test_tesseract_without_a_language_is_limited_to_english(hint: str | None) -> None:
    options, warnings = map_routing_params(
        DoclingRoutingParams(ocr_engine="tesseract", ocr_lang=hint)
    )

    assert options.ocr_lang == ("eng",)
    assert warnings == ()


def test_tesseract_with_only_unusable_languages_reads_english_and_says_so() -> None:
    assert options_for(ocr_engine="tesseract", ocr_lang="khmer").ocr_lang == ("eng",)
    assert dropped_parameters(ocr_engine="tesseract", ocr_lang="khmer") == ["ocr_lang"]


def test_unknown_engine_is_left_to_docling() -> None:
    assert options_for(ocr_engine="paddleocr").ocr_preset == "auto"
    assert dropped_parameters(ocr_engine="paddleocr") == ["ocr_engine"]


@pytest.mark.parametrize(
    ("params", "name"),
    [
        ({"psm": 0}, "psm"),
        ({"page_batch_size": 4}, "page_batch_size"),
        ({"pipeline": "legacy"}, "pipeline"),
        ({"vlm_model": "deepseek_ocr"}, "vlm_model"),
    ],
)
def test_parameter_without_an_equivalent_is_reported(
    params: dict[str, object], name: str
) -> None:
    assert dropped_parameters(**params) == [name]


def test_requested_vlm_pipeline_is_reported_as_not_applied() -> None:
    assert dropped_parameters(pipeline="vlm") == ["pipeline"]


def test_warnings_do_not_repeat_upstream_values() -> None:
    _, warnings = map_routing_params(
        DoclingRoutingParams(
            pipeline="<script>", ocr_engine="secret-engine", ocr_lang="private-words"
        )
    )

    text = " ".join(w.message for w in warnings)
    assert len(warnings) == 3
    assert not any(value in text for value in ("<script>", "secret", "private"))


def sent(docling_params: object) -> tuple[dict[str, str | list[str]], list[str]]:
    """What is sent to docling-serve for metadata, and the parameters warned about."""
    metadata = DocumentMetadata.model_validate(
        {"document_id": "doc-1", "docling_params": docling_params}
    )
    options, warnings = map_routing_params(
        metadata.docling_params, unreadable=metadata.routing_unreadable
    )
    assert all(w.code is WarningCode.ROUTING_PARAM_NOT_APPLIED for w in warnings)
    assert not any("zzsecret" in warning.message for warning in warnings)
    form = docling_client._form_fields(options)
    return form, [warning.message.split()[2] for warning in warnings]


# For each field: a value Prepare-Doc can write, the form field that carries it (None
# when docling-serve has no equivalent), and a value that cannot be read.
_FIELDS: dict[str, tuple[object, tuple[str, object] | None, object]] = {
    "pipeline": ("legacy", None, ["zzsecret"]),
    "vlm_model": ("deepseek_ocr", None, {"name": "zzsecret"}),
    "ocr_enabled": (False, ("do_ocr", "false"), "zzsecret"),
    "ocr_force": (True, ("force_ocr", "true"), "zzsecret"),
    "ocr_engine": ("tesseract", ("ocr_preset", "tesseract"), ["zzsecret"]),
    "ocr_lang": ("korean", ("ocr_lang", ["korean"]), ["zzsecret"]),
    "psm": (6, None, "zzsecret"),
    "tables_enabled": (False, ("do_table_structure", "false"), "zzsecret"),
    "table_mode": ("fast", ("table_mode", "fast"), "zzsecret"),
    "enrich_code": (True, ("do_code_enrichment", "true"), "zzsecret"),
    "enrich_formula": (True, ("do_formula_enrichment", "true"), "zzsecret"),
    "page_batch_size": (8, None, "zzsecret"),
}


@pytest.mark.parametrize("name", list(DoclingRoutingParams.model_fields))
def test_every_field_is_in_the_form_or_in_a_warning(name: str) -> None:
    readable, carried_by, unreadable = _FIELDS[name]
    default_form, _ = sent({})

    form, warned = sent({name: readable})
    if carried_by is None:
        assert (form, warned) == (default_form, [name])
    else:
        key, value = carried_by
        assert default_form.get(key) != value
        assert (form[key], warned) == (value, [])

    form, warned = sent({name: unreadable})
    assert (form, warned) == (default_form, [name])


def test_an_unreadable_value_does_not_cost_the_others() -> None:
    form, warned = sent(
        {"table_mode": "fast", "psm": "zzsecret", "enrich_code": "zzsecret"}
    )

    assert (form["table_mode"], form["do_code_enrichment"]) == ("fast", "false")
    assert warned == ["psm", "enrich_code"]


@pytest.mark.parametrize("value", ["--psm zzsecret", ["zzsecret"], 5, "", False])
def test_parameters_that_cannot_be_read_at_all_are_reported(value: object) -> None:
    assert sent(value) == (sent({})[0], ["docling_params"])


@pytest.mark.parametrize(
    "value",
    [None, {}, dict.fromkeys(DoclingRoutingParams.model_fields), {"added_later": 1}],
    ids=["null", "empty", "all_null", "unknown_key"],
)
def test_absent_or_null_parameters_are_not_reported(value: object) -> None:
    assert sent(value) == (sent({})[0], [])


# The values image_preprocessing_detector writes (schema.DoclingRoutingParams,
# routing.docling_router and config/script_routing.yaml).
@pytest.mark.parametrize(
    ("name", "values"),
    [
        ("pipeline", ["standard", "vlm", "legacy"]),
        ("vlm_model", ["granite_docling"]),
        ("ocr_engine", ["auto", "rapidocr", "tesseract"]),
        ("ocr_lang", ["ara+fas+urd", "heb", "ch", "chinese_cht", "devanagari"]),
        ("psm", list(range(14))),
        ("table_mode", ["fast", "accurate"]),
        ("page_batch_size", [1, 4, 8]),
        ("ocr_enabled", [True, False]),
    ],
)
def test_values_that_prepare_doc_writes_can_be_read(
    name: str, values: list[object]
) -> None:
    for value in values:
        assert DoclingRoutingParams.model_validate({name: value}).unreadable == ()


@pytest.mark.parametrize("fixture", ["born_digital", "hybrid", "scanned_vlm_assisted"])
def test_recorded_parameters_can_be_read(fixture: str) -> None:
    recorded = load_json(f"document/{fixture}.json")["docling_params"]

    assert DoclingRoutingParams.model_validate(recorded).unreadable == ()
