"""Analyse the saved row dump: which control is the TITLE, and where do
section headers sit? Prints a compact table (no console mangling).

Usage:
    python diagnostics/wa_analyze.py
"""

from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import uia  # noqa: E402

SECTIONS = {
    "chats",
    "messages",
    "contacts",
    "groups",
    "groups in common",
    "status",
    "frequently contacted",
}


def main() -> None:
    path = os.path.join(HERE, "wa_rows.json")
    with open(path, encoding="utf-8") as fh:
        rows = json.load(fh)

    for idx, row in enumerate(rows, 1):
        kids = row.get("children") or []
        texts = [c for c in kids if c.get("type") == "TextControl" and c.get("name")]
        diis = [c for c in kids if c.get("type") == "DataItemControl" and c.get("name")]
        inner = diis[0]["name"] if diis else ""

        # Title candidate = inner DataItemControl name minus a trailing date.
        title = uia._row_contact(inner) if inner else ""

        # Deepest text control (the real title leaf).
        deepest = max((c["depth"] for c in texts), default=0)
        deep_names = [c["name"] for c in texts if c["depth"] == deepest]

        # Section header = row whose only children are plain texts and whose
        # name is a known section label.
        only_plain = all(c["type"] == "TextControl" for c in kids) and bool(texts)
        is_header = only_plain and row["name"].strip().lower() in SECTIONS

        print(f"--- ROW {idx} y={row['rect'].get('top')} ---")
        print(f"  outer : {row['name'][:100]!r}")
        print(f"  inner : {inner[:100]!r}")
        print(f"  TITLE : {title!r}")
        print(f"  deepest({deepest}) texts: {deep_names!r}")
        print(f"  all texts: {[c['name'][:40] for c in texts]!r}")
        print(f"  HEADER: {is_header}")
        print()


if __name__ == "__main__":
    main()
