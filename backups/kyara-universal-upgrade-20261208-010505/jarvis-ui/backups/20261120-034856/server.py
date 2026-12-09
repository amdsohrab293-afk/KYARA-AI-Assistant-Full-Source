import json
import os
import re
import urllib.error
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.environ.get("KYARA_BACKEND", "http://127.0.0.1:8787")
ENDPOINT = "https://routellm.abacus.ai/v1/chat/completions"
MODEL = "route-llm"

PROXY_PATHS = (
    "/api/chat",
    "/api/chat/stream",
    "/api/stt",
    "/api/stt/status",
    "/api/tts/audio",
    "/api/speak",
    "/api/tts",
    "/api/tts/voice",
    "/api/nvidia/status",
    "/api/models",
    "/api/tools",
    "/api/tools/pending",
    "/api/tools/approve",
    "/api/sessions",
    "/api/sessions/reset",
    "/api/skills",
    "/api/health",
    "/health",
)

SYSTEM = (
    "You are KYARA, a calm and precise assistant. "
    "Answer in at most two short sentences, under 220 characters, plain text only."
)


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
        self.wfile.write(raw)

    def _proxy_raw(self, method, body=None):
        path = self.path.split("?")[0]
        url = BACKEND + path
        req = urllib.request.Request(url, data=body, method=method)
        ctype = self.headers.get("Content-Type")
        if ctype:
            req.add_header("Content-Type", ctype)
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
        self.wfile.write(raw)

    def _proxy_stream(self, body=None):
        path = self.path.split("?")[0]
        url = BACKEND + path
        req = urllib.request.Request(url, data=body, method="POST")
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
                chunk = upstream.read(512)
                if not chunk:
                    break
                self.wfile.write(chunk)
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
                try:
                    message = str(json.loads((body or b"{}").decode("utf-8")).get("message", ""))[:2000]
                except Exception:
                    message = ""
                data["reply"] = remote_reply(message) or local_reply(message)
                data["source"] = "fallback"
                raw = json.dumps(data).encode("utf-8")

        self._send(status, ctype, raw)
        return True

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in PROXY_PATHS:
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
            if path == "/api/chat/stream":
                if self._proxy_stream(raw):
                    return
                self._json(503, {"error": "backend unreachable"})
                return
            if self._proxy("POST", raw):
                return
            if path == "/api/chat":
                try:
                    message = str(json.loads(raw.decode("utf-8") or "{}").get("message", ""))[:2000]
                except Exception:
                    message = ""
                reply = remote_reply(message) or local_reply(message)
                self._json(200, {"reply": reply, "error": None, "source": "fallback"})
                return
            self._json(503, {"error": "backend unreachable"})
            return

        self._json(404, {"error": "not found"})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "7865"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print("serving " + ROOT + " on " + str(port), flush=True)
    srv.serve_forever()
