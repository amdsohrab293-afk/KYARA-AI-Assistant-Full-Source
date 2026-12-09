"""Read-only diagnostic: dump the live WhatsApp Desktop accessibility tree.

Used to confirm which UIA element actually carries a chat-row TITLE versus a
message PREVIEW and a DATE, so the matcher can be fixed against real data
instead of guesses. It never types, clicks, or sends anything.

Usage:
    python diagnostics/wa_tree_dump.py [--depth 6] [--limit 400] [--find sohrab]
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import uia  # noqa: E402


def list_windows() -> None:
    """Print every visible top-level window so a real title can be picked."""
    for win in uia._windows_sync(limit=60):
        print(f"[{win.get('type',''):<18}] pid={win.get('pid',0):<7} hwnd={win.get('handle',0):<10} {win.get('title','')!r}")


def dump(window_title: str, depth: int, limit: int, find: str) -> None:
    window = uia._find_window_sync(window_title, 8.0)
    if window is None:
        print(f"NO WINDOW matching {window_title!r}")
        return
    print(f"WINDOW: {window.Name!r} type={window.ControlTypeName}")

    out: list[dict] = []
    uia._walk(window, depth, limit, out)
    # The chat list lives inside the WebView2 document, exactly like
    # uia._inspect_sync reaches it.
    try:
        doc = window.DocumentControl(searchDepth=12)
        if doc.Exists(0.5, 0.1) and len(out) < limit:
            uia._walk(doc, 24, limit, out)
    except Exception as exc:
        print(f"doc descent failed: {type(exc).__name__}: {exc}")
    print(f"controls walked: {len(out)}")

    needles = [find.lower()] if find else []
    lines: list[str] = []
    for item in out:
        name = str(item.get("name") or "")
        kind = str(item.get("type") or "")
        flag = ""
        if needles and any(n in name.lower() for n in needles):
            flag = "  <== MATCH"
        if kind.lower().startswith("dataitem") or needles:
            lines.append(f"[{kind:<22}] d{item.get('depth')} {name[:110]!r}{flag}")

    report = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wa_report.txt")
    with open(report, "w", encoding="utf-8") as fh:
        fh.write(f"controls walked: {len(out)}\n")
        fh.write("\n".join(lines))
    print(f"controls walked: {len(out)} -> report {report}")

    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "wa_tree.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1, ensure_ascii=False)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--window", default="WhatsApp")
    ap.add_argument("--depth", type=int, default=6)
    ap.add_argument("--limit", type=int, default=400)
    ap.add_argument("--find", default="")
    ap.add_argument("--list-windows", action="store_true")
    ap.add_argument("--activate", action="store_true")
    args = ap.parse_args()
    if args.activate:
        import asyncio

        import apps_auto

        res = asyncio.run(apps_auto.whatsapp_open(timeout=25.0))
        print("ACTIVATE:", json.dumps(res, ensure_ascii=False, default=str))
    if args.list_windows:
        list_windows()
    elif not args.activate:
        dump(args.window, args.depth, args.limit, args.find)
