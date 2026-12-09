"""Find the fastest, most reliable way to enumerate WhatsApp search rows.

Compares the slow full-tree scan (_locate_sync, 4-6 s) with a direct descent
into the 'Chat list' DataGridControl, and reports the section header that
each row belongs to. Read-only: it never types a message.

Usage:
    python diagnostics/wa_grid.py --query sohrab
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import uia  # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wa_grid.json")


def _descendants(control, max_depth=14):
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
            out.append((depth + 1, ctype, name, kid))
            stack.append((kid, depth + 1))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--query", default="sohrab")
    ap.add_argument("--window", default="WhatsApp")
    args = ap.parse_args()

    t0 = time.monotonic()
    window = uia._find_window_sync(args.window, 10.0)
    if window is None:
        print("NO WHATSAPP WINDOW")
        return
    print(f"window found in {time.monotonic() - t0:.2f}s")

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

    t1 = time.monotonic()
    try:
        doc = window.DocumentControl(searchDepth=12)
        if not doc.Exists(0.5, 0.1):
            print("NO DOCUMENTCONTROL")
            return
    except Exception as exc:
        print(f"doc error: {exc}")
        return
    print(f"doc acquired in {time.monotonic() - t1:.2f}s")

    t2 = time.monotonic()
    desc = _descendants(doc, 16)
    print(f"doc descendants: {len(desc)} in {time.monotonic() - t2:.2f}s")

    grids = [d for d in desc if d[1] == "DataGridControl"]
    print(f"\nDataGridControls found: {len(grids)}")
    for d, t, n, _c in grids:
        print(f"   depth={d} name={n!r}")

    # Rows = DataItemControl descendants of any grid (or of the doc).
    rows = [d for d in desc if d[1] == "DataItemControl"]
    print(f"\nDataItemControl rows: {len(rows)}")

    records = []
    for depth, _t, outer, ctrl in rows:
        rect = uia._rect_of(ctrl)
        sub = _descendants(ctrl, 12)
        inner = next(
            (n for d, t, n, _c in sub if t == "DataItemControl" and d >= 3 and n and n != outer),
            "",
        )
        texts = [n for d, t, n, _c in sub if t == "TextControl" and n]
        records.append(
            {
                "depth": depth,
                "outer": outer,
                "inner": inner,
                "texts": texts,
                "rect": rect,
                "has_inner": bool(inner),
            }
        )

    records.sort(key=lambda r: (r["rect"] or {}).get("top") or 0)
    for i, r in enumerate(records, 1):
        print(f"\n--- ROW {i} y={(r['rect'] or {}).get('top')} ---")
        print(f"   outer : {r['outer'][:95]!r}")
        print(f"   inner : {r['inner'][:95]!r}")
        print(f"   texts : {r['texts'][:6]!r}")
        print(f"   title : {uia._row_contact(r['inner'] or r['outer'])!r}")

    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(
            [{k: v for k, v in r.items() if k != "ctrl"} for r in records],
            fh,
            indent=1,
            ensure_ascii=False,
        )
    print(f"\nwrote {len(records)} records -> {OUT}")
    print(f"TOTAL {time.monotonic() - t0:.2f}s")


if __name__ == "__main__":
    main()
