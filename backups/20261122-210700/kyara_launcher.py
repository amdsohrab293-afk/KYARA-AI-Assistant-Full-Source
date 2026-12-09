"""Kyara AI Assistant - Main Launcher & Lifecycle Manager
Phase 1.8.5: Permanent Windows Startup & Auto-Recovery

Usage:
    python kyara_launcher.py               # Start servers and run watchdog (auto-recovery)
    python kyara_launcher.py --once        # Start servers, check health, and exit (no watchdog)
    python kyara_launcher.py --stop        # Stop backend, frontend, and watchdog
    python kyara_launcher.py --restart     # Clean restart of all components
    python kyara_launcher.py --status      # Check live status of all components
    python kyara_launcher.py --install     # Install Windows Task Scheduler logon auto-start
    python kyara_launcher.py --uninstall   # Remove Windows Task Scheduler logon auto-start
"""

from __future__ import annotations

import datetime as _dt
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# ── Paths ──────────────────────────────────────────────────────────────
ROOT_DIR = Path(__file__).resolve().parent
BACKEND_DIR = ROOT_DIR / "kyara-backend"
FRONTEND_DIR = ROOT_DIR / "jarvis-ui"
LOG_DIR = BACKEND_DIR / "logs" / "service"
LOG_DIR.mkdir(parents=True, exist_ok=True)

SERVICE_LOG = LOG_DIR / "kyara_service.log"
BACKEND_LOG = LOG_DIR / "backend_stdout.log"
FRONTEND_LOG = LOG_DIR / "frontend_stdout.log"
PID_FILE = LOG_DIR / "kyara_service.pid"

# Python interpreters
PYTHON_DIR = Path(sys.executable).parent
PYTHON = str(PYTHON_DIR / "python.exe") if (PYTHON_DIR / "python.exe").exists() else sys.executable
PYTHONW = str(PYTHON_DIR / "pythonw.exe") if (PYTHON_DIR / "pythonw.exe").exists() else PYTHON

# Ports & Health endpoints
BACKEND_HOST = "127.0.0.1"
BACKEND_PORT = int(os.environ.get("KYARA_BACKEND_PORT") or 8802)
FRONTEND_PORT = int(os.environ.get("KYARA_UI_PORT") or 7865)
BACKEND_URL = f"http://{BACKEND_HOST}:{BACKEND_PORT}"
FRONTEND_URL = f"http://{BACKEND_HOST}:{FRONTEND_PORT}"
BACKEND_HEALTH = f"{BACKEND_URL}/health"
FRONTEND_HEALTH = f"{FRONTEND_URL}/ui/health"
FRONTEND_FALLBACK = f"{FRONTEND_URL}/"

# Timeouts & Watchdog parameters
BACKEND_START_TIMEOUT = 90       # seconds to wait for backend on cold boot (torch + TTS warm-up)
FRONTEND_START_TIMEOUT = 20      # seconds to wait for frontend
HEALTH_POLL_INTERVAL = 10        # seconds between health checks in watchdog
MAX_CONSECUTIVE_FAILURES = 5     # stop after 5 rapid failures
FAILURE_WINDOW_SECONDS = 120     # failure window for circuit breaker
TASK_NAME = "Kyara_AutoStart"


# ── Logging ────────────────────────────────────────────────────────────
def log(msg: str, *, level: str = "INFO") -> None:
    ts = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] [{level}] {msg}"
    if sys.stdout is not None:
        try:
            print(line, flush=True)
        except Exception:
            pass
    try:
        with open(SERVICE_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ── Health Checks ──────────────────────────────────────────────────────
def check_http(url: str, timeout: float = 3.0) -> bool:
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except urllib.error.HTTPError:
        return True  # Server responded with an HTTP status
    except Exception:
        return False


def is_backend_alive() -> bool:
    return check_http(BACKEND_HEALTH)


def is_frontend_alive() -> bool:
    return check_http(FRONTEND_HEALTH) or check_http(FRONTEND_FALLBACK)


# ── Process & Port Management ──────────────────────────────────────────
def find_pid_by_port(port: int) -> int | None:
    """Find the PID listening on a given TCP port using netstat."""
    try:
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        out = subprocess.check_output(
            ["netstat", "-ano"],
            text=True,
            timeout=5,
            creationflags=flags,
        )
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 5 and f":{port}" in parts[1] and "LISTEN" in parts[3]:
                return int(parts[4])
    except Exception:
        pass
    return None


def wait_port_free(port: int, timeout: float = 10.0) -> bool:
    """True once nothing is listening on ``port``."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if find_pid_by_port(port) is None:
            return True
        time.sleep(0.5)
    return find_pid_by_port(port) is None


def is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        code = ctypes.c_ulong()
        ret = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return bool(ret and code.value == 259)
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


def kill_pid_safely(pid: int, name: str) -> None:
    """Safely terminate a specific process by PID without touching unrelated processes."""
    if not is_pid_alive(pid):
        return
    log(f"Terminating {name} (PID {pid}) ...")
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        else:
            os.kill(pid, signal.SIGTERM)
    except Exception as exc:
        log(f"Error terminating {name} (PID {pid}): {exc}", level="WARN")


# ── Server Starters ────────────────────────────────────────────────────
def start_backend() -> bool:
    if is_backend_alive():
        existing_pid = find_pid_by_port(BACKEND_PORT)
        log(f"Backend already running and healthy (PID {existing_pid or 'unknown'})")
        return True
    existing_pid = find_pid_by_port(BACKEND_PORT)
    if existing_pid and is_backend_alive():
        log(f"Backend already running and healthy (PID {existing_pid})")
        return True
    elif existing_pid:
        log(f"Stale/unresponsive process on port {BACKEND_PORT} (PID {existing_pid}) - clearing", level="WARN")
        kill_pid_safely(existing_pid, "stale backend")
        if not wait_port_free(BACKEND_PORT, 12.0):
            holder = find_pid_by_port(BACKEND_PORT)
            log(
                f"Port {BACKEND_PORT} is still held by PID {holder}; refusing to start a second backend",
                level="ERROR",
            )
            return False

    log(f"Starting Kyara Backend on {BACKEND_URL} ...")
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["PORT"] = str(BACKEND_PORT)
    env["KYARA_BACKEND_URL"] = BACKEND_URL

    try:
        out_f = open(BACKEND_LOG, "a", encoding="utf-8")
        out_f.write(f"\n--- Backend started at {_dt.datetime.now()} ---\n")
        out_f.flush()

        flags = (
            subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            if sys.platform == "win32"
            else 0
        )
        proc = subprocess.Popen(
            [PYTHON, "app.py"],
            cwd=str(BACKEND_DIR),
            env=env,
            stdout=out_f,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        )
    except Exception as exc:
        log(f"Failed to spawn backend process: {exc}", level="ERROR")
        return False

    deadline = time.monotonic() + BACKEND_START_TIMEOUT
    while time.monotonic() < deadline:
        time.sleep(1)
        if is_backend_alive():
            pid = find_pid_by_port(BACKEND_PORT) or proc.pid
            log(f"[OK] Backend online and verified (PID {pid})")
            return True
        if proc.poll() is not None:
            log(f"Backend exited prematurely with code {proc.returncode}. See {BACKEND_LOG}", level="ERROR")
            return False

    log(f"Backend did not respond within {BACKEND_START_TIMEOUT}s", level="ERROR")
    return False


def start_frontend() -> bool:
    existing_pid = find_pid_by_port(FRONTEND_PORT)
    if existing_pid and is_frontend_alive():
        log(f"Frontend already running and healthy (PID {existing_pid})")
        return True
    elif existing_pid:
        log(f"Stale/unresponsive process on port {FRONTEND_PORT} (PID {existing_pid}) - clearing", level="WARN")
        kill_pid_safely(existing_pid, "stale frontend")
        if not wait_port_free(FRONTEND_PORT, 12.0):
            holder = find_pid_by_port(FRONTEND_PORT)
            log(
                f"Port {FRONTEND_PORT} is still held by PID {holder}; refusing to start a second frontend",
                level="ERROR",
            )
            return False

    log(f"Starting Kyara Frontend on {FRONTEND_URL} ...")
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["KYARA_BACKEND"] = BACKEND_URL
    env["KYARA_UI_PORT"] = str(FRONTEND_PORT)

    try:
        out_f = open(FRONTEND_LOG, "a", encoding="utf-8")
        out_f.write(f"\n--- Frontend started at {_dt.datetime.now()} ---\n")
        out_f.flush()

        flags = (
            subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            if sys.platform == "win32"
            else 0
        )
        proc = subprocess.Popen(
            [PYTHON, "server.py"],
            cwd=str(FRONTEND_DIR),
            env=env,
            stdout=out_f,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        )
    except Exception as exc:
        log(f"Failed to spawn frontend process: {exc}", level="ERROR")
        return False

    deadline = time.monotonic() + FRONTEND_START_TIMEOUT
    while time.monotonic() < deadline:
        time.sleep(1)
        if is_frontend_alive():
            pid = find_pid_by_port(FRONTEND_PORT) or proc.pid
            log(f"[OK] Frontend online and verified at {FRONTEND_URL} (PID {pid})")
            return True
        if proc.poll() is not None:
            log(f"Frontend exited prematurely with code {proc.returncode}. See {FRONTEND_LOG}", level="ERROR")
            return False

    log(f"Frontend did not respond within {FRONTEND_START_TIMEOUT}s", level="ERROR")
    return False


def stop_servers() -> None:
    # 1. Stop watchdog first if running so it does not auto-restart
    if PID_FILE.exists():
        try:
            wpid = int(PID_FILE.read_text().strip())
            if wpid != os.getpid() and is_pid_alive(wpid):
                kill_pid_safely(wpid, "Watchdog Service")
        except Exception:
            pass
        try:
            PID_FILE.unlink(missing_ok=True)
        except OSError:
            pass

    # 2. Stop frontend
    fpid = find_pid_by_port(FRONTEND_PORT)
    if fpid:
        kill_pid_safely(fpid, "Frontend UI")
    else:
        log("Frontend is not running")

    # 3. Stop backend
    bpid = find_pid_by_port(BACKEND_PORT)
    if bpid:
        kill_pid_safely(bpid, "Backend API")
    else:
        log("Backend is not running")

    log("All Kyara servers and background services stopped.")


# ── Watchdog & Auto-Recovery ───────────────────────────────────────────
def run_watchdog() -> None:
    log("Watchdog loop initiated. Monitoring server health every 10s...")
    failure_history: list[float] = []

    while True:
        try:
            time.sleep(HEALTH_POLL_INTERVAL)
        except (KeyboardInterrupt, SystemExit):
            log("Watchdog terminated by signal.")
            break

        now = time.monotonic()
        # Keep failures only within the sliding window
        failure_history = [t for t in failure_history if now - t < FAILURE_WINDOW_SECONDS]

        b_ok = is_backend_alive()
        f_ok = is_frontend_alive()

        if b_ok and f_ok:
            continue

        if not b_ok:
            log("Backend health check failed! Attempting auto-recovery...", level="WARN")
            if not start_backend():
                failure_history.append(now)
                log(f"Backend auto-recovery failed ({len(failure_history)}/{MAX_CONSECUTIVE_FAILURES} in window)", level="ERROR")
            else:
                log("Backend successfully auto-recovered!", level="INFO")
                time.sleep(2)
                f_ok = is_frontend_alive()

        if not f_ok:
            log("Frontend health check failed! Attempting auto-recovery...", level="WARN")
            if not start_frontend():
                failure_history.append(now)
                log(f"Frontend auto-recovery failed ({len(failure_history)}/{MAX_CONSECUTIVE_FAILURES} in window)", level="ERROR")
            else:
                log("Frontend successfully auto-recovered!", level="INFO")

        if len(failure_history) >= MAX_CONSECUTIVE_FAILURES:
            log(
                f"CIRCUIT BREAKER: {MAX_CONSECUTIVE_FAILURES} restart failures detected within {FAILURE_WINDOW_SECONDS}s. "
                "Halting auto-recovery loop to prevent infinite restart cycles. Please inspect logs.",
                level="CRITICAL",
            )
            break

    try:
        PID_FILE.unlink(missing_ok=True)
    except OSError:
        pass


# ── Commands ───────────────────────────────────────────────────────────
def cmd_status() -> int:
    b_ok = is_backend_alive()
    f_ok = is_frontend_alive()
    b_pid = find_pid_by_port(BACKEND_PORT)
    f_pid = find_pid_by_port(FRONTEND_PORT)

    w_pid = None
    if PID_FILE.exists():
        try:
            cand = int(PID_FILE.read_text().strip())
            if is_pid_alive(cand):
                w_pid = cand
        except Exception:
            pass

    print("============================================================")
    print("KYARA AI ASSISTANT - STATUS REPORT")
    print("============================================================")
    print(f"Backend  ({BACKEND_URL}):  {'ONLINE' if b_ok else 'OFFLINE'}" + (f" (PID {b_pid})" if b_pid else ""))
    print(f"Frontend ({FRONTEND_URL}): {'ONLINE' if f_ok else 'OFFLINE'}" + (f" (PID {f_pid})" if f_pid else ""))
    print(f"Watchdog Auto-Recovery:   {'ACTIVE' if w_pid else 'INACTIVE'}" + (f" (PID {w_pid})" if w_pid else ""))
    print(f"Service Log:              {SERVICE_LOG}")
    print(f"Backend Stdout Log:       {BACKEND_LOG}")
    print(f"Frontend Stdout Log:      {FRONTEND_LOG}")
    print("============================================================")
    return 0 if (b_ok and f_ok) else 1


def cmd_start(watchdog: bool = True) -> int:
    # Check if another watchdog instance is already active
    if PID_FILE.exists():
        try:
            cand = int(PID_FILE.read_text().strip())
            if cand != os.getpid() and is_pid_alive(cand):
                log(f"Kyara service is already running under PID {cand}. Checking health...")
                cmd_status()
                return 0
        except Exception:
            pass

    try:
        PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass

    log("=" * 60)
    log("KYARA LAUNCHER: INITIATING STARTUP")
    log("=" * 60)

    # 1. Start Backend first
    if not start_backend():
        log("Backend startup failed on first attempt; retrying once after clearing the port.", level="WARN")
        holder = find_pid_by_port(BACKEND_PORT)
        if holder:
            kill_pid_safely(holder, "backend holding the port")
            wait_port_free(BACKEND_PORT, 12.0)
        if not start_backend():
            log("Backend startup failed. Aborting.", level="CRITICAL")
        try:
            PID_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        return 1

    # 2. Start Frontend once backend is healthy
    if not start_frontend():
        log("Frontend startup failed. Aborting.", level="CRITICAL")
        try:
            PID_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        return 1

    log("=" * 60)
    log("KYARA IS ONLINE AND FULLY OPERATIONAL!")
    log(f"  UI Interface: {FRONTEND_URL}")
    log(f"  API Backend:  {BACKEND_URL}")
    log("=" * 60)

    if not watchdog:
        try:
            PID_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        return 0

    run_watchdog()
    return 0


# ── Windows Task Scheduler Management ──────────────────────────────────
def install_task_scheduler() -> bool:
    """Install Windows logon auto-start task via PowerShell COM object (no admin elevation required)."""
    launcher_path = str(ROOT_DIR / "kyara_launcher.py").replace("\\", "\\\\")
    pythonw_path = PYTHONW.replace("\\", "\\\\")

    ps_script = f"""
$ts = New-Object -ComObject("Schedule.Service")
$ts.Connect()
$task = $ts.NewTask(0)
$task.RegistrationInfo.Description = "Kyara AI Assistant Background Auto-Start and Recovery"

$action = $task.Actions.Create(0) # TASK_ACTION_EXEC
$action.Path = "{pythonw_path}"
$action.Arguments = '"{launcher_path}"'
$action.WorkingDirectory = "{str(ROOT_DIR).replace('\\', '\\\\')}"

$trigger = $task.Triggers.Create(9) # TASK_TRIGGER_LOGON
$trigger.UserId = "$env:USERDOMAIN\\$env:USERNAME"
$trigger.Delay = "PT15S" # 15s delay after logon to allow network & shell init

$task.Settings.DisallowStartIfOnBatteries = $false
$task.Settings.StopIfGoingOnBatteries = $false
$task.Settings.ExecutionTimeLimit = "PT0S" # No timeout
$task.Settings.MultipleInstancesPolicy = 2 # IgnoreNew (prevent duplicate instances)
$task.Settings.RestartCount = 3
$task.Settings.RestartInterval = "PT1M"

$folder = $ts.GetFolder("\\")
# 6 = TASK_CREATE_OR_UPDATE, 3 = TASK_LOGON_INTERACTIVE_TOKEN
$folder.RegisterTaskDefinition("{TASK_NAME}", $task, 6, $null, $null, 3)
Write-Output "TASK_REGISTERED_SUCCESS"
"""
    try:
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=flags,
        )
        if "TASK_REGISTERED_SUCCESS" in res.stdout:
            log(f"Successfully registered Windows Task Scheduler task: '{TASK_NAME}' at user logon.")
            return True
        else:
            log(f"Failed to register Task Scheduler task: {res.stderr or res.stdout}", level="ERROR")
            return False
    except Exception as exc:
        log(f"Exception registering Task Scheduler task: {exc}", level="ERROR")
        return False


def uninstall_task_scheduler() -> bool:
    ps_script = f"""
$ts = New-Object -ComObject("Schedule.Service")
$ts.Connect()
$folder = $ts.GetFolder("\\")
try {{
    $folder.DeleteTask("{TASK_NAME}", 0)
    Write-Output "TASK_DELETED_SUCCESS"
}} catch {{
    Write-Output "TASK_NOT_FOUND"
}}
"""
    try:
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=flags,
        )
        if "TASK_DELETED_SUCCESS" in res.stdout:
            log(f"Successfully deleted Windows Task Scheduler task: '{TASK_NAME}'.")
            return True
        elif "TASK_NOT_FOUND" in res.stdout:
            log(f"Task Scheduler task '{TASK_NAME}' does not exist.")
            return True
        else:
            log(f"Error removing Task Scheduler task: {res.stderr or res.stdout}", level="WARN")
            return False
    except Exception as exc:
        log(f"Exception removing Task Scheduler task: {exc}", level="ERROR")
        return False


# ── Main Entrypoint ────────────────────────────────────────────────────
def main() -> int:
    args = set(sys.argv[1:])

    if "--status" in args:
        return cmd_status()
    if "--stop" in args:
        stop_servers()
        return 0
    if "--restart" in args:
        log("Restarting Kyara services...")
        stop_servers()
        time.sleep(2)
        return cmd_start(watchdog=True)
    if "--install" in args:
        ok = install_task_scheduler()
        return 0 if ok else 1
    if "--uninstall" in args:
        ok = uninstall_task_scheduler()
        return 0 if ok else 1
    if "--once" in args:
        return cmd_start(watchdog=False)

    # Default action: start servers & maintain watchdog
    return cmd_start(watchdog=True)


if __name__ == "__main__":
    import traceback
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("Terminated by user keyboard interrupt.")
        try:
            PID_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        sys.exit(0)
    except Exception as exc:
        tb = traceback.format_exc()
        log(f"CRITICAL UNHANDLED EXCEPTION:\n{tb}", level="CRITICAL")
        try:
            PID_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        sys.exit(1)
