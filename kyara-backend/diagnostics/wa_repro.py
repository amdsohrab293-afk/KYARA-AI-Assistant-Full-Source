"""Reproduce the confirmed WhatsApp contact-search failure against the live app.

Read-only: it runs the SAME search path the tool uses and reports exactly
which stage drops the match. It never types into a chat and never sends.

Usage:
    python diagnostics/wa_repro.py --query sohrab
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import uia  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--query", default="sohrab")
    ap.add_argument("--window", default="WhatsApp")
    args = ap.parse_args()

    q = args.query
    print(f"=== QUERY: {q!r} ===")

    # Stage 1: raw search rows, exactly as the tool collects them.
    wr, rows, err = uia._wa_search_common(args.window, q, 8.0)
    print(f"stage1 err={err}")
    print(f"stage1 raw rows ({len(rows)}):")
    for entry in rows:
        print(f"   pos=({entry[0]},{entry[1]}) name={entry[2]!r}")
        print(f"      -> _row_contact = {uia._row_contact(entry[2])!r}")

    print(f"stage1 _wa_filter_rows = {json.dumps(uia._wa_filter_rows(rows, q), ensure_ascii=False)}")

    # Stage 2: the full read path.
    read = uia._search_read_sync(args.window, q, 8.0)
    print(f"stage2 _search_read_sync = {json.dumps(read, ensure_ascii=False, default=str)}")

    # Stage 3: the pick path (opens a chat; still no message typed or sent).
    pick = uia._search_pick_sync(args.window, q, 8.0)
    print(f"stage3 _search_pick_sync = {json.dumps(pick, ensure_ascii=False, default=str)}")


if __name__ == "__main__":
    main()
