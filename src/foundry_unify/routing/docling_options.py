"""Maps Prepare-Doc's routing parameters onto docling-serve conversion options.

Prepare-Doc describes its choices in the vocabulary of the ``docling`` command line.
The HTTP API uses other names and drops unknown fields without an error, so every
parameter is translated here. The ones with no equivalent, and the ones whose value
could not be read, are reported.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from foundry_unify.contracts.output import ProcessingWarning, WarningCode
from foundry_unify.routing.conversion import ConversionOptions

if TYPE_CHECKING:
    from foundry_unify.contracts.document import DoclingRoutingParams

# Prepare-Doc's language hints (its script_routing.yaml) as docling-serve 1.43 takes
# them. An unknown code fails the whole job with "Internal processing error". Seen on a
# running server: RapidOCR rejects "tamil" and "bengali" but resolves "ta", "te" and
# "th", and it has no model for Bengali, Myanmar or Khmer. From the server source:
# Tesseract takes one value per language, never "ara+fas", and fails on a language
# whose traineddata is missing. The stock image ships only "eng" and "osd", so Arabic
# and Hebrew work only where their packs have been added.
_RAPIDOCR_LANGUAGES: Final = {
    "ch": "ch",
    "chinese_cht": "chinese_cht",
    "devanagari": "devanagari",
    "en": "en",
    "japan": "japan",
    "korean": "korean",
    "tamil": "ta",
    "telugu": "te",
    "thai": "th",
}
_TESSERACT_LANGUAGES: Final = {
    code: code for code in ("ara", "eng", "fas", "heb", "urd")
}
# "auto" picks RapidOCR on the Linux image, so it takes RapidOCR's codes.
_LANGUAGES_BY_PRESET: Final = {
    "auto": _RAPIDOCR_LANGUAGES,
    "rapidocr": _RAPIDOCR_LANGUAGES,
    "tesseract": _TESSERACT_LANGUAGES,
}

_RIGHT_TO_LEFT: Final = frozenset({"ar", "ara", "fa", "fas", "he", "heb", "ur", "urd"})

_UNREADABLE: Final = "its value could not be read"

_NOT_APPLIED: Final = {
    "pipeline": "the processing tier decides the pipeline",
    "vlm_model": "Unify does not select a VLM model",
    "ocr_engine": "the engine is unknown, so docling-serve chooses one",
    "ocr_lang": "the OCR engine has no usable model for every requested language",
    "ocr_force": "Prepare-Doc also disabled OCR",
    "psm": "docling-serve has no field for the page segmentation mode",
    "page_batch_size": "docling-serve batches pages by its own settings",
}


def map_routing_params(
    params: DoclingRoutingParams | None,
    *,
    unreadable: bool = False,
) -> tuple[ConversionOptions, tuple[ProcessingWarning, ...]]:
    """Translate Prepare-Doc's routing parameters.

    Args:
        params (DoclingRoutingParams | None): Upstream parameters, or None when
            Prepare-Doc sent none, which means docling's defaults with OCR on.
        unreadable (bool): Prepare-Doc sent parameters that could not be read at
            all, so ``params`` is None.

    Returns:
        tuple[ConversionOptions, tuple[ProcessingWarning, ...]]: Options for the
            whole document, and one warning per parameter that was not applied.
    """
    if params is None:
        lost = (_not_applied("docling_params", _UNREADABLE),) if unreadable else ()
        return ConversionOptions(), lost
    engine = params.ocr_engine.strip().lower()
    preset = engine if engine in _LANGUAGES_BY_PRESET else "auto"
    languages, every_language_usable = _translate_languages(params.ocr_lang, preset)
    options = ConversionOptions(
        do_ocr=params.ocr_enabled,
        force_ocr=params.ocr_enabled and params.ocr_force,
        ocr_preset=preset,
        ocr_lang=languages,
        do_table_structure=params.tables_enabled,
        table_mode=params.table_mode,
        do_code_enrichment=params.enrich_code,
        do_formula_enrichment=params.enrich_formula,
    )
    dropped = {
        "pipeline": params.pipeline != "standard",
        "vlm_model": params.vlm_model is not None,
        "ocr_engine": preset != engine,
        "ocr_lang": not every_language_usable,
        "ocr_force": params.ocr_force and not params.ocr_enabled,
        "psm": params.psm is not None,
        "page_batch_size": params.page_batch_size is not None,
    }
    warnings = (
        *(_not_applied(name, _UNREADABLE) for name in params.unreadable),
        *(
            _not_applied(name, reason)
            for name, reason in _NOT_APPLIED.items()
            if dropped[name]
        ),
    )
    return options, warnings


def _not_applied(name: str, reason: str) -> ProcessingWarning:
    """Report a parameter by its name only: its value is untrusted upstream text."""
    return ProcessingWarning(
        code=WarningCode.ROUTING_PARAM_NOT_APPLIED,
        message=f"Routing parameter {name} was not applied: {reason}.",
    )


def is_right_to_left(params: DoclingRoutingParams | None) -> bool:
    """Tell from the language hint whether the document reads right to left.

    Args:
        params (DoclingRoutingParams | None): Prepare-Doc's routing parameters.

    Returns:
        bool: True when the first language named is written right to left.
    """
    hint = params.ocr_lang if params else None
    return (hint or "").split("+")[0].strip().lower() in _RIGHT_TO_LEFT


def _translate_languages(hint: str | None, preset: str) -> tuple[tuple[str, ...], bool]:
    """Turn a hint such as ``ara+fas+urd`` into codes the engine can load.

    Args:
        hint (str | None): Prepare-Doc's ``ocr_lang``.
        preset (str): The OCR preset that will run.

    Returns:
        tuple[tuple[str, ...], bool]: The codes to send, and whether every requested
            language is among them.
    """
    table = _LANGUAGES_BY_PRESET[preset]
    requested = [p.strip().lower() for p in (hint or "").split("+") if p.strip()]
    codes = tuple(dict.fromkeys(table[name] for name in requested if name in table))
    # Left to itself docling loads eng, spa, fra and deu for Tesseract, and the stock
    # image fails on the three it does not ship.
    if preset == "tesseract" and not codes:
        codes = ("eng",)
    return codes, all(name in table for name in requested)
