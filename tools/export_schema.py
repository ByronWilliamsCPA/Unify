"""Write the JSON Schema of DoclingDOM.json to docs/schemas.

Run after changing ``contracts/output.py``; a test compares the file with the models.
"""

from __future__ import annotations

import json
from pathlib import Path

from foundry_unify.contracts.output import DoclingDOM

TARGET = Path(__file__).parent.parent / "docs" / "schemas" / "doclingdom.schema.json"


def render() -> str:
    """Render the schema as the text of the published file.

    Returns:
        str: Indented JSON ending with a newline.
    """
    schema = DoclingDOM.model_json_schema(mode="serialization")
    return json.dumps(schema, indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    TARGET.write_text(render(), encoding="utf-8")
