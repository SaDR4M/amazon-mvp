#!/usr/bin/env python3
"""Build the client proposal HTML/PDF from config.json.

Usage:
    python3 client-kit/build.py

PDF output requires WeasyPrint:
    python3 -m pip install weasyprint
If WeasyPrint is not installed, the HTML and email are still generated; open the
HTML in a browser and use "Print to PDF" (A4, no margins).
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out"


def fill(text: str, config: dict[str, str]) -> str:
    for key, value in config.items():
        text = text.replace("{{" + key.upper() + "}}", str(value))
    return text


def main() -> int:
    config = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    OUT.mkdir(parents=True, exist_ok=True)

    html = fill((ROOT / "proposal.html").read_text(encoding="utf-8"), config)
    html_path = OUT / "Amazon-AE-Product-API-Proposal.html"
    html_path.write_text(html, encoding="utf-8")
    shutil.copy2(ROOT / "architecture.svg", OUT / "architecture.svg")

    email_path = OUT / "intro-email.md"
    email_path.write_text(
        fill((ROOT / "intro-email.md").read_text(encoding="utf-8"), config),
        encoding="utf-8",
    )

    pdf_path = OUT / "Amazon-AE-Product-API-Proposal.pdf"
    try:
        from weasyprint import HTML  # type: ignore

        HTML(string=html, base_url=str(OUT)).write_pdf(pdf_path)
        print(f"wrote {pdf_path}")
    except ImportError:
        print("WeasyPrint not installed: PDF skipped.")
        print("Install it with: python3 -m pip install weasyprint")
        print("Or open the HTML and print to PDF (A4, margins: none).")

    print(f"wrote {html_path}")
    print(f"wrote {email_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
