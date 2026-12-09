# Kyara backend

The HTTP service behind Kyara, a voice AI assistant. It takes a message over HTTP, hands it to the locally installed `opencode` CLI running a free OpenCode Zen model, and returns the reply as plain spoken-friendly text. It also remembers conversations, so a follow-up question lands in the same opencode session.

Architecture in one line: HTTP request -> `opencode run --format json` subprocess -> free OpenCode Zen model -> assembled reply.

```
kyara-backend/
  app.py               FastAPI app, all routes
  opencode_client.py   the only module that touches the opencode CLI
  config.py            settings from env and .env
  session_store.py     conversation key -> opencode session id, in sessions.json
  scripts/smoke.py     end-to-end check against a running server
  .opencode/           opencode project config, the kyara agent, and skills
```

## Run it

```sh
pip install -r requirements.txt
python app.py
```

The server listens on `http://127.0.0.1:8787` by default. `GET /health` tells you whether the `opencode` binary was found.

For an end-to-end check, with the server already running in another terminal:

```sh
python scripts/smoke.py
```

It prints PASS or FAIL per check and exits 1 if anything failed. It needs the server up; it does not start one.

## Endpoints

### GET /health

```sh
curl http://127.0.0.1:8787/health
```

```json
{"ok": true, "opencode": "2.2.6", "model": "opencode/glm-5.3-flash-free", "agent": "kyara", "workdir": "C:\\Users\\HP\\Desktop\\Kyara AI assistant\\kyara-backend"}
```

### POST /api/chat

Body: `message` (required), `session` (conversation key, default `default`), `model`, `agent`, `new` (start the conversation over).

```sh
curl -X POST http://127.0.0.1:8787/api/chat \
  -H "Content-Type: application/json" \
  -d "{\"message\": \"Reply with exactly: PONG\", \"session\": \"demo\", \"new\": true}"
```

```json
{"reply": "PONG", "session_id": "ses_...", "conversation": "demo", "error": null}
```

Follow-up on the same conversation, which reuses the stored opencode session:

```sh
curl -X POST http://127.0.0.1:8787/api/chat \
  -H "Content-Type: application/json" \
  -d "{\"message\": \"What word did you just say? One word.\", \"session\": \"demo\"}"
```

The response shape is deliberately drop-in compatible with a UI that only reads `reply`.

### POST /api/chat/stream

Same body, Server-Sent Events out. Event names are `session`, `delta`, `tool`, `usage`, `error` and `done`, each with a JSON `data:` line. The session id is persisted when `done` arrives.

```sh
curl -N -X POST http://127.0.0.1:8787/api/chat/stream \
  -H "Content-Type: application/json" \
  -d "{\"message\": \"Say hello in five words.\", \"session\": \"demo\"}"
```

```
event: session
data: {"type": "session", "session_id": "ses_..."}

event: delta
data: {"type": "delta", "text": "Hello"}

event: usage
data: {"type": "usage", "cost": 0, "tokens": {"input": 5565, "output": 4}}

event: done
data: {"type": "done", "reply": "Hello there, I am Kyara.", "session_id": "ses_..."}
```

### GET /api/models

```sh
curl http://127.0.0.1:8787/api/models
```

Returns `models` (everything `opencode models` prints), `free` (the `opencode/` entries, which cost nothing) and `current`.

### GET /api/sessions

```sh
curl http://127.0.0.1:8787/api/sessions
```

Returns the stored conversation map, each entry holding `session_id`, `created`, `updated` and `title`.

### POST /api/sessions/reset

```sh
curl -X POST http://127.0.0.1:8787/api/sessions/reset \
  -H "Content-Type: application/json" \
  -d "{\"session\": \"demo\"}"
```

```json
{"reset": true}
```

### GET /api/skills

```sh
curl http://127.0.0.1:8787/api/skills
```

Scans `.opencode/skills/*/SKILL.md` and returns `name`, `description` and `path` for each, read from the YAML frontmatter. An empty list means no skills are installed.

## Voice (TTS)

Speech is rendered by the pc-control skill's verified `say` verb, which writes a WAV and plays it through the probed output device. The backend never touches audio itself.

```sh
curl -X POST http://127.0.0.1:8787/api/speak \
  -H "Content-Type: application/json" \
  -d "{\"text\": \"Kyara is online\"}"
```

```json
{"ok": true, "route": "skill", "detail": "..."}
```

`route` is `skill` when the pc-control `say` verb ran and `none` when the skill file is missing. `GET /api/tts` reports `enabled`, `available`, `voice`, `rate` and the resolved `skill` path.

`POST /api/chat` accepts `speak`. When it is `true`, or when `KYARA_TTS_ENABLED` is on and `speak` is not `false`, a non-empty reply is spoken as a background task so the HTTP response is never delayed; the body then carries `"spoken": true`. `reply`, `session_id`, `conversation` and `error` are unchanged.

| Variable | Default | Meaning |
| --- | --- | --- |
| `KYARA_TTS_ENABLED` | `false` | Auto-speak chat replies when the request does not say otherwise |
| `KYARA_TTS_VOICE` | empty | Voice name passed to `say --voice` |
| `KYARA_TTS_RATE` | `0` | Rate passed to `say --rate` |

## Telegram bridge

Talk to Kyara from a phone anywhere. The bridge is a separate long-polling process: it binds no port, needs no public URL, and does not require restarting the HTTP server.

```bash
python telegram_bot.py --check      # validate the token, print the bot username
python telegram_bot.py --discover   # print pending chat ids without replying
python telegram_bot.py              # run the poll loop
```

Commands: `/start`, `/new`, `/status`, `/id`. Anything else is forwarded to `POST /api/chat` with the conversation key `tg:<chat_id>`, so each chat keeps its own opencode session and `/new` clears only that one.

Set `KYARA_TELEGRAM_ALLOWED` to a comma separated list of chat ids to lock the bot down. An empty list means anyone who finds the bot can drive this PC, and the agent runs with `--auto`, so fill it in for real use.

Replies are sent as plain text with no parse mode, chunked at `KYARA_TELEGRAM_CHUNK` characters because Telegram caps a message at 4096.

## Wake word

Say "Kyara, open YouTube" and the command reaches the pc-control skill with no UI involved.

```bash
python wakeword.py --list-devices   # show input devices and host APIs
python wakeword.py --dry-run        # resolve device and model, then exit
python wakeword.py --once           # handle one spoken command and exit
python wakeword.py                  # listen continuously
```

Capture uses a callback `sounddevice.InputStream` because the WDM-KS microphone on this machine rejects blocking reads and cannot open at 16 kHz. Audio is resampled to 16 kHz in process, then decoded by Vosk with a grammar restricted to the wake phrase. The recognised command is posted to `POST /api/chat` on the conversation key `wake`.

Requires the Vosk model at `models/vosk-model-small-en-us-0.15`. Without it the listener exits with a clear message rather than a decoder traceback.

## Voice (TTS)

Two engines, selected by `KYARA_TTS_ENGINE`:

- `sapi` (default) renders through the pc-control skill's `say` verb and the Windows SAPI voices.
- `pocket` renders through Kyutai Pocket TTS with a cloned voice, so Kyara speaks in the Kyara RealVoice rather than a stock Windows voice.

```bash
python tts_pocket.py --status                       # engine, voice state, sample
python tts_pocket.py --build-voice voices/sample.wav --name kyara-realvoice
python tts_pocket.py --say "Kyara is online"
```

`--build-voice` runs the sample through `get_state_for_audio_prompt` and exports a `.safetensors` voice state to `voices/<name>.safetensors`. Loading that file is much faster than re-processing the recording on every utterance, so build it once. Only the first 30 seconds of the sample are used, and the model reproduces the acoustic quality of the recording, so a clean mono take with no background noise gives the best result.

Endpoints:

```bash
curl -s http://127.0.0.1:8787/api/tts
curl -s -X POST http://127.0.0.1:8787/api/speak -H "Content-Type: application/json" -d '{"text":"Kyara is online"}'
curl -s -X POST http://127.0.0.1:8787/api/tts/voice -H "Content-Type: application/json" -d '{"sample":"voices/sample.wav","name":"kyara-realvoice"}'
```

Playback goes through `sounddevice` on the first output device that accepts the stream, preferring WDM-KS, resampling from the model's 24 kHz to 44.1 kHz when needed. `winsound.PlaySound` is not used because it fails on this machine even for a valid 44.1 kHz WAV.

### Hinglish

Pocket TTS ships English, French, German, Portuguese, Italian, Spanish and Dutch models. Hindi is not one of them, and Devanagari fed straight to the model tokenises into byte fallbacks and produces short, mostly silent audio.

`hinglish.py` closes that gap. It transliterates Devanagari to Latin with word-final schwa deletion, so `नमस्ते, मैं आपकी मदद के लिए तैयार हूँ।` becomes `namaste, main aapakee madad ke lie taiyaar hoon.` and the English model speaks it with correct Hindi phonetics. Latin-script Hinglish passes through untouched, so mixed sentences like `Hello Kyara, please music play karo.` work as written.

Set `KYARA_POCKET_LANGUAGE=hinglish` to enable it. Transliteration runs automatically whenever the text contains Devanagari, so no caller has to care.

### Pronunciation tuning

After transliteration, `hinglish.respell()` rewrites common Hindi words into English-friendly phonetic spellings from a `PRONUNCIATION` map, for example `mujhe` to `moo-jhay`, `samajh` to `suh-muj`, `rahe` to `ruh-hey`. The English BPE tokenizer fragments Hindi words into two to four subword pieces each, which is what made Hindi sound robotic; respelling gives the model recognisable English phonemes. Measured effect on speech density: `Aap kya kar rahe hain?` went from 53.3% to 54.8% active frames, `Mujhe samajh aa gaya.` from 64.3% to 67.7%.

Words that collide with English are deliberately absent from the map (`the`, `log`, `band`), so English sentences pass through unchanged. `scripts/voice_compare.py` regenerates the comparison WAVs in `voices/test/`.

### Multilingual model: tested and rejected

`hf://Thanushttk/pocket-tts-multilingual/config.yaml@80c7f2835138c62750d76a93d4333c5c5bb6a754` loads, but its `tokenizer_path` and `weights_path` are relative, so a patched copy at `voices/models/multilingual.yaml` rewrites them to `hf://` URLs. It is not used, because it measured worse on every sentence:

| Sentence | English model | Multilingual |
| --- | --- | --- |
| s1 | 61.4% active | 35.3% |
| s2 | 51.3% active | 25.9% |
| s3 | 70.0% active | 29.2% |

Fed Devanagari directly it fails outright with `Maximum generation length reached without EOS` and 17.9% active frames. The English model plus transliteration and respelling stays the default.

## OpenCode recovery

`opencode_client.ask()` never surfaces a bare `opencode exited with code 1`. It retries, falls back across models, and logs every failure and recovery to `logs/opencode.log` as JSON lines.

```bash
KYARA_MODEL=opencode/hy4-flash-free
KYARA_RETRIES=2
KYARA_FALLBACK_MODELS=opencode/hy4-flash-free,opencode/deepseek-v4.1-flash-free,opencode/mimo-v2.6-flash-free,opencode/longcat-2.5-free
KYARA_LOG=logs/opencode.log
```

Behaviour:

- A model-unavailable error (`provider.no-route`) fails fast on the first attempt and moves straight to the next model, rather than burning every retry on a dead model.
- A quota error (`provider.free-limit`, HTTP 429) also fails fast and returns `QUOTA_REPLY`, so the caller is told the free tier is exhausted instead of seeing a raw exit code.
- Transient failures retry with exponential backoff, capped at 4 s.
- Timeouts retry, then fall through to the next model.
- When every model is exhausted the caller still gets a usable reply plus the real error, so the UI and Telegram never show a raw exit code.
- Events logged: `spawn_failed`, `exit_nonzero`, `timeout`, `attempt_failed`, `model_unavailable`, `model_fallback`, `recovered`, `exhausted`.

### Concurrency

Each command is its own `opencode run` process — there is no long-lived process to corrupt, so a crash cannot poison later commands. Two guards keep concurrent callers correct:

- **Per-session lock.** opencode writes every part of a turn into the session it was given. Two processes pointed at the same session interleave their parts, and a caller can receive another caller's text. Observed before the fix: 10 concurrent commands on one session returned `9/10`, one reply being `'OK\nOK'`. `_session_lock()` serialises turns per session id while different sessions still run in parallel.
- **Process cap.** `KYARA_MAX_CONCURRENCY` (default 4) bounds simultaneous `opencode` processes via a semaphore, released on every exit path including spawn failure.

`scripts/oc_repeat.py` runs 10 consecutive commands on one session; `scripts/oc_concurrent.py 10 shared` runs 10 in parallel on one session.

## NVIDIA Build API failover

`nvidia_router.py` answers `/api/chat` and `/api/chat/stream` through four NVIDIA Build models in fixed priority order, falling back silently. OpenCode remains the fallback when the router cannot answer, so coding and terminal skills still work.

| Priority | Model ID |
| --- | --- |
| 1 | `nvidia/nemotron-3-ultra-550b-a55b` |
| 2 | `minimaxai/minimax-m3.1-flash` |
| 3 | `z-ai/glm-5.3-flash` |
| 4 | `moonshotai/kimi-k3.1-pro` |

Order reflects verified live latency: models 1 and 2 answer in 1-3 s, while `z-ai/glm-5.3-flash` and `moonshotai/kimi-k3.1-pro` hang on the NVIDIA side. They stay in the chain but carry short per-model timeouts (`KYARA_NVIDIA_TIMEOUT_3=12`, `KYARA_NVIDIA_TIMEOUT_4=12`) so they cannot block healthy models. Per-model cooldowns are `KYARA_NVIDIA_COOLDOWN_1..4`.

All four IDs were verified against `GET /v1/models` on the live endpoint. `NVIDIA_API_KEY_1..4` map to models 1..4 in the same order. `scripts/nvidia_keys.py` validates each key against its assigned model and reports the verdict without printing the key.

Behaviour: rolling 60 s window capped at 38 requests per model (`KYARA_NVIDIA_RPM`); 429/502/503/504 and network timeouts fail over immediately; `Retry-After` and `x-ratelimit-reset*` headers set the real cooldown; 400/401/402/403/404/422 never fail over (401/402/403 disable that key); priority returns to model 1 as soon as its cooldown expires and its window frees; when every model is unavailable the request waits for the earliest slot under a bounded `KYARA_NVIDIA_QUEUE_TIMEOUT` and a hard `KYARA_NVIDIA_MAX_ATTEMPTS` cap. Model names, rate limits and switches are never returned to the caller.

`GET /api/nvidia/status` reports per-model window usage, cooldown and availability. `scripts/nvidia_failover_test.py` runs the 11 failover scenarios.

Per-model timeout is `KYARA_NVIDIA_TIMEOUT` (default 30 s) so a hanging model fails over quickly. The queue deadline bounds only waiting for a free slot; it never aborts an in-progress failover chain, and each model is tried at most once per request. `dedupe_key` caches a successful result so a retried tool call is not executed twice.

The queue deadline starts only when a wait is actually required, so time spent on per-model timeouts never eats the queue budget.

### Migrating Telegram to the NVIDIA backend

`scripts/telegram_migrate.py [url]` checks a target backend's health and model order without changing anything. It exits 1 when the target predates the current order, which means that backend needs a restart first. Migration itself is two commands and needs approval:

```bash
taskkill /T /F /PID <bot pid>
KYARA_BACKEND_URL=http://127.0.0.1:8802 python telegram_bot.py
```

Four keys are not four independent quotas. The RPM window is tracked per model slot, but NVIDIA enforces limits per account and per endpoint, so keys issued to the same account can share a ceiling. The router treats a 429 from any slot as authoritative for that slot and backs off on the real `Retry-After`, which keeps it correct whether or not the quotas are separate.

## Environment variables

| Variable | Default | Meaning |
| --- | --- | --- |
| `OPENCODE_BIN` | `opencode` | Path or name of the opencode executable |
| `KYARA_MODEL` | `opencode/glm-5.3-flash-free` | Model passed to `--model` |
| `KYARA_AGENT` | `kyara` | Agent passed to `--agent` |
| `KYARA_WORKDIR` | this folder | Working directory of the opencode subprocess |
| `KYARA_TIMEOUT` | `120` | Seconds before a run is killed |
| `KYARA_AUTO_APPROVE` | `true` | Pass `--auto` so tool permissions are not prompted |
| `KYARA_ARCHIVED` | `false` | Pass `--archived` |
| `HOST` | `127.0.0.1` | Bind address |
| `PORT` | `8787` | Bind port |
| `KYARA_MAX_CHARS` | `0` | Truncate the final reply to this many characters, 0 for unlimited |

Copy `.env.example` to `.env` to override any of them. No API key is involved anywhere: the opencode CLI holds its own OpenCode Zen credentials and this backend never reads, stores or logs one.

## Adding skills

A skill is a folder under `.opencode/skills/` containing a `SKILL.md` with YAML frontmatter and instructions in the body:

```markdown
---
name: my-skill
description: One line saying when Kyara should use this skill.
---

Instructions for Kyara go here.
```

opencode discovers skills at `<project>/.opencode/skills` on its own, so a new folder is enough. No code change is needed, and `GET /api/skills` lists whatever is currently discoverable. See `.opencode/skills/README.md`.

## The UI

`jarvis-ui/` is owned by another session and is never modified by this backend. When the UI is ready it can point `/api/chat` at `http://127.0.0.1:8787/api/chat`; CORS is already open for `http://localhost:7865` and `http://127.0.0.1:7865`, and the response carries the `reply` field the UI reads.
