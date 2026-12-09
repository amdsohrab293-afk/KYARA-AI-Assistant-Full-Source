# Kyara AI — Audit, Stabilization & Repair Report

Date: 2026-11-22
Project: `C:\Users\HP\Desktop\Kyara AI assistant`
Backup taken before any modification: `backups/audit-20261122-090608` (14 files)

---

## 1. Initial audit — what the project actually is

| Area | Location | State found |
|---|---|---|
| Backend API | `kyara-backend/app.py` (FastAPI, port 8787) | Running, healthy |
| Frontend UI | `jarvis-ui/server.py` (stdlib HTTP, port 7865) + `js/kyara.js` | Was down at audit start |
| Browser adapters | `kyara-backend/adapters/{browser,tabs,cdp,managed}.py` | Present, verification gaps |
| Windows automation | `.opencode/skills/pc-control/scripts/pcwin/apps.py`, `uia.py`, `apps_auto.py` | Working |
| Voice input | `jarvis-ui/js/kyara.js` (Web Speech) + `wakeword.py` | Present |
| TTS | `tts_pocket.py` (local pocket-tts), `tts_stream.py`, `tts.py` | Engine works; error reporting broken |
| Avatar | `jarvis-ui/live2d/Kyara/*`, `js/live2d.bundle.js` | Mouth parameter inverted |
| Learning | `learning.py` → `learned_rules.json` | Working, 101/101 checks |
| Model routing | `nvidia_router.py`, `opencode_client.py` | Working, 25/25 checks |
| Startup/watchdog | `kyara_launcher.py` + 6 `.bat`/`.vbs` files | Task registered but last run failed |

No git repository exists (`git` unavailable), so comparison was done against the
timestamped backup folders under `kyara-backend/backups/` and `jarvis-ui/backups/`.

### Files changed by Antigravity (identified by backup diff)

`live2d.bundle.js` and `kyara.js` are byte-identical to the 2026-11-19 21:14 backup —
the avatar code has not changed since 19 Nov. The launcher and the `pc-control`
skill were rewritten on 22 Nov 01:27–01:37 (Phase 1.8.5). The browser adapters were
rewritten on 21–22 Nov (managed-session model).

### Regressions and defects found

1. **False success on "open YouTube/Google/Chrome"** — `tools.py::_browser_open` set
   `verified: True` whenever CDP navigation succeeded, then searched for a window with
   `find_window(name, target, pid=launcher_pid)`. Chrome's visible window belongs to a
   *child* process, so that lookup always missed; the fallback `find_window(name)` then
   matched the user's **everyday** Chrome window (e.g. "YouTube Sound Fix - Google Chrome")
   and raised *that* to the front. Result: "brought window to front" while the managed
   session stayed behind. This is the exact reported symptom.
2. **`cdp.Session.call` leaked `WebSocketTimeoutException`** — seen in `actions.log`
   (`pc_open_url raised WebSocketTimeoutException`). The exception escaped the
   `CDPError` handling in `tabs.navigate`, turning a slow page into an unhandled error
   instead of a clean "uncertain" result.
3. **`browser.open_url` default-browser branch returned `ok: True` with no verification**
   ("opened … in the default browser") — a success claim with nothing behind it.
4. **TTS "503" was a hidden backend-unreachable error.** `jarvis-ui/server.py` proxies
   `/api/*` to 8787 and returns `503 {"error": "backend unreachable"}` when the backend is
   down. `kyara.js` threw `new Error('tts ' + res.status)` and discarded the body, so the
   activity panel showed only `tts failed: tts 503`. The pocket-tts engine itself is fine
   (direct synthesis: 99,884-byte WAV in 5.4 s).
5. **`/api/tts/stop` was missing from the frontend proxy allow-list**, so a server-side
   stop could never reach the backend.
6. **Frontend logged `ConnectionAbortedError`** on every `/health` poll — `wfile.write`
   was unguarded when the client hung up.
7. **Avatar mouth was inverted.** `live2d.bundle.js` wrote
   `ParamMouthOpenY = 1 - mouthOpen` while speaking and `1` when silent. Since
   `ParamMouthOpenY` is 0 = closed, the mouth sat open at rest and closed while talking.
   Present since 19 Nov, not an Antigravity regression.
8. **Startup failed with `LastTaskResult: 1`.** `kyara_service.log` shows
   `[Errno 10048]` bind conflicts and `Backend did not respond within 45s`. A stale
   process held 8787, `taskkill` timed out after 5 s, and the launcher spawned a second
   backend that could not bind. The launcher then aborted the whole startup.

---

## 2. Fixes implemented

### Phase 2 — browser and Windows app execution

- `adapters/managed.py`: new `owner_pids(port)` — resolves the PID listening on the CDP
  port plus its whole child tree (falls back to the recorded launcher PID).
- `adapters/browser.py`:
  - `find_window(..., pids=..., strict=...)` — restrict to a known process set and refuse
    to fall back to a window whose title does not match the site.
  - new `title_matches(window_title, page_title)` — cross-checks the OS window title
    against the title the CDP tab actually reports.
  - `open_url` now verifies a matching window appears (8 s) instead of claiming success
    on `Popen`.
- `tools.py::_browser_open`: verification is now split into `navigation_verified` and
  `window_verified`; `verified` is true only when both hold. The message distinguishes
  "opened … and brought its window to front" from "navigated … but no window showing that
  page could be confirmed on screen".
- `adapters/cdp.py`: `Session.call` wraps send/recv, converts websocket failures into
  `CDPError`, and accepts a per-call timeout.

### Phase 3 — voice and TTS

- `js/kyara.js`: new `ttsFetch()` + `ttsError()` — reads the backend error body, retries
  once on 5xx after 350 ms, and reports the real reason
  (`tts 503: backend unreachable`) instead of a bare status code.
- `js/kyara.js`: `speak()` uses the same path; on failure it logs `tts failed: …` and
  announces `falling back to the system voice` before using the OS voice — no silent
  voice swap. `fallbackSynth()` announces the same.
- `jarvis-ui/server.py`: `/api/tts/stop` added to `PROXY_PATHS`; `_send` and `_json`
  swallow `BrokenPipeError` / `ConnectionAbortedError` / `ConnectionResetError`.

### Phase 4 — avatar mouth

- `js/live2d.bundle.js`: `ParamMouthOpenY` now receives the mouth-open value directly
  (no inversion), shaped with `pow(min(1, volume*3.2), 0.72)`, asymmetric smoothing
  (0.55 opening / 0.28 closing) and a 0.35 decay to a hard 0 when speech stops.
  `ParamMouthForm` handling, idle animation and expressions untouched.

### Phase 5 — startup and recovery

- `kyara_launcher.py`: `BACKEND_START_TIMEOUT` 45 → 90 s, `FRONTEND_START_TIMEOUT`
  15 → 20 s; new `wait_port_free()`; stale-process branch now refuses to spawn a second
  instance if the port is still held; `taskkill` uses `/T /F` with a 10 s timeout;
  `cmd_start` retries the backend once after clearing the port.

---

## 3. Changed files

```
kyara-backend/adapters/cdp.py
kyara-backend/adapters/managed.py
kyara-backend/adapters/browser.py
kyara-backend/tools.py
jarvis-ui/js/kyara.js
jarvis-ui/js/live2d.bundle.js
jarvis-ui/server.py
kyara_launcher.py
```

Backup of every one of these: `backups/audit-20261122-090608/`

---

## 4. Test results

### Automated regression (run after the fixes)

| Suite | Result |
|---|---|
| `scripts/execution_regression.py` | 21/21 passed |
| `scripts/tool_regression.py` | 101/101 passed |
| `scripts/nvidia_regression.py` | 25/25 passed |
| `scripts/mic_regression.py` | 11/11 passed |
| `scripts/smoke.py` | ALL CHECKS PASSED (live backend) |

### Live Windows tests (actually executed)

| Test | Result |
|---|---|
| Open YouTube | `ok`, `verified`, final URL `https://www.youtube.com/`, title `YouTube`, window `YouTube - Google Chrome` (pid 5552, managed profile, port 9222) focused |
| Open Google | `ok`, `verified`, final URL `https://www.google.com/`, title `Google` |
| Open example.com | `ok`, `verified`, title matched |
| Open Notepad | `ok`, `verified`, `opened notepad (pid 11268) via path` |
| TTS direct synthesis | `ok`, 99,884-byte WAV, 5.4 s |
| TTS through UI proxy `/api/tts/audio` | HTTP 200, 80,684 bytes |
| UI health `/ui/health` | 200 |
| `kyara_launcher.py --status` | Backend ONLINE, Frontend ONLINE |

### Pending — needs your interaction

| Test | Why pending |
|---|---|
| Mouth movement during real TTS | Browser permission prompt timed out; could not sample `ParamMouthOpenY` |
| Microphone / wake word | Requires your voice |
| Watchdog recovery | Requires stopping a live service |
| Task Scheduler logon start | Requires logoff/reboot |

---

## 5. Remaining limitations

- The managed Chrome session uses a separate profile
  (`%LOCALAPPDATA%\Kyara\cdp-chrome`). It is not your everyday Chrome profile, and
  Kyara cannot drive a Chrome that was started without `--remote-debugging-port`.
- For sites with no entry in `SITE_TITLES`, window verification falls back to comparing
  the OS window title with the CDP page title; a site whose window title differs from its
  document title will report `verified: false`.
- `kyara_launcher.py --stop` still stops both services together; there is no per-service
  stop command.

---

## 6. How to test on Windows

```bat
cd /d "C:\Users\HP\Desktop\Kyara AI assistant"
python kyara_launcher.py --status
start_kyara.bat
```

Then in the UI:

1. Say or type **"open youtube"** — the managed Chrome window must come to the front
   showing YouTube. If it cannot be confirmed, Kyara must say so instead of claiming success.
2. **"open google"**, **"open chrome"**, **"open notepad"** — same rule.
3. Ask Kyara a question and listen: speech must play, and the mouth must open and close
   with the audio and close when it stops.
4. Press the mute/stop control mid-sentence: audio and mouth must stop immediately.
5. Check `kyara-backend\logs\service\kyara_service.log` for startup and watchdog lines.

To re-register logon autostart: `install_autostart.bat`.
