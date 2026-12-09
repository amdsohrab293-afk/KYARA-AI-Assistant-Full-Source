"""Universal semantic layer regression: exact user examples, references,
phonetic rescue, cross-app routing, and placeholder safety."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fastpath

PASS = 0
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS
    if ok:
        PASS += 1
    else:
        FAIL.append(f"{name}: {detail}")


def wa(msg: str, contact: str, message: str) -> None:
    intents = fastpath.match(msg) or []
    play = next((i for i in intents if i.tool == "pc_whatsapp_send"), None)
    if play is None:
        check(msg[:44], False, f"no pc_whatsapp_send in {[i.tool for i in intents]}")
        return
    got_c = (play.arguments.get("contact") or "").strip().lower()
    got_m = (play.arguments.get("message") or "").strip().lower().rstrip(".,!").strip()
    check(
        msg[:44],
        got_c == contact.lower() and got_m == message.lower(),
        f"contact={got_c!r} message={got_m!r}",
    )


# 1. exact reported failures
wa("Open WhatsApp and send Hi message to name of contact Sohrab.", "Sohrab", "Hi")
wa("WhatsApp open karo WhatsApp Sohrab naam ke contact par Hi likhkar send karo.", "Sohrab", "Hi")
wa("Sohrab naam ke contact par hello likhkar send karo", "Sohrab", "hello")
wa("Open WhatsApp and send Hi to Sohrab", "Sohrab", "Hi")
wa("WhatsApp Sohrab ko Hi send karo", "Sohrab", "Hi")
wa("WhatsApp open karo, Sohrab ko Hi send karo", "Sohrab", "Hi")
wa("WhatsApp open karo aur Sohrab ko Hi bhejo", "Sohrab", "Hi")
wa("Sohrab ko hay bhejo", "Sohrab", "Hi")  # phonetic rescue

# 2. reference resolution via context
wa_ctx = {"whatsapp_contact": "Sohrab"}
intents = fastpath.match("Usko ek message bhejo ki main 10 minute mein aa raha hoon", wa_ctx) or []
play = next((i for i in intents if i.tool == "pc_whatsapp_send"), None)
check(
    "usko -> last contact",
    play is not None
    and (play.arguments.get("contact") or "").lower() == "sohrab"
    and "aa raha hoon" in (play.arguments.get("message") or ""),
    f"{play and play.arguments}",
)

# 3. no-invention: pronoun without context must NOT guess
intents = fastpath.match("Usko ek message bhejo ki main aa raha hoon", {}) or []
check(
    "usko without context -> no whatsapp intent",
    all(i.tool != "pc_whatsapp_send" for i in intents),
    f"{[i.tool for i in intents]}",
)

# 4. placeholder safety preserved: contentless body must not route to send
intents = fastpath.match("Sohrab ko message bhejo") or []
check("placeholder body -> no auto send", all(i.tool != "pc_whatsapp_send" for i in intents), "")

# 5. cross-app routing still intact
routes = [
    ("Open YouTube and play relaxing music", "pc_youtube_play"),
    ("YouTube wala tab band kar do", "pc_browser"),
    ("close that tab", "pc_browser"),
    ("Open Calculator", "pc_open_first"),
]
for msg, tool in routes:
    intents = fastpath.match(msg) or []
    check(f"route {msg[:36]}", any(i.tool == tool for i in intents), f"{[i.tool for i in intents]}")

# 6. no send without explicit intent stays true
intents = fastpath.match("WhatsApp open karo") or []
check("bare open -> no send", all(i.tool != "pc_whatsapp_send" for i in intents), f"{[i.tool for i in intents]}")

print(f"semantics: {PASS}/{PASS + len(FAIL)} checks passed")
for f in FAIL:
    print("FAIL", f)
