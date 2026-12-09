"""Start and health-check both Kyara Backend and Frontend (UI) servers.

Usage:
    python scripts/start_kyara.py [--status] [--stop]
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = ROOT
FRONTEND_DIR = ROOT.parent / "jarvis-ui"
BACKEND_URL = os.environ.get("KYARA_BACKEND_URL", "http://127.0.0.1:8787")
FRONTEND_URL = os.environ.get("KYARA_FRONTEND_URL", "http://127.0.0.1:7865")


def check_url(url: str, timeout: float = 2.0) -> tuple[bool, str]:
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200, f"HTTP {resp.status}"
    except urllib.error.HTTPError as e:
        return True, f"HTTP {e.code}"
    except Exception as e:
        return False, str(e)


def is_backend_online() -> bool:
    ok, _ = check_url(f"{BACKEND_URL}/health")
    return ok


def is_frontend_online() -> bool:
    ok, _ = check_url(f"{FRONTEND_URL}/ui/health")
    if not ok:
        ok, _ = check_url(f"{FRONTEND_URL}/")
    return ok


def start_backend() -> subprocess.Popen:
    print(f"Starting Kyara Backend on {BACKEND_URL} ...", flush=True)
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    proc = subprocess.Popen(
        [sys.executable, "app.py"],
        cwd=str(BACKEND_DIR),
        env=env,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0,
    )
    return proc


def start_frontend() -> subprocess.Popen:
    print(f"Starting Kyara UI Server on {FRONTEND_URL} ...", flush=True)
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    proc = subprocess.Popen(
        [sys.executable, "server.py"],
        cwd=str(FRONTEND_DIR),
        env=env,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0,
    )
    return proc


def main() -> int:
    args = sys.argv[1:]
    if "--status" in args:
        b_ok = is_backend_online()
        f_ok = is_frontend_online()
        print(f"Backend  ({BACKEND_URL}):  {'ONLINE' if b_ok else 'OFFLINE'}")
        print(f"Frontend ({FRONTEND_URL}): {'ONLINE' if f_ok else 'OFFLINE'}")
        return 0 if (b_ok and f_ok) else 1

    print("============================================================")
    print("KYARA SYSTEM STARTUP & HEALTH CHECK")
    print("============================================================")

    # 1. Backend Check / Start
    if is_backend_online():
        print(f"[OK] Backend is already running on {BACKEND_URL}")
    else:
        start_backend()
        deadline = time.monotonic() + 25.0
        while time.monotonic() < deadline:
            time.sleep(0.5)
            if is_backend_online():
                print(f"[OK] Backend successfully started on {BACKEND_URL}")
                break
        else:
            print(f"[FAIL] Backend did not respond at {BACKEND_URL} within 25s", file=sys.stderr)
            return 1

    # 2. Frontend Check / Start
    if is_frontend_online():
        print(f"[OK] Frontend UI is already running on {FRONTEND_URL}")
    else:
        start_frontend()
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            time.sleep(0.5)
            if is_frontend_online():
                print(f"[OK] Frontend UI successfully started on {FRONTEND_URL}")
                break
        else:
            print(f"[FAIL] Frontend UI did not respond at {FRONTEND_URL} within 8s", file=sys.stderr)
            return 1

    print("============================================================")
    print(f"Kyara is ready!")
    print(f"  Frontend UI:  {FRONTEND_URL}")
    print(f"  Backend API:  {BACKEND_URL}")
    print("============================================================")
    return 0


if __name__ == "__main__":
    sys.exit(main())
