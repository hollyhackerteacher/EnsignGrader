"""Session-limited web UI for student writing feedback."""

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .coach import coach


STATIC = Path(__file__).with_name("static")
WEEKS_FILE = Path(__file__).parent.parent / "examples" / "weeks.json"
LIMIT_LOCK = threading.Lock()
REQUESTS = {}
ACTIVE = threading.BoundedSemaphore(2)
MAX_REQUESTS_PER_HOUR = 12
SESSION_IDLE_SECONDS = 15 * 60
MAX_SESSIONS = 3
SESSION_LOCK = threading.Lock()
SESSIONS = {}
FAILED_LOGINS = {}
COOKIE_PATH = "/writing-helper/"


def load_weeks():
    weeks = json.loads(WEEKS_FILE.read_text(encoding="utf-8"))["weeks"]
    if (not isinstance(weeks, list) or len(weeks) != 7
            or any(type(item.get("week")) is not int or item["week"] != index
                   or not isinstance(item.get("title"), str)
                   or not isinstance(item.get("prompt"), str)
                   for index, item in enumerate(weeks, 1))):
        raise ValueError("Invalid course weeks")
    return weeks


def public_weeks():
    return [{"week": item["week"], "title": item["title"], "prompt": item["prompt"]}
            for item in load_weeks()]


def allowed(client):
    now = time.monotonic()
    with LIMIT_LOCK:
        recent = [when for when in REQUESTS.get(client, []) if now - when < 3600]
        if len(recent) >= MAX_REQUESTS_PER_HOUR:
            REQUESTS[client] = recent
            return False
        recent.append(now)
        REQUESTS[client] = recent
        return True


class Handler(BaseHTTPRequestHandler):
    def send_body(self, status, body, kind, headers=()):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; object-src 'none'; base-uri 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, status, value):
        self.send_body(status, json.dumps(value, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def redirect(self, location, headers=()):
        self.send_body(303, b"", "text/plain; charset=utf-8", (("Location", location), *headers))

    def session_token(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            return ""
        return cookie["ensign_helper_session"].value if "ensign_helper_session" in cookie else ""

    def authenticated(self, touch=True):
        token = self.session_token()
        if not token:
            return False
        key = hashlib.sha256(token.encode()).hexdigest()
        now = time.monotonic()
        with SESSION_LOCK:
            self.prune_sessions(now)
            if key not in SESSIONS:
                return False
            if touch:
                SESSIONS[key] = now
            return True

    @staticmethod
    def prune_sessions(now):
        for key, last in list(SESSIONS.items()):
            if now - last >= SESSION_IDLE_SECONDS:
                del SESSIONS[key]

    def require_login(self, api=False):
        if self.authenticated():
            return True
        if api:
            self.send_json(401, {"error": "Your session ended. Sign in again."})
        else:
            self.redirect("login?expired=1")
        return False

    def login_page(self, reason=""):
        messages = {
            "error": "Sign-in failed. Check the shared class username and password.",
            "busy": "The writing helper is busy with three active sessions. Please try again later.",
            "expired": "You were signed out after 15 minutes of inactivity. Sign in again to continue.",
            "signedout": "You have signed out.",
        }
        message = f'<p class="notice" role="alert">{messages[reason]}</p>' if reason in messages else ""
        page = (STATIC / "login.html").read_text(encoding="utf-8").replace("{{MESSAGE}}", message)
        self.send_body(200, page.encode(), "text/html; charset=utf-8")

    def login(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                raise ValueError("Invalid login request")
            fields = parse_qs(self.rfile.read(length).decode("utf-8"), keep_blank_values=True)
            username = fields.get("username", [""])[0]
            password = fields.get("password", [""])[0]
        except (ValueError, UnicodeDecodeError):
            self.redirect("login?error=1")
            return
        client = self.headers.get("X-Forwarded-For", "").split(",")[0].strip() or self.client_address[0]
        now = time.monotonic()
        with SESSION_LOCK:
            attempts = [when for when in FAILED_LOGINS.get(client, []) if now - when < 300]
            FAILED_LOGINS[client] = attempts
            if len(attempts) >= 10:
                self.send_body(429, b"Too many sign-in attempts. Try again in five minutes.", "text/plain; charset=utf-8")
                return
        correct = (hmac.compare_digest(username.encode(), os.environ["HELPER_USER"].encode())
                   and hmac.compare_digest(password.encode(), os.environ["HELPER_PASSWORD"].encode()))
        if not correct:
            with SESSION_LOCK:
                FAILED_LOGINS[client].append(now)
            self.redirect("login?error=1")
            return
        with SESSION_LOCK:
            self.prune_sessions(now)
            if len(SESSIONS) >= MAX_SESSIONS:
                self.redirect("login?busy=1")
                return
            token = secrets.token_urlsafe(32)
            SESSIONS[hashlib.sha256(token.encode()).hexdigest()] = now
            FAILED_LOGINS.pop(client, None)
        cookie = f"ensign_helper_session={token}; Path={COOKIE_PATH}; HttpOnly; Secure; SameSite=Strict"
        self.redirect("./", (("Set-Cookie", cookie),))

    def logout(self):
        token = self.session_token()
        if token:
            with SESSION_LOCK:
                SESSIONS.pop(hashlib.sha256(token.encode()).hexdigest(), None)
        cookie = f"ensign_helper_session=; Path={COOKIE_PATH}; Max-Age=0; HttpOnly; Secure; SameSite=Strict"
        self.redirect("login?signedout=1", (("Set-Cookie", cookie),))

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/health":
            self.send_json(200, {"status": "ok"})
        elif path == "/login":
            if self.authenticated():
                self.redirect("./")
            else:
                query = urlsplit(self.path).query
                reason = next((name for name in ("busy", "expired", "error", "signedout") if f"{name}=1" in query), "")
                self.login_page(reason)
        elif path == "/login.css":
            self.send_body(200, (STATIC / "login.css").read_bytes(), "text/css; charset=utf-8")
        elif not self.require_login(api=path.startswith("/api/")):
            return
        elif path == "/api/session":
            self.send_json(200, {"idle_timeout_seconds": SESSION_IDLE_SECONDS})
        elif path == "/api/weeks":
            try:
                self.send_json(200, {"weeks": public_weeks()})
            except (OSError, ValueError) as exc:
                self.send_json(500, {"error": str(exc)})
        elif path in ("/", "/index.html"):
            self.send_body(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/app.js":
            self.send_body(200, (STATIC / "app.js").read_bytes(), "application/javascript; charset=utf-8")
        elif path == "/style.css":
            self.send_body(200, (STATIC / "style.css").read_bytes(), "text/css; charset=utf-8")
        else:
            self.send_json(404, {"error": "Not found"})

    def do_POST(self):
        path = urlsplit(self.path).path
        if path == "/login":
            self.login()
            return
        if path == "/logout":
            self.logout()
            return
        if path != "/api/coach":
            self.send_json(404, {"error": "Not found"})
            return
        if not self.require_login(api=True):
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 60_000:
                raise ValueError("Draft must be under 60 KB")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("Invalid request")
            draft = payload.get("draft")
            if not isinstance(draft, str) or not draft.strip() or len(draft) > 30_000:
                raise ValueError("Paste a draft under 30,000 characters")
            week = payload.get("week")
            if type(week) is not int or not 1 <= week <= 7:
                raise ValueError("Choose a course week")
            assignment = load_weeks()[week - 1]
            if not assignment["prompt"].strip():
                raise ValueError("This week's prompt is unavailable")
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            self.send_json(400, {"error": str(exc)})
            return
        # Only Caddy can reach this loopback service; it sets X-Forwarded-For.
        client = self.headers.get("X-Forwarded-For", "").split(",")[0].strip() or self.client_address[0]
        if not allowed(client):
            self.send_json(429, {"error": "You've reached the hourly feedback limit. Try again later."})
            return
        if not ACTIVE.acquire(blocking=False):
            self.send_json(503, {"error": "The coach is busy. Please try again shortly."})
            return
        try:
            result = coach(draft, assignment, os.environ.get("OLLAMA_MODEL", "phi4:14b"),
                           os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"))
            self.send_json(200, result)
        except RuntimeError as exc:
            self.send_json(502, {"error": str(exc)})
        finally:
            ACTIVE.release()


def main():
    host = os.environ.get("HELPER_HOST", "127.0.0.1")
    port = int(os.environ.get("HELPER_PORT", "8083"))
    if not os.environ.get("HELPER_USER") or not os.environ.get("HELPER_PASSWORD"):
        raise SystemExit("Set HELPER_USER and HELPER_PASSWORD before starting the web app")
    print(f"Serving EnsignWritingHelper on {host}:{port}", flush=True)
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
