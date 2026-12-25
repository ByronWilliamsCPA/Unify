"""Tests for the mapping of Prepare-Doc's routing parameters."""

from __future__ import annotations

import pytest

from foundry_unify.contracts.document import DoclingRoutingParams
from foundry_unify.contracts.output import WarningCode
from foundry_unify.routing.conversion import ConversionOptions
from foundry_unify.routing.docling_options import map_routing_params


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
