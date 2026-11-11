#!/usr/bin/env python3
"""Regenerate docs/openapi.json from the FastAPI app without starting a server."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402


def main() -> None:
    settings = Settings(_env_file=None)
    app = create_app(settings=settings)
    schema = app.openapi()
    output = Path("docs/openapi.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(schema, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {output} ({len(schema['paths'])} paths)")


if __name__ == "__main__":
    main()
