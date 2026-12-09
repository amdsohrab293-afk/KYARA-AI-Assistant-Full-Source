"""Research engine regression tests: mocked pipeline + parsing units."""

from __future__ import annotations

import asyncio
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import research  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"PASS {name}")
    else:
        FAIL += 1
        print(f"FAIL {name} {detail}")


DDG_HTML = (
    '<html><body><div class="result">'
    '<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fgandhi">Mohandas K. Gandhi - Britannica</a>'
    '<a class="result__a" href="https://example.com/page">Direct Result</a>'
    '<a class="result__a" href="/l/?uddg=https%3A%2F%2Fwww.gov.in%2Fdoc">GOV Page</a>'
    "</div></body></html>"
)

PAGE_HTML = "<html><head><title>Test Page</title></head><body><script>ignore()</script><p>Real visible content about Gandhi.</p></body></html>"


def test_clean_url() -> None:
    check("clean uddg redirect", research._clean_url("//duckduckgo.com/l/?uddg=https%3A%2F%2Fa.org%2Fx") == "https://a.org/x")
    check("clean direct", research._clean_url("https://a.org/x") == "https://a.org/x")
    check("clean protocol-relative", research._clean_url("//a.org/x") == "https://a.org/x")
    check("clean junk rejected", research._clean_url("javascript:void(0)") == "")


def test_result_parser() -> None:
    parser = research._Results()
    parser.feed(DDG_HTML)
    urls = [r["url"] for r in parser.results]
    check("ddg parse count", len(parser.results) == 3, str(urls))
    check("ddg first url", urls and urls[0] == "https://example.org/gandhi", str(urls[:1]))
    check("ddg titles", parser.results[0]["title"].startswith("Mohandas"), parser.results[0]["title"] if parser.results else "")


def test_page_parser() -> None:
    parser = research._PageText()
    parser.feed(PAGE_HTML)
    check("page title", parser.title.strip() == "Test Page", parser.title)
    text = " ".join(parser.parts)
    check("page text drops scripts", "ignore()" not in text and "Real visible content" in text, text[:60])


def test_parse_plan() -> None:
    reply = "1. What did Gandhi study in London?\n2. When did he return to India?\nSure, here is a plan"
    plan = research.parse_plan(reply, 4)
    check("plan extracts questions", len(plan) == 2, str(plan))
    check("plan drops preamble", all(not p.lower().startswith("sure") for p in plan), str(plan))
    check("plan empty fallback", research.parse_plan("", 4) == [])


def test_mocked_run(tmp: Path) -> None:
    saved_search = research.search_web
    saved_read = research.read_page
    import nvidia_router
    from config import settings

    router_enabled = nvidia_router.router.enabled
    nvidia_router.router._slots = []
    saved_dir = settings.research_dir
    object.__setattr__(settings, "research_dir", tmp)

    async def fake_search(query: str, limit: int, timeout: float) -> list[dict[str, str]]:
        return [{"title": "T " + query[:6], "url": "https://example.org/" + query.replace(" ", "-")[:12],
                 "domain": "example.org"}][:limit]

    async def fake_read(url: str, timeout: float, max_chars: int) -> dict:
        if "bad" in url:
            return {"ok": False, "url": url, "error": "HTTP 404"}
        return {"ok": True, "url": url, "final_url": url, "title": "Page " + url[-6:],
                "text": "Fact one about the topic. " * 30}

    research.search_web = fake_search
    research.read_page = fake_read
    stages: list[str] = []
    try:
        record = asyncio.run(research.run_research("test question about topic", "quick", lambda s, d: stages.append(s)))
    finally:
        research.search_web = saved_search
        research.read_page = saved_read
        object.__setattr__(settings, "research_dir", saved_dir)
        nvidia_router.router._slots = [] if not router_enabled else nvidia_router.router._slots
    check("mocked run no-model honest", "could not produce a report" in record["report"], record["report"][:60])
    check("mocked run sources read", len(record["sources"]) >= 1, str(len(record["sources"])))
    check("mocked stages sequence", stages[:3] == ["plan", "search", "read"], str(stages[:4]))
    check("mocked budget quick", record["searches"] <= 3 and record["pages"] <= 4, f"s={record['searches']} p={record['pages']}")
    check("mocked record saved", (tmp / f"{record['id']}.json").exists())


def test_classifier() -> None:
    import router_mode

    cases = [
        ("What is photosynthesis?", "normal"),
        ("Hello Kyara", "normal"),
        ("Design a complete architecture for my AI assistant.", "focus"),
        ("Research the latest AI voice cloning technologies and compare pricing", "research"),
        ("What is the latest news about OpenAI?", "research"),
        ("Translate good morning to Hindi", "normal"),
        ("What is 2+2?", "normal"),
    ]
    for msg, expected in cases:
        check(f"classify {expected}: {msg[:34]}", router_mode.classify(msg) == expected, router_mode.classify(msg))
    check("followup detection", router_mode.is_followup("and what about the moon?"))
    check("not followup", not router_mode.is_followup("What is photosynthesis?"))
    check("followup only after research", router_mode.classify("and the moon?", last_research=True) == "research")


def test_sources_clean() -> None:
    from research import _source_list

    notes = [
        {"title": "AI Voice", "domain": "example.com", "url": "https://example.com/a", "verified": True},
        {"title": "AI Voice", "domain": "example.com", "url": "https://example.com/a", "verified": True},
        {"title": "", "domain": "dup.org", "url": "https://dup.org/x", "verified": False},
    ]
    srcs = _source_list(notes)
    check("sources deduped", len(srcs) == 2, str(len(srcs)))
    check("sources renumbered", [s["n"] for s in srcs] == [1, 2])
    check("domain fallback label", srcs[1]["title"] == "" and srcs[1]["domain"] == "dup.org")


def test_relay_saved() -> None:
    rid = "testsave01"
    from config import settings

    settings.research_dir.mkdir(parents=True, exist_ok=True)
    (settings.research_dir / f"{rid}.json").write_text('{"id":"testsave01","notes":[{"url":"u"}],"report":"r"}', encoding="utf-8")
    loaded = research.load_report(rid)
    check("report reloads", loaded.get("id") == "testsave01" and loaded.get("notes"), str(loaded)[:40])
    check("missing report empty", research.load_report("nope0000") == {})
    (settings.research_dir / f"{rid}.json").unlink()


def main() -> int:
    global PASS, FAIL
    tmp = Path(tempfile.mkdtemp(prefix="kyara-research-"))
    test_mocked_run(tmp)
    test_classifier()
    test_sources_clean()
    test_relay_saved()
    print(f"{PASS}/{PASS + FAIL} research checks passed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
