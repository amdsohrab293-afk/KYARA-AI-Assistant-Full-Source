"""Validate the STRUCTURAL WhatsApp search-row collector against the live app.

Runs the same real-input search the tool uses, then reports every parsed row
with its section, so we can prove that:
  * chat titles come from the inner row (never from preview text);
  * rows under a "Messages" section are flagged as message hits;
  * duplicate rows (row + inner row) collapse to one candidate.

Read-only: it never types a message into a chat and never sends.

Usage:
    python diagnostics/wa_struct.py --query sohrab
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import uia  # noqa: E402


def _header_band(title: str, timeout: float = 4.0) -> list[dict]:
    """Every element in the conversation-pane header band (top strip, right side)."""
    window = uia._find_window_sync(title, timeout)
    if window is None:
        return []
    wr = uia._window_rect_sync(title, 3.0) or {}
    top = int(wr.get("top") or 0)
    left = int(wr.get("left") or 0)
    out: list[dict] = []
    stack = [window]
    seen = 0
    while stack and seen < 4000:
        node = stack.pop()
        try:
            children = list(node.GetChildren())
        except Exception:
            continue
        for child in children:
            try:
                ctype = str(child.ControlTypeName or "")
                cname = (child.Name or "").strip()
                rect = uia._rect_of(child) or {}
            except Exception:
                continue
            seen += 1
            cy = rect.get("center_y")
            cx = rect.get("center_x")
            if cy is not None and top - 5 <= cy <= top + 200 and cx is not None and cx > left + 300:
                out.append(
                    {
                        "type": ctype,
                        "name": cname[:70],
                        "x": cx,
                        "y": cy,
                    }
                )
            if ctype not in ("DataItemControl",):
                stack.append(child)
    out.sort(key=lambda r: (r["y"], r["x"]))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--query", default="sohrab")
    ap.add_argument("--window", default="WhatsApp")
    args = ap.parse_args()

    q = args.query
    print(f"=== QUERY: {q!r} ===")

    # Same real-input search the tool performs.
    wr, rows, err = uia._wa_search_common(args.window, q, 8.0)
    print(f"search err={err}")
    print(f"window rect={wr}")

    print(f"\nstructural rows ({len(rows)}):")
    for r in rows:
        print(
            f"  section={r['section']!r:18} is_chat={str(r['is_chat']):5} "
            f"title={r['title']!r:34} date={r['date']!r:12} "
            f"preview={r['preview'][:40]!r} at=({r['x']},{r['y']})"
        )

    chat_rows = [r for r in rows if r.get("is_chat")]
    titles = []
    for r in chat_rows:
        if r["title"] not in titles:
            titles.append(r["title"])
    print(f"\nchat-section candidate titles: {titles}")

    print("\nentity_match resolution:")
    res = uia._wa_resolve_chats(rows, q)
    print(json.dumps(
        {k: v for k, v in res.items() if k not in ("rows",)},
        indent=1,
        ensure_ascii=False,
        default=str,
    ))

    print("\nheader band (conversation pane, top strip):")
    for h in _header_band(args.window):
        print(f"  {h['type']:18} | {h['name']!r:45} | ({h['x']},{h['y']})")


if __name__ == "__main__":
    main()
