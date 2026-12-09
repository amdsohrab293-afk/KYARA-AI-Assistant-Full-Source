"""Kyara background service: start, monitor, and auto-recover both servers.

Usage:
    python kyara_service.py              # Start and monitor (foreground)
    python kyara_service.py --start      # Same as above
    python kyara_service.py --stop       # Stop both servers
    python kyara_service.py --status     # Show status and exit
    python kyara_service.py --once       # Start servers, check health, exit (no watchdog)

This script is intended to be called from Task Scheduler at user logon.
It runs indefinitely, polling server health and restarting as needed.
"""

from __future__ import annotations

import ctypes
import datetime as _dt
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# ── paths ──────────────────────────────────────────────────────────────
ROOT = Path(__file__).resolve().parent.parent          # kyara-backend/
FRONTEND_DIR = ROOT.parent / "jarvis-ui"
LOG_DIR = ROOT / "logs" / "service"
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "kyara_service.log"
PID_FILE = LOG_DIR / "kyara_service.pid"

PYTHON = sys.executable
BACKEND_HOST = "127.0.0.1"
BACKEND_PORT = 8787
FRONTEND_PORT = 7865
BACKEND_HEALTH = f"http://{BACKEND_HOST}:{BACKEND_PORT}/health"
FRONTEND_HEALTH = f"http://{BACKEND_HOST}:{FRONTEND_PORT}/ui/health"
FRONTEND_FALLBACK = f"http://{BACKEND_HOST}:{FRONTEND_PORT}/"

# ── timing ─────────────────────────────────────────────────────────────
BACKEND_START_TIMEOUT = 30          # seconds to wait for backend to respond
FRONTEND_START_TIMEOUT = 12         # seconds to wait for frontend to respond
HEALTH_INTERVAL = 15                # seconds between health checks
MAX_CONSECUTIVE_FAILURES = 5        # stop restarting after this many rapid failures
FAILURE_WINDOW = 120                # seconds - failures within this window count
STARTUP_DELAY = 5                   # seconds to wait before first start (for logon)


# ── logging ────────────────────────────────────────────────────────────
def log(msg: str, *, level: str = "INFO") -> None:
    ts = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] [{level}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ── health checks ─────────────────────────────────────────────────────
def _check(url: str, timeout: float = 3.0) -> bool:
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except urllib.error.HTTPError:
        return True          # server is up, just returned a non-200
    except Exception:
        return False


def backend_alive() -> bool:
    return _check(BACKEND_HEALTH)


def frontend_alive() -> bool:
    return _check(FRONTEND_HEALTH) or _check(FRONTEND_FALLBACK)


# ── process management ────────────────────────────────────────────────
def _find_pid_on_port(port: int) -> int | None:
    """Find the PID listening on the given port (Windows)."""
    try:
        out = subprocess.check_output(
            ["netstat", "-ano"], text=True, timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 5 and f":{port}" in parts[1] and "LISTEN" in parts[3]:
                return int(parts[4])
    except Exception:
        pass
    return None


def _is_process_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


_backend_proc: subprocess.Popen | None = None
_frontend_proc: subprocess.Popen | None = None


def start_backend() -> bool:
    global _backend_proc
    existing = _find_pid_on_port(BACKEND_PORT)
    if existing and _is_process_alive(existing):
        log(f"Backend already running (PID {existing})")
        return True

    log("Starting backend (app.py) ...")
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    try:
        _backend_proc = subprocess.Popen(
            [PYTHON, "app.py"],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=(
                subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            ),
        )
    except Exception as exc:
        log(f"Failed to start backend: {exc}", level="ERROR")
        return False

    deadline = time.monotonic() + BACKEND_START_TIMEOUT
    while time.monotonic() < deadline:
        time.sleep(1)
        if backend_alive():
            pid = _find_pid_on_port(BACKEND_PORT) or (_backend_proc.pid if _backend_proc else "?")
            log(f"Backend started successfully (PID {pid})")
            return True
        if _backend_proc and _backend_proc.poll() is not None:
            log(f"Backend process exited with code {_backend_proc.returncode}", level="ERROR")
            return False

    log(f"Backend did not respond within {BACKEND_START_TIMEOUT}s", level="ERROR")
    return False


def start_frontend() -> bool:
    global _frontend_proc
    existing = _find_pid_on_port(FRONTEND_PORT)
    if existing and _is_process_alive(existing):
        log(f"Frontend already running (PID {existing})")
        return True

    log("Starting frontend (server.py) ...")
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    try:
        _frontend_proc = subprocess.Popen(
            [PYTHON, "server.py"],
            cwd=str(FRONTEND_DIR),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=(
                subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            ),
        )
    except Exception as exc:
        log(f"Failed to start frontend: {exc}", level="ERROR")
        return False

    deadline = time.monotonic() + FRONTEND_START_TIMEOUT
    while time.monotonic() < deadline:
        time.sleep(1)
        if frontend_alive():
            pid = _find_pid_on_port(FRONTEND_PORT) or (_frontend_proc.pid if _frontend_proc else "?")
            log(f"Frontend started successfully (PID {pid})")
            return True
        if _frontend_proc and _frontend_proc.poll() is not None:
            log(f"Frontend process exited with code {_frontend_proc.returncode}", level="ERROR")
            return False

    log(f"Frontend did not respond within {FRONTEND_START_TIMEOUT}s", level="ERROR")
    return False


def stop_server(port: int, name: str) -> None:
    pid = _find_pid_on_port(port)
    if pid:
        log(f"Stopping {name} (PID {pid}) ...")
        try:
            os.kill(pid, signal.SIGTERM)
            time.sleep(2)
            if _is_process_alive(pid):
                os.kill(pid, signal.SIGTERM)
        except Exception as exc:
            log(f"Could not stop {name} PID {pid}: {exc}", level="WARN")
    else:
        log(f"{name} is not running")


def stop_all() -> None:
    stop_server(FRONTEND_PORT, "Frontend")
    stop_server(BACKEND_PORT, "Backend")
    _cleanup_pid()
    log("All servers stopped")


# ── PID file ──────────────────────────────────────────────────────────
def _write_pid() -> None:
    try:
        PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass


def _cleanup_pid() -> None:
    try:
        PID_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def _is_another_service_running() -> bool:
    """Check if another kyara_service.py is already running."""
    if PID_FILE.exists():
        try:
            other_pid = int(PID_FILE.read_text().strip())
            if other_pid != os.getpid() and _is_process_alive(other_pid):
                return True
        except (ValueError, OSError):
            pass
    return False


# ── watchdog loop ─────────────────────────────────────────────────────
def watchdog() -> None:
    """Monitor both servers, restart if one dies.  Stop after repeated rapid failures."""
    failures: list[float] = []

    log("Watchdog started — monitoring backend and frontend")

    while True:
        try:
            time.sleep(HEALTH_INTERVAL)
        except (KeyboardInterrupt, SystemExit):
            log("Watchdog interrupted — shutting down")
            break

        now = time.monotonic()
        # Prune old failures outside the window
        failures = [t for t in failures if now - t < FAILURE_WINDOW]

        b_ok = backend_alive()
        f_ok = frontend_alive()

        if b_ok and f_ok:
            continue

        if not b_ok:
            log("Backend is down — attempting restart", level="WARN")
            if not start_backend():
                failures.append(now)
                log(f"Backend restart failed ({len(failures)}/{MAX_CONSECUTIVE_FAILURES} in window)",
                    level="ERROR")
            else:
                # If backend restarted, frontend proxy might need a moment
                time.sleep(2)
                f_ok = frontend_alive()

        if not f_ok:
            log("Frontend is down — attempting restart", level="WARN")
            if not start_frontend():
                failures.append(now)
                log(f"Frontend restart failed ({len(failures)}/{MAX_CONSECUTIVE_FAILURES} in window)",
                    level="ERROR")

        if len(failures) >= MAX_CONSECUTIVE_FAILURES:
            log(
                f"Stopping watchdog: {MAX_CONSECUTIVE_FAILURES} failures in "
                f"{FAILURE_WINDOW}s — servers may have a permanent issue. "
                f"Check logs and restart manually.",
                level="CRITICAL",
            )
            break

    _cleanup_pid()


# ── entry points ──────────────────────────────────────────────────────
def cmd_status() -> int:
    b = backend_alive()
    f = frontend_alive()
    svc_pid = None
    if PID_FILE.exists():
        try:
            svc_pid = int(PID_FILE.read_text().strip())
            if not _is_process_alive(svc_pid):
                svc_pid = None
        except (ValueError, OSError):
            pass

    bp = _find_pid_on_port(BACKEND_PORT)
    fp = _find_pid_on_port(FRONTEND_PORT)

    print(f"Backend  : {'ONLINE' if b else 'OFFLINE'}" + (f"  (PID {bp})" if bp else ""))
    print(f"Frontend : {'ONLINE' if f else 'OFFLINE'}" + (f"  (PID {fp})" if fp else ""))
    print(f"Watchdog : {'RUNNING' if svc_pid else 'NOT RUNNING'}" + (f"  (PID {svc_pid})" if svc_pid else ""))
    print(f"Log file : {LOG_FILE}")
    return 0 if (b and f) else 1


def cmd_start(once: bool = False) -> int:
    if _is_another_service_running():
        log("Another kyara_service instance is already running — exiting")
        return 0

    _write_pid()
    log("=" * 60)
    log("KYARA SERVICE STARTING")
    log("=" * 60)

    # Small delay for logon startup (network, desktop init)
    if not once and STARTUP_DELAY:
        log(f"Waiting {STARTUP_DELAY}s for system readiness ...")
        time.sleep(STARTUP_DELAY)

    if not start_backend():
        log("STARTUP FAILED: Backend did not come online", level="CRITICAL")
        _cleanup_pid()
        return 1

    if not start_frontend():
        log("STARTUP FAILED: Frontend did not come online", level="CRITICAL")
        _cleanup_pid()
        return 1

    log("=" * 60)
    log(f"Kyara is ready!")
    log(f"  Backend  → http://{BACKEND_HOST}:{BACKEND_PORT}")
    log(f"  Frontend → http://{BACKEND_HOST}:{FRONTEND_PORT}")
    log("=" * 60)

    if once:
        _cleanup_pid()
        return 0

    # Enter watchdog loop
    watchdog()
    return 0


def main() -> int:
    args = set(sys.argv[1:])

    if "--status" in args:
        return cmd_status()
    if "--stop" in args:
        stop_all()
        return 0
    if "--once" in args:
        return cmd_start(once=True)
    # Default: start + watchdog
    return cmd_start(once=False)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("Interrupted by user")
        _cleanup_pid()
        sys.exit(0)
