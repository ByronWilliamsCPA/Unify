"""Write the JSON Schema of DoclingDOM.json to docs/schemas.

Run after changing ``contracts/output.py``; a test compares the file with the models.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from foundry_unify.contracts.output import DoclingDOM

TARGET = Path(__file__).parent.parent / "docs" / "schemas" / "doclingdom.schema.json"

# A minor version may add values to these, so a reader must take unknown ones.
_GROWABLE = ("ParasiticType", "WarningCode")


def _open_up(node: object) -> None:
    """Drop every ban on unknown fields, so that a later minor version still validates.

    Args:
        node (object): Any part of the schema, changed in place.
    """
    if isinstance(node, list):
        for item in cast("list[object]", node):
            _open_up(item)
    elif isinstance(node, dict):
        mapping = cast("dict[str, object]", node)
        if mapping.get("additionalProperties") is False:
            del mapping["additionalProperties"]
        for item in mapping.values():
            _open_up(item)


def render() -> str:
    """Render the schema as the text of the published file.

    Returns:
        str: Indented JSON ending with a newline.
    """
    schema = DoclingDOM.model_json_schema(mode="serialization")
    _open_up(schema)
    for name in _GROWABLE:
        definition = schema["$defs"][name]
        known = ", ".join(definition.pop("enum"))
        definition["description"] += f" Known values: {known}. Readers accept others."
    return json.dumps(schema, indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    TARGET.write_text(render(), encoding="utf-8")
