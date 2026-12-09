import json
import os
import re
import urllib.error
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))

# The current KYARA backend listens on 8802. Port 8787 belongs to the legacy
# service and must never be used by this frontend.
DEFAULT_BACKEND = "http://127.0.0.1:8802"
DEFAULT_UI_PORT = "7865"
LEGACY_PORTS = {"8787"}


def _resolve_backend() -> str:
    backend = os.environ.get("KYARA_BACKEND")
    if backend:
        return backend.rstrip("/")
    backend_env = os.path.join(os.path.dirname(ROOT), "kyara-backend", ".env")
    if os.path.isfile(backend_env):
        try:
            with open(backend_env, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("#"):
                        continue
                    if line.startswith("KYARA_BACKEND_URL="):
                        _, _, v = line.partition("=")
                        v = v.strip().strip("\"'")
                        if v:
                            return v.rstrip("/")
                    elif line.startswith("PORT="):
                        _, _, v = line.partition("=")
                        v = v.strip().strip("\"'")
                        if v and v.isdigit():
                            return f"http://127.0.0.1:{v}"
        except Exception:
            pass
    return DEFAULT_BACKEND


BACKEND = _resolve_backend()
ENDPOINT = "https://routellm.abacus.ai/v1/chat/completions"
MODEL = "route-llm"

PROXY_PATHS = (
    "/api/chat",
    "/api/chat/stream",
    "/api/research",
    "/api/tts/audio",
    "/api/speak",
    "/api/tts",
    "/api/tts/voice",
    "/api/tts/stop",
    "/api/nvidia/status",
    "/api/models",
    "/api/tools",
    "/api/tools/pending",
    "/api/tools/approve",
    "/api/sessions",
    "/api/sessions/reset",
    "/api/skills",
    "/api/health",
    "/api/task/status",
    "/api/task/pause",
    "/api/task/resume",
    "/api/task/cancel",
    "/api/task/enqueue",
    "/api/task/events",
    "/api/mic/state",
    "/api/permissions",
    "/api/permissions/audit",
    "/api/permissions/level",
    "/api/permissions/clear",
    "/api/apihub/catalog",
    "/api/apihub/status",
    "/api/apihub/usage",
    "/api/apihub/audit",
    "/health",
)

SYSTEM = (
    "You are KYARA, a calm and precise assistant. "
    "Answer in at most two short sentences, under 220 characters, plain text only."
)


def _is_tool_echo(reply):
    """True when a reply is a raw tool-call payload rather than an answer."""
    if not isinstance(reply, str):
        return False
    text = reply.strip()
    if not (text.startswith("{") and text.endswith("}")):
        return False
    try:
        parsed = json.loads(text)
    except Exception:
        return False
    if not isinstance(parsed, dict):
        return False
    keys = set(parsed)
    return "tool" in keys and keys <= {"tool", "args", "arguments", "name"}


def local_reply(message):
    m = message.lower().strip()
    if not m:
        return "standing by."
    if re.search(r"\b(hi|hello|hey|kyara)\b", m):
        return "online. all systems nominal. what do you need?"
    if re.search(r"\b(who|what) are you\b", m):
        return "kyara. a local core with a voice. i run on this machine."
    if re.search(r"\b(status|system|report)\b", m):
        return "core stable. awaiting your command."
    if re.search(r"\b(thank|thanks)\b", m):
        return "always."
    if m.endswith("?"):
        return "i have no uplink to answer that. connect a key and i will."
    return "noted. " + message.strip()[:120]


def remote_reply(message):
    key = os.environ.get("ABACUS_API_KEY")
    if not key:
        return None
    body = json.dumps({
        "model": MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": message},
        ],
        "max_tokens": 120,
        "temperature": 0.6,
    }).encode("utf-8")
    req = urllib.request.Request(ENDPOINT, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + key)
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            data = json.loads(r.read().decode("utf-8"))
        text = data["choices"][0]["message"]["content"].strip()
        return text or None
    except Exception:
        return None


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=ROOT, **kw)

    def log_message(self, fmt, *args):
        pass

    def send_response(self, code, message=None):
        self._no_store = False
        super().send_response(code, message)

    def end_headers(self):
        if not getattr(self, "_no_store", False):
            self.send_header("Cache-Control", "no-store, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
            self._no_store = True
        super().end_headers()

    def _json(self, code, payload):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass

    def _proxy_raw(self, method, body=None):
        path = self.path.split("?")[0]
        url = BACKEND + self.path
        req = urllib.request.Request(url, data=body, method=method)
        ctype = self.headers.get("Content-Type")
        if ctype:
            req.add_header("Content-Type", ctype)
        if "tools/approve" in path:
            print(
                f"[approve] client={self.client_address[0]}:{self.client_address[1]}"
                f" ua={str(self.headers.get('User-Agent') or '-')[:50]}"
                f" origin={self.headers.get('Origin') or '-'}"
                f" body={str(body)[:120]}",
                flush=True,
            )
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                return r.status, r.headers.get("Content-Type", "application/json"), r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Content-Type", "application/json"), e.read()
        except Exception:
            return None

    def _send(self, status, ctype, raw):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass

    def _proxy_stream(self, body=None):
        path = self.path.split("?")[0]
        url = BACKEND + self.path
        method = "GET" if path == "/api/task/events" else "POST"
        req = urllib.request.Request(url, data=body, method=method)
        ctype = self.headers.get("Content-Type")
        if ctype:
            req.add_header("Content-Type", ctype)
        req.add_header("Accept", "text/event-stream")
        try:
            upstream = urllib.request.urlopen(req, timeout=180)
        except urllib.error.HTTPError as e:
            raw = e.read()
            self._send(e.code, e.headers.get("Content-Type", "application/json"), raw)
            return True
        except Exception:
            return False

        self.send_response(upstream.status)
        self.send_header("Content-Type", upstream.headers.get("Content-Type", "text/event-stream"))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            while True:
                line = upstream.readline()
                if not line:
                    break
                self.wfile.write(line)
                self.wfile.flush()
        except Exception:
            pass
        finally:
            try:
                upstream.close()
            except Exception:
                pass
        return True

    def _proxy(self, method, body=None):
        got = self._proxy_raw(method, body)
        if got is None:
            return False
        status, ctype, raw = got

        if self.path.split("?")[0] == "/api/chat" and "json" in ctype:
            try:
                data = json.loads(raw.decode("utf-8"))
            except Exception:
                data = None
            if isinstance(data, dict) and not data.get("reply") and data.get("error"):
                data["source"] = "backend-error"
                raw = json.dumps(data).encode("utf-8")
            if isinstance(data, dict) and _is_tool_echo(data.get("reply")):
                data["reply"] = ""
                data["error"] = "the model returned a tool call without a result"
                data["source"] = "tool-echo"
                raw = json.dumps(data).encode("utf-8")

        self._send(status, ctype, raw)
        return True

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/ui/health", "/healthz"):
            self._json(200, {"ok": True, "service": "kyara-ui", "backend": BACKEND})
            return
        if path in PROXY_PATHS:
            if path == "/api/task/events":
                if self._proxy_stream():
                    return
                self._json(503, {"error": "backend unreachable"})
                return
            if self._proxy("GET"):
                return
            self._json(503, {"error": "backend unreachable"})
            return
        super().do_GET()

    def do_POST(self):
        path = self.path.split("?")[0]
        try:
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
        except Exception:
            self._json(400, {"error": "bad body"})
            return

        if path in PROXY_PATHS:
            if path in ("/api/chat/stream", "/api/research", "/api/task/events"):
                if self._proxy_stream(raw):
                    return
                self._json(503, {"error": "backend unreachable"})
                return
            if self._proxy("POST", raw):
                return
            if path == "/api/chat":
                self._json(
                    503,
                    {
                        "reply": "",
                        "error": "backend unreachable",
                        "source": "proxy-error",
                    },
                )
                return
            self._json(503, {"error": "backend unreachable"})
            return

        self._json(404, {"error": "not found"})


if __name__ == "__main__":
    import sys

    raw_port = os.environ.get("KYARA_UI_PORT") or os.environ.get("FRONTEND_PORT")
    if not raw_port:
        p = os.environ.get("PORT")
        backend_port = BACKEND.split(":")[-1] if ":" in BACKEND else "8787"
        if p and p != backend_port:
            raw_port = p
        else:
            raw_port = "7865"
    port = int(raw_port)

    print("=== Kyara UI Server ===", flush=True)
    print("Serving UI from: " + ROOT, flush=True)
    print("Frontend URL: http://127.0.0.1:" + str(port), flush=True)
    print("Backend Target: " + BACKEND, flush=True)

    try:
        req = urllib.request.Request(BACKEND + "/health", method="GET")
        with urllib.request.urlopen(req, timeout=3) as r:
            if r.status == 200:
                print("Backend Status: ONLINE (" + BACKEND + ")", flush=True)
            else:
                print("Backend Status: HTTP " + str(r.status) + " (" + BACKEND + ")", flush=True)
    except Exception:
        print("Backend Status: NOT DETECTED (" + BACKEND + ") - will proxy once online", flush=True)

    try:
        srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    except OSError as err:
        print("ERROR: Could not bind to port " + str(port) + ": " + str(err), flush=True)
        print("Hint: Check if another instance of server.py is already running.", flush=True)
        sys.exit(1)

    print("UI Server listening on http://127.0.0.1:" + str(port), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nUI Server stopped.", flush=True)
