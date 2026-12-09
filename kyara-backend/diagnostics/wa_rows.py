"""Structural dump of WhatsApp chat rows: which child control is the TITLE?

Read-only. Opens the WhatsApp search overlay with a query, then prints each
result row's subtree so the title / date / preview controls can be told apart
by structure (not by guessing a composite string). Never types a message.

Usage:
    python diagnostics/wa_rows.py --query sohrab
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import uia  # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wa_rows.json")


def _descendants(control, max_depth=6):
    """[(rel_depth, type, name)] for the subtree of one control."""
    out = []
    stack = [(control, 0)]
    while stack:
        node, depth = stack.pop(0)
        if depth >= max_depth:
            continue
        try:
            kids = list(node.GetChildren())
        except Exception:
            continue
        for kid in kids:
            try:
                ctype = str(kid.ControlTypeName or "")
                name = (kid.Name or "").strip()
            except Exception:
                continue
            out.append((depth + 1, ctype, name))
            stack.append((kid, depth + 1))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--query", default="sohrab")
    ap.add_argument("--window", default="WhatsApp")
    args = ap.parse_args()

    window = uia._find_window_sync(args.window, 10.0)
    if window is None:
        print("NO WHATSAPP WINDOW")
        return

    # Open the search overlay so we see the SAME rows the tool sees.
    uia._real_press("esc")
    time.sleep(0.4)
    uia._real_press("esc")
    time.sleep(0.4)
    uia._real_press("esc")
    time.sleep(0.4)
    uia._real_press("ctrl+f")
    time.sleep(0.9)
    uia._set_clipboard(args.query)
    uia._real_press("ctrl+v")
    time.sleep(1.2)

    try:
        doc = window.DocumentControl(searchDepth=12)
        if not doc.Exists(0.5, 0.1):
            print("NO DOCUMENTCONTROL")
            return
    except Exception as exc:
        print(f"doc error: {exc}")
        return

    rows = []
    stack = [doc]
    seen_rows = 0
    while stack and seen_rows < 14:
        node = stack.pop(0)
        try:
            kids = list(node.GetChildren())
        except Exception:
            continue
        for kid in kids:
            try:
                ctype = str(kid.ControlTypeName or "")
                name = (kid.Name or "").strip()
            except Exception:
                continue
            if ctype == "DataItemControl" and name:
                seen_rows += 1
                rect = uia._rect_of(kid)
                kids_desc = _descendants(kid, 14)
                named = [d for d in kids_desc if d[2]]
                print(f"\n=== ROW {seen_rows} ===  (named descendants: {len(named)}/{len(kids_desc)})")
                print(f"  row.name = {name!r}")
                print(f"  row.rect = {rect}")
                print(f"  row.title_and_date_candidates:")
                for d, t, n in kids_desc:
                    if t == "DataItemControl" and n:
                        print(f"     {'  ' * d}[{t:<20}] {n[:90]!r}")
                print(f"  row.named_text:")
                for d, t, n in named:
                    if t in ("TextControl", "GroupControl", "ImageControl"):
                        print(f"     {'  ' * d}[{t:<20}] {n[:90]!r}")
                rows.append(
                    {
                        "name": name,
                        "rect": rect,
                        "children": [
                            {"depth": d, "type": t, "name": n} for d, t, n in kids_desc
                        ],
                    }
                )
            else:
                stack.append(kid)

    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(rows, fh, indent=1, ensure_ascii=False)
    print(f"\nwrote {len(rows)} rows -> {OUT}")


if __name__ == "__main__":
    import time  # noqa: E402

    main()
