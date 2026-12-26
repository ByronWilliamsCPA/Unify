"""Which way a document reads, from Prepare-Doc's language hint."""

from __future__ import annotations

import pytest

from foundry_unify.contracts.document import DoclingRoutingParams
from foundry_unify.routing.docling_options import is_right_to_left


@pytest.mark.parametrize(
    ("hint", "expected"),
    [
        ("ara+eng", True),
        ("heb", True),
        ("URD", True),
        ("en+ara", False),
        ("ch", False),
        ("", False),
        (None, False),
    ],
)
def test_the_first_language_decides(hint: str | None, expected: bool):
    assert is_right_to_left(DoclingRoutingParams(ocr_lang=hint)) is expected


def test_without_routing_parameters_a_document_reads_left_to_right():
    assert not is_right_to_left(None)
