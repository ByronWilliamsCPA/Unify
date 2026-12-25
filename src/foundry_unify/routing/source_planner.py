"""Decides which stored files are converted, and how, to cover a document.

A born-digital PDF is best converted from the original, which has a text layer. A
scan is best converted from the page images Prepare-Doc has deskewed. No released
Prepare-Doc writes those images yet, so every path can fall back to the original.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from pathlib import PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING

from foundry_unify.contracts.document import MAX_PAGES, PageKind, PdfType
from foundry_unify.contracts.output import ProcessingWarning, WarningCode
from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import ResourceNotFoundError, ValidationError
from foundry_unify.routing.conversion import ConversionPlan, ConversionUnit
from foundry_unify.routing.tier_router import select_tier

if TYPE_CHECKING:
    from collections.abc import Sequence

    from foundry_unify.adapters.storage import ArtifactPath
    from foundry_unify.contracts.document import DocumentMetadata
    from foundry_unify.routing.conversion import ConversionOptions

_IMAGE_SUFFIXES = frozenset({".bmp", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".webp"})
_NUMBER = re.compile(r"\d+")


@dataclass(frozen=True, slots=True)
class StageListing:
    """The objects found below one stage directory.

    Attributes:
        directory (ArtifactPath): The stage directory.
        names (Sequence[str]): Object names relative to it.
        own_directory (str | None): Subdirectory named after the request's document,
            searched for page images besides the one the metadata names.
    """

    directory: ArtifactPath
    names: Sequence[str]
    own_directory: str | None = None


def plan_conversion(
    metadata: DocumentMetadata,
    originals: StageListing,
    preprocessed: StageListing,
    options: ConversionOptions,
) -> ConversionPlan:
    """Plan the conversions that cover every page of a document.

    Args:
        metadata (DocumentMetadata): Prepare-Doc's description of the document.
        originals (StageListing): Contents of ``00-source/``.
        preprocessed (StageListing): Contents of ``01-preprocessed/``.
        options (ConversionOptions): Options derived from Prepare-Doc's parameters.

    Returns:
        ConversionPlan: The files to convert and the tier to record.

    Raises:
        ResourceNotFoundError: If neither the original nor a complete set of page
            images is stored.
        ValidationError: If the metadata reports more pages than can be planned.
    """
    # #CRITICAL: security: the page count is upstream input, and planning walks
    # every page of it.
    # #VERIFY: refuse an absurd count before the first loop.
    if (metadata.page_total or 0) > MAX_PAGES:
        msg = "The metadata reports more pages than can be processed"
        raise ValidationError(
            msg,
            details={"pages": metadata.page_total, "max_pages": MAX_PAGES},
            error_code=ErrorCode.INVALID_METADATA,
        )
    images = _match_page_images(metadata, preprocessed)
    complete = bool(images) and len(images) == metadata.page_total
    if metadata.pdf_type is PdfType.IMAGE_ONLY and complete:
        original = None
    else:
        original = _find_original(metadata.file_name, originals.names)
    if original is None and not complete:
        msg = "Neither the original file nor a complete set of page images was found"
        raise ResourceNotFoundError(
            msg,
            details={"page_images": len(images), "pages": metadata.page_total},
            error_code=ErrorCode.ARTIFACT_NOT_FOUND,
        )

    scanned_pages = _scanned_pages(metadata)
    missing = [page for page in scanned_pages if page not in images]
    units: list[ConversionUnit] = []
    if original is None:
        image_pages = sorted(images)
    else:
        is_scan = metadata.pdf_type is PdfType.IMAGE_ONLY
        needs_ocr = (
            is_scan
            or bool(scanned_pages)
            or _has_unclassified_pages(metadata)
            or _is_image(original)
        )
        units.append(
            ConversionUnit(
                source=originals.directory.child(original),
                options=_with_ocr(options) if needs_ocr else options,
            )
        )
        image_pages = [] if is_scan else [p for p in scanned_pages if p in images]
    units.extend(
        ConversionUnit(
            source=preprocessed.directory.child(images[page]),
            options=_with_ocr(options),
            page_number=page,
        )
        for page in image_pages
    )

    tier = select_tier(metadata)
    return ConversionPlan(
        units=tuple(units),
        requested_tier=tier.requested,
        tier=tier.effective,
        ocr_applied=_ocr_applied(units),
        warnings=(
            *tier.warnings,
            *_ocr_override(options, units),
            *_missing_images(len(missing), len(scanned_pages)),
        ),
    )


def _with_ocr(options: ConversionOptions) -> ConversionOptions:
    """Switch OCR on for input that has no text layer.

    Prepare-Doc may switch OCR off for a whole document on the strength of its good
    pages. Honouring that for a scanned page would lose the page without a trace.

    Args:
        options (ConversionOptions): Options for the document.

    Returns:
        ConversionOptions: The same options with OCR on.
    """
    return replace(options, do_ocr=True)


def _scanned_pages(metadata: DocumentMetadata) -> list[int]:
    """List the pages known to have no text layer.

    Args:
        metadata (DocumentMetadata): Prepare-Doc's description of the document.

    Returns:
        list[int]: Page numbers, starting at 1. Pages nobody classified are left out.
    """
    if metadata.pdf_type is PdfType.BORN_DIGITAL:
        return []
    pages = range(1, (metadata.page_total or 0) + 1)
    if metadata.pdf_type is PdfType.IMAGE_ONLY:
        return list(pages)
    return [page for page in pages if metadata.page_kind(page) is PageKind.SCANNED]


def _has_unclassified_pages(metadata: DocumentMetadata) -> bool:
    """Tell whether a hybrid document has pages that may or may not be scans.

    Args:
        metadata (DocumentMetadata): Prepare-Doc's description of the document.

    Returns:
        bool: True for a hybrid document with a page nobody classified, or with an
            unknown number of pages.
    """
    if metadata.pdf_type is not PdfType.HYBRID:
        return False
    total = metadata.page_total
    return not total or any(
        metadata.page_kind(page) is PageKind.UNKNOWN for page in range(1, total + 1)
    )


def _ocr_override(
    options: ConversionOptions, units: Sequence[ConversionUnit]
) -> list[ProcessingWarning]:
    """Report OCR that runs although Prepare-Doc switched it off.

    Args:
        options (ConversionOptions): What Prepare-Doc asked for.
        units (Sequence[ConversionUnit]): The planned conversions.

    Returns:
        list[ProcessingWarning]: One warning when any conversion overrides it.
    """
    if options.do_ocr or not any(unit.options.do_ocr for unit in units):
        return []
    return [
        ProcessingWarning(
            code=WarningCode.ROUTING_PARAM_NOT_APPLIED,
            message=(
                "Routing parameter ocr_enabled was not applied: input that may lack "
                "a text layer needs OCR."
            ),
        )
    ]


def _match_page_images(
    metadata: DocumentMetadata, preprocessed: StageListing
) -> dict[int, str]:
    """Match corrected page images to the pages they show.

    Args:
        metadata (DocumentMetadata): Prepare-Doc's description of the document.
        preprocessed (StageListing): Contents of ``01-preprocessed/``.

    Returns:
        dict[int, str]: Object name per page number, starting at 1. Pages whose image
            is missing or cannot be told apart are left out.
    """
    total = metadata.page_total or 0
    own = preprocessed.own_directory or metadata.document_id
    images = _page_image_candidates((metadata.document_id, own), preprocessed.names)
    named = {
        page.page_index + 1: images[base]
        for page in metadata.pages
        if page.page_index is not None
        and page.page_index < total
        and (base := _base_name(page.corrected_image_path)) in images
    }
    if named and len(set(named.values())) == len(named):
        return named

    # #ASSUME: data-integrity: page_0000.png shows the first page. The contract says
    # so, but other upstream documents number from 1, which would shift every page.
    # #VERIFY: a file numbered like the page count, with no file numbered 0, can only
    # come from counting from 1. Such a set is used only when it is complete.
    zero_based = {
        page: images[name]
        for page in range(1, total + 1)
        if (name := f"page_{page - 1:04d}.png") in images
    }
    if len(zero_based) == total:
        return zero_based
    if len(images) == total:
        in_order = sorted(images, key=_natural_order)
        return {page: images[base] for page, base in enumerate(in_order, start=1)}
    if 1 not in zero_based and f"page_{total:04d}.png" in images:
        return {}
    return zero_based


def _page_image_candidates(
    document_ids: Sequence[str], names: Sequence[str]
) -> dict[str, str]:
    """Find the images that may show whole pages.

    Prepare-Doc also writes cropped elements, but one directory further down.

    Args:
        document_ids (Sequence[str]): Documents whose own directories are searched
            as well.
        names (Sequence[str]): Object names below ``01-preprocessed/``.

    Returns:
        dict[str, str]: Object name per base name. A document directory wins over the
            shared one, and a later id over an earlier one.
    """
    return {
        base: name
        for prefix in ("", *(f"{document_id}/" for document_id in document_ids))
        for name in names
        if name.startswith(prefix)
        and "/" not in (base := name.removeprefix(prefix))
        and _is_image(base)
    }


def _find_original(file_name: str | None, names: Sequence[str]) -> str | None:
    """Pick the uploaded file.

    Args:
        file_name (str | None): Name Prepare-Doc recorded.
        names (Sequence[str]): Object names below ``00-source/``.

    Returns:
        str | None: Name of the original, or None when nothing was uploaded.

    Raises:
        ValidationError: If several files are stored and none has the recorded name.
    """
    if file_name is not None and file_name in names:
        return file_name
    candidates = [name for name in names if not _is_bookkeeping(name)]
    if len(candidates) > 1:
        msg = "Several source files are stored and none matches the recorded file name"
        raise ValidationError(
            msg,
            details={"candidates": len(candidates)},
            error_code=ErrorCode.SOURCE_AMBIGUOUS,
        )
    return candidates[0] if candidates else None


def _ocr_applied(units: Sequence[ConversionUnit]) -> bool | None:
    """Tell whether OCR runs, as far as that is known before converting.

    Args:
        units (Sequence[ConversionUnit]): The planned conversions.

    Returns:
        bool | None: None when docling decides, area by area.
    """
    with_ocr = [unit for unit in units if unit.options.do_ocr]
    if not with_ocr:
        return False
    if any(unit.options.force_ocr or _is_image(unit.source.name) for unit in with_ocr):
        return True
    return None


def _missing_images(missing: int, wanted: int) -> list[ProcessingWarning]:
    """Warn when scanned pages have to be read from the original."""
    if not missing:
        return []
    return [
        ProcessingWarning(
            code=WarningCode.PAGE_IMAGES_INCOMPLETE,
            message=(
                f"Corrected images are missing for {missing} of {wanted} scanned "
                "pages; the original file was converted instead."
            ),
        )
    ]


def _base_name(path: str | None) -> str:
    """Reduce a path from the producer's machine to its file name.

    Args:
        path (str | None): Absolute or relative path, with either kind of slash.

    Returns:
        str: The last component, or an empty string.
    """
    return PureWindowsPath(path or "").name


def _is_image(name: str) -> bool:
    """Tell by the suffix whether a file is a raster image."""
    return PurePosixPath(name).suffix.lower() in _IMAGE_SUFFIXES


def _is_bookkeeping(name: str) -> bool:
    """Tell whether an object is clearly not an uploaded document."""
    base = PurePosixPath(name).name
    return base.startswith(".") or base.lower().endswith(".json")


def _natural_order(name: str) -> str:
    """Build a sort key that puts page 2 before page 10.

    Args:
        name (str): File name.

    Returns:
        str: The name with its numbers padded to equal width.
    """
    return _NUMBER.sub(lambda match: match[0].zfill(12), name)
