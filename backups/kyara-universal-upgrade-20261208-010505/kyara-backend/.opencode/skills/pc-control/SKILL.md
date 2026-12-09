---
name: pc-control
description: Control this Windows PC from Kyara — change volume or brightness, mute, open/quit/activate apps, open sites and play YouTube, send keys and type text, drive browser and YouTube shortcuts, control media, check battery/IP/running apps, take screenshots, read or write the clipboard, show notifications, speak with SAPI voices, and test the microphone and speakers. Use whenever the user asks to control the computer, change volume or brightness, open an app or site, play media, check battery/IP/running apps, take a screenshot, or test mic/speakers.
---

# pc-control

Windows-native PC automation for Kyara. Every verb is a subcommand of one CLI:

```
python scripts/pc.py <verb> [args] [--json] [--dry-run] [--force]
```

Run it from the skill folder, or from anywhere with an absolute path — `scripts/` is added to `sys.path` by the dispatcher. Exit code is `0` on success and nonzero on failure. `--json` prints a machine-readable result object with `ok`, `message` and verb-specific fields. `--dry-run` reports what would happen without touching the machine (supported by every keystroke, launch and playback verb).

## System

| Verb | What it does |
| --- | --- |
| `doctor` | Capability report: platform, python, screen, mic privacy registry value, selected audio host API and device indices, TTS voices, live/blocked verb families and the exact fix for anything blocked |
| `battery` | `Win32_Battery` charge percent and status; says `no battery (desktop)` when absent |
| `ip [--public]` | Local IPv4, plus the public address with `--public` |
| `apps [--all]` | Windowed apps by default, every process with `--all` |
| `volume get` | Master volume percent and mute state |
| `volume set N` | Set master volume to `N` percent (clamped 0-100) |
| `volume up [N]` / `volume down [N]` | Step the volume, default 10 |
| `volume mute` / `volume unmute` | Toggle the endpoint mute flag |
| `brightness get` / `brightness set N` | WMI `WmiMonitorBrightness`; degrades with a clear message when the display exposes no such class |

## Apps

| Verb | What it does |
| --- | --- |
| `app open NAME` | Launch, or activate if already running. Resolves exact process name, `PATH`, Start Menu `.lnk`, then registry `App Paths` |
| `app running NAME` | Reports running state and pids |
| `app activate NAME` | `ShowWindow(SW_RESTORE)` + `SetForegroundWindow` on the app's window |
| `app front` | Title, process and pid of the foreground window |
| `app quit NAME [--force]` | Graceful `WM_CLOSE` then wait 8s; only `--force` terminates or kills |

## Web and media

| Verb | What it does |
| --- | --- |
| `web NAME_OR_URL` | URL wins, then the cached name, then `https://name.com`, then a Google search |
| `youtube search QUERY` | Opens the YouTube results page |
| `youtube play QUERY` | Resolves the first `videoId` from the results page and opens the watch URL; falls back to the results page |
| `media status` | Approximate: foreground window plus running media apps |
| `media play-pause` / `play` / `pause` / `next` / `prev` | Sends the Windows media keys |

## Input

All keystroke verbs act on the frontmost window and support `--dry-run`.

| Verb | What it does |
| --- | --- |
| `keys COMBO` | `SendInput` a combo, e.g. `ctrl+shift+t`, `alt+left`, `f11`. `cmd+` is accepted as an alias for `ctrl+` |
| `type TEXT` | Types literal text with `KEYEVENTF_UNICODE` |
| `browser ACTION` | 20 Chrome-family shortcuts: `new-tab`, `close-tab`, `reopen-tab`, `next-tab`, `prev-tab`, `address-bar`, `reload`, `hard-reload`, `back`, `forward`, `find`, `zoom-in`, `zoom-out`, `zoom-reset`, `incognito`, `history`, `downloads`, `bookmark`, `devtools`, `fullscreen` |
| `yt ACTION` | 22 YouTube shortcuts: `play-pause`, `play`, `pause`, `next`, `prev`, `forward`, `back`, `volume-up`, `volume-down`, `mute`, `fullscreen`, `theater`, `captions`, `speed-up`, `speed-down`, `stats`, `miniplayer`, `seek-start`, `seek-end`, `search`, `seek-5-forward`, `seek-5-back` |

## Capture and output

| Verb | What it does |
| --- | --- |
| `screenshot [PATH]` | `PIL.ImageGrab` full-screen PNG, defaults to `%TEMP%/kyara-screenshot.png` |
| `clipboard get` | Reads `CF_UNICODETEXT` |
| `clipboard set TEXT` | Replaces the clipboard with `TEXT` |
| `notify MSG [--title T] [--subtitle S]` | Windows toast via `ToastText02`, notifier `Kyara`, no BurntToast needed |
| `say TEXT [--voice V] [--rate N]` | SAPI speech; falls back to rendering a WAV and playing it through the working output device when SAPI cannot open the default endpoint |

## Hardware

| Verb | What it does |
| --- | --- |
| `mic-test [--seconds N]` | Records, then reports peak, clipping %, noise floor, SNR, the host API and device used, and a verdict that separates silent, very quiet, clipping, noisy and healthy |
| `speaker-test [--measure] [--duration S]` | Plays 4 tones plus a sweep. Without `--measure` it states plainly that playback is not proof of sound. With `--measure` it records through the mic and reports which tones were actually heard |

## Windows permissions

- **Microphone** — `Settings > Privacy & security > Microphone`: enable microphone access and app access. The current value lives at `HKCU\Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone` and `doctor` prints it.
- **Screen capture** — no prompt on Windows 10; `ImageGrab` works for the interactive desktop session. A locked or disconnected session captures nothing useful.
- **Accessibility** — no grant needed. `SendInput`, `SetForegroundWindow` and `win32clipboard` need no Accessibility permission on Windows, unlike macOS.
- **Notifications** — toasts need an interactive session; they are dispatched through `Windows.UI.Notifications` and are not visually confirmed by the CLI.

## Design notes

This is a Windows port of [AnubhavChaturvedi-GitHub/PC-Automation](https://github.com/AnubhavChaturvedi-GitHub/PC-Automation), keeping the macOS verb names and the same architecture: one CLI dispatcher, one module per verb family, every verb returning a result object with a clear message and a nonzero exit on failure. macOS-only primitives are replaced one for one: `osascript` volume becomes a `ctypes` CoreAudio `IAudioEndpointVolume` call, `screencapture` becomes `PIL.ImageGrab`, `pbcopy`/`pbpaste` become `win32clipboard`, `open` becomes `subprocess.Popen` plus `win32gui` activation, `osascript` keystrokes become `SendInput`, and `say` becomes SAPI.

Two Windows details are load-bearing. The `SendInput` `INPUT` struct must be exactly 40 bytes on x64, so the union carries `MOUSEINPUT`, `KEYBDINPUT` and `HARDWAREINPUT`; a union of only `KEYBDINPUT` yields 32 bytes and `SendInput` silently fails. And on this machine only the WDM-KS host API opens the microphone and speakers, and only through callback streams, so `audio.py` probes devices in the order WDM-KS, WASAPI, DirectSound, MME at 44100 then 48000 Hz and caches the first that opens.

Nothing destructive is exposed: there are no shutdown, restart, logout, sleep or file deletion verbs, and `app quit` only force-kills with an explicit `--force`.

## Unsupported on this machine

- **Brightness set on a desktop monitor** — `WmiMonitorBrightnessMethods` is not exposed by external monitors. `brightness get` currently reports the internal panel value; setting it on a desktop display fails with a clear message and `supported: false`.
- **`media status` is approximate** — Windows exposes no reliable now-playing query through this stack, so the verb reports the foreground window and running media apps instead of a track name.
- **`browser` and `yt` actions need a Chrome-family window in the foreground** — they send shortcuts to whatever window has focus and cannot verify the target tab.
- **`speaker-test` without `--measure` cannot prove sound was heard** — it only proves the buffers were submitted. Use `--measure` for real evidence.
- **`web` and `youtube` do not verify the page rendered** — they open the URL through the default browser and report the URL they opened.
- **Notification delivery is not visually confirmed** — the toast is dispatched and the verb reports success from the dispatch call.

## Self-test

```
python scripts/gate.py
```

Runs numbered checks, saves and restores the volume and clipboard around the run, prints a `NOT COVERED` list, and exits nonzero on any failure.
