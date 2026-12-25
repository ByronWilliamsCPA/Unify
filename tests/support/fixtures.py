"""Loads recorded and synthetic payloads from ``tests/fixtures``.

``docling/real_*`` files were recorded from docling-serve 1.43. ``synthetic_*`` files
follow the same schema but were written by hand for cases the sample PDF lacks.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).parent.parent / "fixtures"


def load_json(relative: str) -> dict[str, Any]:
    """Load one fixture, without the note about where it came from.

    Args:
        relative (str): Path below ``tests/fixtures``.

    Returns:
        dict[str, Any]: The payload as a service would send it.
    """
    payload: dict[str, Any] = json.loads((FIXTURES / relative).read_text("utf-8"))
    payload.pop("_provenance", None)
    return payload
