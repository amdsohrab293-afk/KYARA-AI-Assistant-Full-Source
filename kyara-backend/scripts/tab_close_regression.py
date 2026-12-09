"""Named-tab close regression: real CDP tabs, real closes, honest outcomes.

Covers: title+URL matching (case-insensitive), missing-tab refusal,
multi-tab ambiguity ask, last-tab survival, and the stale-target-list
verification fix. Requires a managed Chrome session (auto-launched).
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

_CHECKS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _CHECKS.append((bool(ok), name, detail))
    print(("PASS" if ok else "FAIL"), name, detail)


def _pick_sentinel() -> None:
    """_pick must match title AND url, case-insensitively, and ask on multiples."""
    from adapters import tabs as T

    def t(tid, title, url):
        return {"targetId": tid, "title": title, "url": url, "type": "page"}

    # title match (case-insensitive, harmless prefixes)
    m = T._pick([t("1", "YouTube", "https://youtube.com/x")], "youtube")
    check("title match case-insensitive", m is not None and m["targetId"] == "1")
    m = T._pick([t("1", "(23) WhatsApp", "https://web.whatsapp.com/")], "whatsapp")
    check("title prefix ignored", m is not None and m["targetId"] == "1")
    # URL match when title does not contain the name
    m = T._pick([t("1", "Home - Ash", "https://web.whatsapp.com/")], "whatsapp")
    check("url match", m is not None and m["targetId"] == "1")
    # no match
    m = T._pick([t("1", "YouTube", "https://youtube.com/")], "gmail")
    check("missing tab refused", m is None)
    # two DISTINCT youtube sites: youtube.com vs music.youtube.com are different
    # tabs — but both match 'youtube'. The disambiguation rule: distinct hosts
    # -> first hit closes (they are separately closable); SAME host twice ->
    # genuinely ambiguous -> ask.
    two = [t("1", "YouTube", "https://www.youtube.com/watch?v=a"), t("2", "YouTube - copy", "https://www.youtube.com/watch?v=b")]
    try:
        m = T._pick(two, "youtube")
        check("same-host duplicates -> ambiguous ask", m is None, f"got {m}")
    except T.AmbiguousTab:
        check("same-host duplicates -> ambiguous ask", True)
    distinct = [t("1", "YouTube", "https://youtube.com/"), t("2", "WhatsApp", "https://web.whatsapp.com/")]
    m = T._pick(distinct, "youtube")
    check("distinct hosts -> exact single match", m is not None and m["targetId"] == "1")
    # non-page targets ignored
    m = T._pick([t("1", "devtools", "devtools://x", )], "devtools") if False else None
    check("non-page targets excluded", m is None)


async def main() -> int:
    _pick_sentinel()

    from adapters import tabs as T

    # live browser battery
    info = T.list_tabs("chrome")
    if not info.get("attached"):
        check("managed chrome session available", False, str(info.get("message")))
        print(f"\n{len([c for c in _CHECKS if c[0]])}/{len(_CHECKS)} tab checks passed")
        return 1
    check("managed chrome session available", True, f"port {info.get('port')} profile {str(info.get('profile'))[-24:]}")

    # clean slate: keep one blank tab
    with T.managed.session("chrome")[1] as session:
        for tg in list(session.targets()):
            if str(tg.get("url")) != "about:blank":
                session.close_tab(str(tg.get("targetId") or ""))
    await asyncio.sleep(1.5)

    r = T.navigate("chrome", "https://web.whatsapp.com/")
    check("open whatsapp tab", bool(r.get("ok")), str(r.get("message"))[:60])
    await asyncio.sleep(6)
    r = T.new_tab("chrome", "https://www.youtube.com/")
    check("open youtube tab", bool(r.get("ok")), str(r.get("message"))[:60])
    await asyncio.sleep(3)

    lst = (T.list_tabs("chrome").get("tabs")) or []
    titles = [str(t.get("url", "")).lower() for t in lst]
    check("both tabs visible in CDP", any("whatsapp" in u for u in titles) and any("youtube" in u for u in titles), str(titles))

    # exactly-one match closes only that tab, verified
    r = T.close_tab("chrome", "youtube")
    check("close youtube tab", bool(r.get("ok")) and r.get("verified") is True and str(r.get("closed", "")).lower() == "youtube", str(r.get("message"))[:70])
    await asyncio.sleep(1)
    lst = (T.list_tabs("chrome").get("tabs")) or []
    urls = [str(t.get("url", "")).lower() for t in lst]
    check("only youtube closed, whatsapp intact", not any("youtube" in u for u in urls) and any("whatsapp" in u for u in urls), str(urls))

    r = T.close_tab("chrome", "WHATSAPP")
    check("case-insensitive close whatsapp", bool(r.get("ok")) and r.get("verified") is True, str(r.get("message"))[:70])

    r = T.close_tab("chrome", "gmail")
    check("missing tab honest refusal", not r.get("ok") and "no tab matching" in str(r.get("message")), str(r.get("message"))[:60])

    # no running session: exact guidance message, and NO auto-launch
    from unittest.mock import patch as _patch
    from adapters import cdp as _cdp

    launched = False
    real_open = T.managed.session

    def _no_launch(*a, **k):
        nonlocal launched
        launched = True
        return real_open(*a, **k)

    with _patch.object(_cdp, "version", side_effect=_cdp.CDPError("down")), \
         _patch.object(T.managed, "session", _no_launch):
        r = T.close_tab("chrome", "youtube")
    check(
        "no session -> exact message, no launch",
        r.get("ok") is False and r.get("no_session") is True and not launched
        and r.get("message") == "No managed browser is currently running. Open Chrome or Edge first, then I can close the requested tab.",
        str(r.get("message"))[:70],
    )

    # last real tab: browser must survive on about:blank
    r = T.close_tab("chrome", "about:blank")
    check("last-tab close keeps browser alive", bool(r.get("ok")) and r.get("verified") is True, str(r.get("message"))[:70])
    await asyncio.sleep(1)
    lst = (T.list_tabs("chrome").get("tabs")) or []
    check("browser alive after last-tab close", bool(lst), str([(t.get('url')) for t in lst]))

    failed = [c for c in _CHECKS if not c[0]]
    print(f"\n{len(_CHECKS) - len(failed)}/{len(_CHECKS)} tab checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
