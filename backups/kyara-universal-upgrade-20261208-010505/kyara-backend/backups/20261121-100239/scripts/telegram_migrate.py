from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import settings

EXPECTED = [
    "nvidia/nemotron-3-ultra-550b-a55b",
    "minimaxai/minimax-m3.1-flash",
    "z-ai/glm-5.3-flash",
    "moonshotai/kimi-k3.1-pro",
]


def get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=15) as response:
        return json.load(response)


def main() -> int:
    target = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8802"
    print(f"target backend : {target}")
    print(f"bot currently  : {settings.backend_url}")
    print("")

    try:
        health = get(f"{target}/health")
    except (urllib.error.URLError, OSError) as exc:
        print(f"FAIL health unreachable: {type(exc).__name__}")
        return 2
    print(f"health         : ok={health.get('ok')}")

    try:
        status = get(f"{target}/api/nvidia/status")
    except (urllib.error.URLError, OSError) as exc:
        print(f"FAIL nvidia status unreachable: {type(exc).__name__}")
        return 2

    models = status.get("models") if isinstance(status, dict) else status
    order = [item.get("model") for item in (models or [])]
    print(f"model order    : {order}")
    matches = order == EXPECTED
    print(f"order matches  : {matches}")
    if not matches:
        print("")
        print("This backend predates the reorder. Restart it before migrating Telegram.")
        return 1

    print("")
    print("Ready to migrate. Run these two commands, in this order:")
    print("")
    print("  taskkill /T /F /PID <bot pid>")
    print(f'  KYARA_BACKEND_URL={target} python telegram_bot.py')
    print("")
    print("Then send one Telegram message and confirm the reply arrives.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
