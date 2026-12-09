"""Regression: explicit-instruction auto-send carve-out and WhatsApp compose gates.

Mocked only: no real WhatsApp, network or broker is touched.
"""
from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import policy  # noqa: E402
import tools  # noqa: E402

_CHECKS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _CHECKS.append((bool(ok), name, str(detail)[:160]))
    print(("PASS" if ok else "FAIL"), name, detail)


# ---------------------------------------------------------------- intent ---
def test_intent() -> None:
    cases_true = [
        "send hello to Panoti on whatsapp",
        "whatsapp kholo, amit ko search karo, likho ki main aaj late aaunga, aur bhej do",
        "Panoti ko message bhejo",
        "amit ko send kar do ki meeting hai",
        "forward this video to Papa",
        "whatsapp par bhej do",
    ]
    cases_false = [
        "",
        "what is photosynthesis",
        "likho ki hello, par bhejo mat",
        "whatsapp mein message mat bhejo",
        "bhejo mat abhi",
        "don't send anything to anyone",
        "draft a message to Panoti saying hi",
    ]
    for text in cases_true:
        policy.note_user_instruction(text)
        check(f"intent true: {text[:40]}", policy.has_explicit_send_intent())
    for text in cases_false:
        policy.note_user_instruction(text)
        check(f"intent false: {text[:40]}", not policy.has_explicit_send_intent())
    policy._INSTRUCTION["ts"] = 0.0
    check("intent expires with stale context", not policy.has_explicit_send_intent())
    policy.note_user_instruction("bhej do")


# ------------------------------------------------------------------- gate ---
class _StubBroker:
    def __init__(self) -> None:
        self.requested: list[str] = []

    async def request(self, name, arguments, description=""):
        self.requested.append(name)
        return "tok"

    async def wait(self, token):
        return self.approve


async def test_gate() -> None:
    broker = _StubBroker()
    broker.approve = True
    calls: list[dict] = []

    def fake_uia(payload: dict, timeout: float = 75.0):
        calls.append(payload)
        return {"ok": True, "sent": True, "sent_verified": True, "message": "sent"}

    from config import settings as cfg

    fake_settings = types.SimpleNamespace(**vars(cfg))
    fake_settings.tools_allow_side_effects = True

    with patch.object(tools, "_uia_subprocess", fake_uia), \
         patch.object(tools.approval_broker, "request", broker.request), \
         patch.object(tools.approval_broker, "wait", broker.wait), \
         patch.object(tools, "settings", fake_settings):
        tools._SEND_LEDGER.clear()

        policy.note_user_instruction("whatsapp pe amit ko bhej do ki hello")
        r1 = await tools.execute("pc_whatsapp_send", {"contact": "Amit", "message": "hello"})
        check("explicit instruction sends without approval card", not broker.requested and len(calls) == 1, f"requested={broker.requested}")

        r2 = await tools.execute("pc_whatsapp_send", {"contact": "Amit", "message": "hello"})
        check("duplicate identical send is blocked", len(calls) == 1 and r2.ok, f"calls={len(calls)}")
        check("duplicate flagged already_sent", '"already_sent": true' in r2.content)

        broker.requested.clear()
        fake_settings.tools_auto_approve = False
        policy.note_user_instruction("likho ki hello, par bhejo mat")
        r3 = await tools.execute("pc_whatsapp_send", {"contact": "B", "message": "yo"})
        check("negated instruction parks in gate mode", len(broker.requested) == 1, str(broker.requested))

        broker.requested.clear()
        policy.note_user_instruction("draft a message to Panoti")
        calls.clear()
        r3c = await tools.execute("pc_whatsapp_compose", {"contact": "P", "message": "x"})
        check("compose dispatches draft-only (send=False in payload)", r3c.ok and calls and calls[-1].get("send") is False, str(calls[-1])[:90] if calls else "no call")
        check("compose attempt did not send", all(p.get("send") is False for p in calls))

        broker.requested.clear()
        policy.note_user_instruction("bhej do")
        await tools.execute("pc_whatsapp_menu", {"contact": "P"})
        check("menu opens automatically (routine UI, no send)", len(broker.requested) == 0)

        broker.requested.clear()
        broker.approve = False
        r4 = await tools.execute("pc_system", {"action": "shutdown"})
        check("other sensitive tools still require approval in gate mode", len(broker.requested) == 1 and not r4.ok)
        broker.approve = True
        fake_settings.tools_auto_approve = True

        broker.requested.clear()
        calls.clear()
        await tools.execute("pc_whatsapp_menu", {"contact": "P"})
        check("auto-approve executes without parking (default mode)", not broker.requested and len(calls) == 1, f"requested={broker.requested}")


# ------------------------------------------------------------ apps_auto ---
def _fake_uia_module(flow: dict) -> types.SimpleNamespace:
    calls: list[str] = []

    async def click(title, name, kind=None, timeout=6.0):
        calls.append(f"click:{name}")
        return {"ok": True, "message": "clicked"}

    async def type_text(title, value, timeout=6.0):
        calls.append(f"type:{value}")
        return {"ok": True, "message": "typed"}

    async def keys(title, value, timeout=6.0):
        calls.append(f"keys:{value}")
        if "Enter" in value:
            flow["_enter"] = True
        return {"ok": True, "message": "key"}

    async def composer_value(title, timeout=6.0):
        # Mirrors the real composer: the text sits in the box until Enter sends
        # it; after the send the box is empty. Before any Enter the stub reports
        # the value as unreadable so the compose check keeps using the window
        # readback, exactly like the pre-composer_value behavior.
        calls.append("composer_value")
        if flow.get("_enter"):
            return {"ok": True, "value": ""}
        return {"ok": False, "value": None}

    async def locate(title, name, kind=None, timeout=6.0, limit=20, y_min=None, y_max=None):
        calls.append(f"locate:{name}")
        def banded(matches):
            out = []
            for m in matches:
                cy = (m.get("rect") or {}).get("center_y")
                if y_min is not None and (cy is None or cy < y_min):
                    continue
                if y_max is not None and (cy is None or cy > y_max):
                    continue
                out.append(m)
            return out
        if name == "Type a message":
            if flow.get("header_missing"):
                # Chat never actually opens in this scenario: no composer at the
                # pre-check (before search) nor at the header-fallback check.
                return {"matches": []}
            return {"matches": [{"located": True, "name": f"Type a message to {flow.get('contact', 'Panoti')}", "type": "Edit", "rect": {"center_x": 700, "center_y": 690}}]}
        if flow.get("header_missing"):
            if not flow.get("_row_done"):
                flow["_row_done"] = True
                return {"matches": banded([{"located": True, "name": name, "type": "DataItem", "rect": {"center_x": 200, "center_y": 223}}])}
            return {"matches": []}
        hits = flow.get("header_hits", [{"located": True, "name": name, "type": "DataItem", "rect": {"center_x": 200, "center_y": 223}}])
        return {"matches": banded(hits)}

    async def read(title, limit=40, timeout=6.0):
        calls.append("read")
        if flow.get("read_text") is None:
            return {"text": []}
        return {"text": flow["read_text"]}

    async def focus(title, timeout=6.0):
        return {"ok": True, "message": "focused"}

    async def window_rect(title, timeout=6.0):
        return {"left": 0, "top": 0, "right": 1382, "bottom": 744}

    async def search_pick(title, person, timeout=6.0):
        calls.append(f"search_pick:{person}")
        if flow.get("pick_fails"):
            return {"ok": False, "message": "no visible result row"}
        return {"ok": True, "message": f"opened {person!r} chat from search results", "picked": "down_enter"}

    async def set_clipboard(text):
        calls.append(f"clipboard:{len(text)}")
        return {"ok": True, "message": "clipboard set"}

    async def real_press(title, combo, timeout=6.0):
        calls.append(f"real_press:{combo}")
        return {"ok": True, "message": f"sent {combo}"}

    return types.SimpleNamespace(click=click, type_text=type_text, keys=keys, composer_value=composer_value, locate=locate, read=read, focus=focus, window_rect=window_rect, search_pick=search_pick, set_clipboard=set_clipboard, real_press=real_press), calls


async def test_compose_gates() -> None:
    import apps_auto

    async def found(title, timeout):
        return {"title": "WhatsApp"}

    with patch.object(apps_auto, "_find_window", found), \
         patch.object(apps_auto, "_nudge_accessibility", _async_true):
        good, _ = _fake_uia_module({"read_text": ["Panoti", "hello world"]})
        with patch.object(apps_auto, "uia", good):
            out = await apps_auto.whatsapp_compose("Panoti", "hello world", send=True)
            check("verified compose sends", out.get("ok") and out.get("sent") is True and out.get("sent_verified") is True, out.get("message", ""))

        missing, calls_missing = _fake_uia_module({"header_missing": True, "pick_fails": True})
        apps_auto._LAST_CHAT.update({"contact": "", "ts": 0.0, "window": ""})
        with patch.object(apps_auto, "uia", missing):
            out = await apps_auto.whatsapp_compose("Panoti", "hello world", send=True)
            check("unverified chat header aborts before typing", not out.get("ok") and out.get("step") == "contact_pick", out.get("message", ""))
            check("nothing typed when header unverified", not any(c.startswith("type:hello") for c in calls_missing))

        bad, calls_bad = _fake_uia_module({"read_text": ["unrelated screen content"]})
        with patch.object(apps_auto, "uia", bad):
            out = await apps_auto.whatsapp_compose("Panoti", "hello world", send=True)
            check("unverified composer text never sends", not out.get("ok") and out.get("step") == "compose_verify", out.get("message", ""))
            check("no Enter pressed when text unverified", not any(c.startswith("keys:{Enter}") for c in calls_bad))

        draft, _ = _fake_uia_module({"read_text": ["Panoti", "hello world"]})
        with patch.object(apps_auto, "uia", draft):
            out = await apps_auto.whatsapp_compose("Panoti", "hello world", send=False)
            check("draft mode types but never sends", out.get("ok") and out.get("sent") is False)


def test_recipient_parsing() -> None:
    """Regression: app-open clauses must never leak into the recipient name,
    and search-row PREVIEW text must never become a candidate contact name."""
    import fastpath
    import semantics

    for message, want_contact, want_msg in [
        ("WhatsApp kholo aur Sohrab ko Hi bhejo", "sohrab", "hi"),
        ("WhatsApp kholiye aur Sohrab ko Hi bhejo", "sohrab", "hi"),
        ("WhatsApp khol dijiye aur Rahul ko hello bhejo", "rahul", "hello"),
        ("WhatsApp open karo aur Rahul ko hello bhejo", "rahul", "hello"),
        ("WhatsApp kholiye, phir Sohrab ko message bhejo", "sohrab", None),
        ("Sohrab ko message bhejo ki main aa raha hoon",
         "sohrab", "main aa raha hoon"),
    ]:
        norm, _ = semantics.normalize(message, {})
        intents = fastpath.match(message) or []
        play = next((i for i in intents if i.tool == "pc_whatsapp_send"), None)
        leak = ("kholo", "kholiye", "khol", "aur", "phir", "dijiye", "kijiye", "open")
        # want_msg=None means the body is a placeholder ("message bhejo"): the
        # CORRECT outcome is no fastpath send at all — the model loop asks what
        # to send. Any parsed intent here would be a literal-body bug.
        if want_msg is None:
            ok = play is None
        else:
            blob = str(play.arguments).lower() if play else ""
            ok = (
                play is not None
                and str(play.arguments.get("contact", "")).lower() == want_contact
                and want_msg in str(play.arguments.get("message", "")).lower()
                and not any(w in blob for w in leak)
            )
        check(f"recipient clean: {message[:38]!r}", ok,
              f"norm={norm!r} args={play.arguments if play else None}")

    # A misleading message PREVIEW containing 'Sohrab' must never surface
    # 'Sohrab' as a candidate name for a different query, and the candidate
    # name from a row must be the chat title, not preview text.
    import uia

    rows = [
        (10, 300, "Panoti 8:46 am Sohrab ko reply kiya tha"),
        (11, 340, "Ravi 9:02 am Sohrab called yesterday"),
    ]
    picked = uia._wa_filter_rows(rows, "Panoti")
    check(
        "preview text never becomes contact name",
        set(picked) == {"panoti"} and "sohrab" not in " ".join(picked).lower(),
        f"picked={picked}",
    )
    check(
        "preview-only row never matches query on preview",
        uia._wa_filter_rows(rows, "called yesterday") == {},
        f"picked={uia._wa_filter_rows(rows, 'called yesterday')}",
    )


async def _async_true(window_title: str, timeout: float = 8.0) -> bool:
    return True


def main() -> int:
    test_intent()
    test_recipient_parsing()
    asyncio.run(test_gate())
    asyncio.run(test_compose_gates())
    failed = [c for c in _CHECKS if not c[0]]
    print(f"\n{len(_CHECKS) - len(failed)}/{len(_CHECKS)} auto-send checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
