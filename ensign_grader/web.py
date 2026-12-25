"""Small browser UI for instructors. Put behind an HTTPS reverse proxy."""

import hmac
import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener, urlopen

from .cli import grade, grade_design, load_rubric
from . import bulk
from .documents import extract_uploaded_document
from .judgment import build_judgment_calls
from .store import (calibration_examples, recent_finalized_grades, recent_grades,
                    recommendation_week, save_recommendation, save_review, student_grades)
from .trends import summarize_recent


STATIC = Path(__file__).with_name("static")
RUBRIC_FILE = Path(__file__).parent.parent / "examples" / "rubric.json"
WEEKS_FILE = Path(__file__).parent.parent / "examples" / "weeks.json"
DESIGN_PROMPT_FILE = Path(__file__).parent.parent / "examples" / "design_it_environment.md"
DESIGN_RUBRIC_FILE = Path(__file__).parent.parent / "examples" / "design_it_environment_rubric.json"
SESSION_SECONDS = 30 * 60
SESSIONS = {}
FAILED_LOGINS = {}
AUTH_LOCK = threading.Lock()
DEEP_MODEL = "qwen3.5:27b-q4_K_M"
DEEP_LOCK = threading.BoundedSemaphore(1)
PONDER_BATCH_PATH = re.compile(
    r"/api/ponder-batches/([0-9a-f]{32})(?:/rows/(\d{1,3})(?:/(finalize|feedback|canvas-submission))?)?"
)
LOCAL_OPENER = build_opener(ProxyHandler({}))


def grade_batch_submission(submission, assignment, rubric, owner):
    week = assignment["week"]
    model = DEEP_MODEL if week == 8 else os.environ.get("OLLAMA_MODEL", "phi4:14b")
    try:
        calibration = calibration_examples(week, owner)
    except (OSError, sqlite3.Error):
        calibration = []
    if week == 8:
        evidence = ("[Canvas ZIP text extraction. Embedded visuals and appendix image scores may not "
                    "appear in text. Use the document metadata and extracted diagram text as evidence; "
                    "do not deduct solely for extraction limits. Flag original visuals and Part A page "
                    "layout for instructor inspection.]\n\n" + submission)
        with DEEP_LOCK:
            result = grade_design(evidence, rubric, model, os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"),
                                  300, assignment_prompt=assignment["prompt"], calibration=calibration)
    else:
        result = grade(submission, rubric, model, os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"),
                       120, assignment_prompt=assignment["prompt"], technical_focus=assignment.get("technical_focus"),
                       calibration=calibration, week_number=week)
    result["judgment_calls"] = build_judgment_calls(submission, rubric, result)
    return {"model": model, "week": week, "assignment_title": assignment["title"],
            "assignment_prompt": assignment["prompt"], **result}


def load_weeks():
    data = json.loads(WEEKS_FILE.read_text(encoding="utf-8"))
    weeks = data.get("weeks")
    if not isinstance(weeks, list) or len(weeks) != 7:
        raise ValueError("Configure exactly seven course weeks")
    for number, item in enumerate(weeks, start=1):
        if (not isinstance(item, dict) or type(item.get("week")) is not int
                or item["week"] != number or not isinstance(item.get("title"), str)
                or not item["title"].strip() or not isinstance(item.get("prompt"), str)):
            raise ValueError(f"Invalid Week {number} configuration")
    return weeks + [{"week": 8, "title": "Design an IT Environment with AI",
                     "prompt": DESIGN_PROMPT_FILE.read_text(encoding="utf-8"), "assignment_type": "design"}]


def rubric_for_week(week):
    return load_rubric(DESIGN_RUBRIC_FILE if week == 8 else RUBRIC_FILE)


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, body, content_type, headers=()):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; object-src 'none'; base-uri 'none'")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, data, headers=()):
        self._send(status, json.dumps(data).encode(), "application/json; charset=utf-8", headers)

    def _session_token(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            return ""
        return cookie["ensign_session"].value if "ensign_session" in cookie else ""

    def _authenticated(self, *, activity=False):
        self.authenticated_user = None
        token = self._session_token()
        if not token:
            return False
        key = hashlib.sha256(token.encode()).hexdigest()
        with AUTH_LOCK:
            now = time.monotonic()
            self._prune_sessions(now)
            session = SESSIONS.get(key)
            if session is None:
                return False
            if activity:
                session["last"] = now
            self.authenticated_user = session["owner"]
            self.session_remaining_ms = max(1, int((SESSION_SECONDS - (now - session["last"])) * 1000))
        return True

    @staticmethod
    def _prune_sessions(now):
        for key, session in list(SESSIONS.items()):
            if now - session["last"] >= SESSION_SECONDS:
                del SESSIONS[key]

    def _require_login(self, api=False, *, activity=False):
        if self._authenticated(activity=activity):
            return True
        if api:
            self._json(401, {"error": "Please sign in again."})
        else:
            self._redirect("/login?expired=1")
        return False

    def _redirect(self, location, headers=()):
        self._send(303, b"", "text/plain; charset=utf-8", (("Location", location), *headers))

    def _login_page(self, reason=""):
        page = (STATIC / "login.html").read_text(encoding="utf-8")
        messages = {"error": "Sign-in failed. Check your credentials and try again.",
                    "expired": "Your session expired. Sessions end after 30 minutes of inactivity. Sign in again to continue."}
        message = f'<p class="login-error" role="alert">{messages[reason]}</p>' if reason in messages else ""
        self._send(200, page.replace("{{ERROR}}", message).encode(), "text/html; charset=utf-8")

    def _login(self):
        if self._authenticated():
            self._redirect("/")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                raise ValueError("Invalid sign-in request")
            fields = parse_qs(self.rfile.read(length).decode("utf-8"), keep_blank_values=True)
            username = fields.get("username", [""])[0]
            password = fields.get("password", [""])[0]
        except (ValueError, UnicodeDecodeError):
            self._redirect("/login?error=1")
            return
        # Caddy supplies the client IP; the app itself listens only on loopback.
        client = self.headers.get("X-Forwarded-For", "").split(",")[0].strip() or self.client_address[0]
        now = time.monotonic()
        with AUTH_LOCK:
            attempts = [when for when in FAILED_LOGINS.get(client, []) if now - when < 300]
            FAILED_LOGINS[client] = attempts
            blocked = len(attempts) >= 5
        if blocked:
            self._send(429, b"Too many sign-in attempts. Try again in five minutes.", "text/plain; charset=utf-8")
            return
        original = (hmac.compare_digest(username.encode(), os.environ.get("GRADER_USER", "instructor").encode())
                    and hmac.compare_digest(password.encode(), os.environ["GRADER_PASSWORD"].encode()))
        test = (hmac.compare_digest(username.encode(), b"instructortestuser")
                and hmac.compare_digest(password.encode(), os.environ["GRADER_TEST_PASSWORD"].encode()))
        ta = False
        ta_user = os.environ.get("GRADER_TA_USER")
        ta_record = os.environ.get("GRADER_TA_PASSWORD_HASH", "")
        if ta_user and hmac.compare_digest(username.encode(), ta_user.encode()):
            try:
                salt_hex, hash_hex = ta_record.split(":", 1)
                salt, expected = bytes.fromhex(salt_hex), bytes.fromhex(hash_hex)
                if len(salt) == 16 and len(expected) == 32:
                    ta = hmac.compare_digest(
                        hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 260000), expected)
            except ValueError:
                pass
        if not (original or test or ta):
            with AUTH_LOCK:
                FAILED_LOGINS[client].append(now)
            self._redirect("/login?error=1")
            return
        with AUTH_LOCK:
            now = time.monotonic()
            self._prune_sessions(now)
            owner = "instructor" if original or ta else "instructortestuser"
            token = secrets.token_urlsafe(32)
            FAILED_LOGINS.pop(client, None)
            SESSIONS[hashlib.sha256(token.encode()).hexdigest()] = {"owner": owner, "last": now}
        self._redirect("/", (("Set-Cookie", f"ensign_session={token}; Path=/; HttpOnly; Secure; SameSite=Strict"),))

    def _logout(self):
        token = self._session_token()
        if token:
            with AUTH_LOCK:
                SESSIONS.pop(hashlib.sha256(token.encode()).hexdigest(), None)
        self._redirect("/login", (("Set-Cookie", "ensign_session=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Strict"),))

    def _session_status(self):
        self._json(200, {"idle_timeout_seconds": SESSION_SECONDS,
                         "remaining_ms": self.session_remaining_ms, "user": self.authenticated_user})

    def _student_id(self, value):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
            raise ValueError("Choose a student from your roster")
        request = Request(f"http://127.0.0.1:8765/api/students/{value}", headers={
            "Host": os.environ.get("ENSIGN_ROSTER_HOST", "ensigngrader.fireboltservices.com"),
            "Cookie": f"ensign_session={self._session_token()}",
        })
        try:
            with LOCAL_OPENER.open(request, timeout=5) as response:
                if response.status != 200:
                    raise ValueError("Could not verify the student")
        except HTTPError as exc:
            if exc.code == 404:
                raise ValueError("Choose a student from your roster") from exc
            raise ValueError("Could not verify the roster. Sign in again or retry.") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ValueError("The roster is temporarily unavailable. Retry before finalizing.") from exc
        return value

    def _roster(self):
        request = Request("http://127.0.0.1:8765/api/students", headers={
            "Host": os.environ.get("ENSIGN_ROSTER_HOST", "ensigngrader.fireboltservices.com"),
            "Cookie": f"ensign_session={self._session_token()}",
        })
        try:
            with LOCAL_OPENER.open(request, timeout=5) as response:
                return json.load(response)["students"]
        except (OSError, ValueError, KeyError):
            return []

    def _finalize_ponder_row(self, batch_id, position, expected_total):
        owner = self.authenticated_user
        draft = bulk.draft(owner, batch_id, position)
        if draft is None:
            raise ValueError("Batch submission unavailable.")
        if draft["final_total"] is not None:
            return {"total": draft["final_total"]}
        result = draft["result"]
        if (draft["warning"] or not draft["submission"] or type(expected_total) is not int
                or expected_total != result.get("recommended_total")):
            raise ValueError("Open Review to confirm the student and score before finalizing.")
        student = draft["student_id"]
        if not student:
            name = " ".join(draft["name"].split()).casefold()
            matches = [item["id"] for item in self._roster()
                       if " ".join(item["name"].split()).casefold() == name]
            if len(matches) != 1:
                raise ValueError("Open Review and choose the student from your roster.")
            student = matches[0]
        criteria = result["criteria"]
        scores = {item["name"]: item["points"] for item in criteria}
        if any(type(points) is not int for points in scores.values()) or sum(scores.values()) != expected_total:
            raise ValueError("Open Review to check the rubric before finalizing.")
        return save_review(result["record_id"], {item["name"]: item["rating"] for item in criteria},
                           scores, expected_total, "",
                           result["rubric"], owner, self._student_id(student),
                           result["student_feedback"], batch=True)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/health":
            self._json(200, {"status": "ok"})
        elif path == "/login":
            if self._authenticated():
                self._redirect("/")
            else:
                query = urlsplit(self.path).query
                reason = next((name for name in ("expired", "error") if f"{name}=1" in query), "")
                self._login_page(reason)
        elif path == "/login.css":
            self._send(200, (STATIC / "login.css").read_bytes(), "text/css; charset=utf-8")
        elif path == "/session.js":
            self._send(200, (STATIC / "session.js").read_bytes(), "application/javascript; charset=utf-8")
        elif not self._require_login(api=path.startswith("/api/")):
            return
        elif path in ("/", "/index.html"):
            self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/app.js":
            self._send(200, (STATIC / "app.js").read_bytes(), "application/javascript; charset=utf-8")
        elif path in ("/style.css", "/ponder-review.css"):
            self._send(200, (STATIC / path[1:]).read_bytes(), "text/css; charset=utf-8")
        elif path == "/api/session":
            self._session_status()
        elif path == "/api/ponder-batches":
            self._json(200, {"batches": bulk.batches(self.authenticated_user)})
        elif match := PONDER_BATCH_PATH.fullmatch(path):
            batch_id, position, action = match.groups()
            if action == "feedback":
                feedback = bulk.final_feedback(self.authenticated_user, batch_id, int(position))
                result = {"feedback": feedback} if feedback and feedback.strip() else None
            else:
                result = (bulk.draft(self.authenticated_user, batch_id, int(position)) if position
                          else bulk.batch(self.authenticated_user, batch_id)) if action is None else None
            if result is None:
                self._json(404, {"error": "Batch submission unavailable."})
            else:
                self._json(200, result)
        elif path == "/api/student-grades":
            try:
                self._json(200, {"grades": student_grades(self.authenticated_user, load_rubric(RUBRIC_FILE),
                                                         load_rubric(DESIGN_RUBRIC_FILE))})
            except (OSError, ValueError, sqlite3.Error):
                self._json(500, {"error": "Could not load Ponder grades."})
        elif path == "/api/recent-finalized":
            try:
                self._json(200, {"grades": recent_finalized_grades(self.authenticated_user)})
            except (OSError, sqlite3.Error) as exc:
                self._json(500, {"error": f"Could not load finalized grades: {exc}"})
        elif path == "/api/model-status":
            model = DEEP_MODEL if parse_qs(urlsplit(self.path).query).get("model") == ["deep"] else os.environ.get("OLLAMA_MODEL", "phi4:14b")
            endpoint = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/") + "/api/tags"
            try:
                with urlopen(Request(endpoint), timeout=5) as response:
                    models = json.load(response)["models"]
                if not any(item.get("name") == model for item in models):
                    self._json(503, {"code": "MODEL_MISSING", "error": f"Ollama is reachable, but {model} is not installed."})
                else:
                    self._json(200, {"status": "ok", "model": model})
            except (HTTPError, URLError, TimeoutError, OSError, ValueError, KeyError, TypeError) as exc:
                self._json(502, {"code": "MODEL_UNREACHABLE", "error": f"The VPS could not check Ollama at {endpoint}: {exc}"})
        elif path in ("/api/rubric", "/api/example-rubric"):
            try:
                week_text = parse_qs(urlsplit(self.path).query).get("week", ["1"])[0]
                if week_text not in {str(i) for i in range(1, 9)}:
                    raise ValueError("Choose a valid assignment")
                self._json(200, rubric_for_week(int(week_text)))
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                self._json(500, {"error": str(exc)})
        elif path == "/api/weeks":
            try:
                self._json(200, {"weeks": load_weeks()})
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                self._json(500, {"error": str(exc)})
        else:
            self._json(404, {"error": "Not found"})

    def do_POST(self):
        if self.path == "/login":
            self._login()
            return
        if self.path == "/logout":
            if self._require_login():
                self._logout()
            return
        if self.path == "/api/session":
            if self.headers.get("X-Ensign-Activity") != "1":
                self._json(403, {"error": "Open Ensign Grader to renew your session."})
            elif self._require_login(api=True, activity=True):
                self._session_status()
            return
        batch_route = PONDER_BATCH_PATH.fullmatch(self.path)
        if self.path not in ("/api/grade", "/api/deepen", "/api/review", "/api/trends", "/api/ponder-batches") and not batch_route:
            self._json(404, {"error": "Not found"})
            return
        if not self._require_login(api=True):
            return
        if self.path == "/api/ponder-batches":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                week = int(self.headers.get("X-Ensign-Week", "0"))
                if not 0 < length <= bulk.LIMIT or self.headers.get_content_type() != "application/octet-stream":
                    raise ValueError("Choose a Canvas submissions ZIP up to 50 MB.")
                if not 1 <= week <= 8:
                    raise ValueError("Choose an assignment.")
                assignment = load_weeks()[week - 1]
                if not assignment["prompt"].strip():
                    raise ValueError("Choose a week with a saved Ponder prompt.")
                rows = bulk.parse_archive(self.rfile.read(length))
                batch_id = bulk.enqueue(self.authenticated_user, assignment, rubric_for_week(week), rows, self._roster())
                self._json(202, {"id": batch_id})
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except (OSError, sqlite3.Error):
                self._json(500, {"error": "Could not save the Ponder batch."})
            return
        if batch_route:
            batch_id, position, action = batch_route.groups()
            if not position or action == "feedback" or self.headers.get_content_type() != "application/json":
                self._json(404, {"error": "Batch action unavailable."})
                return
            if action is None:
                success = bulk.retry(self.authenticated_user, batch_id, int(position))
                self._json(202 if success else 404, {"queued": success})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 4096:
                    raise ValueError("Send a valid batch action.")
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise ValueError("Send a valid batch action.")
                if action == "finalize":
                    result = self._finalize_ponder_row(batch_id, int(position), payload.get("total"))
                else:
                    submitted = payload.get("submitted")
                    if type(submitted) is not bool:
                        raise ValueError("Choose whether the grade was submitted to Canvas.")
                    result = bulk.mark_canvas_submission(self.authenticated_user, batch_id, int(position), submitted)
                    if result is None:
                        raise ValueError("Finalize the grade before marking it as submitted to Canvas.")
                self._json(200, result)
            except (ValueError, KeyError) as exc:
                self._json(400, {"error": str(exc)})
            except sqlite3.Error:
                self._json(500, {"error": "Could not update the Ponder batch."})
            return
        if self.path == "/api/trends":
            try:
                rubric = load_rubric(RUBRIC_FILE)
                recent = [row for row in recent_grades(self.authenticated_user) if row["week"] <= 7]
                focus = {item["week"]: item.get("technical_focus", "") for item in load_weeks()
                         if any(row["week"] == item["week"] for row in recent)}
                summary = summarize_recent(recent, rubric,
                                           os.environ.get("OLLAMA_MODEL", "phi4:14b"),
                                           os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"),
                                           technical_focus=focus)
                self._json(200, summary)
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except (OSError, sqlite3.Error) as exc:
                self._json(500, {"error": f"Could not read grading history: {exc}"})
            except RuntimeError as exc:
                self._json(502, {"error": str(exc)})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            max_length = 14_100_000 if self.path in ("/api/grade", "/api/deepen") else 65_536
            if not 0 < length <= max_length:
                raise ValueError("Request is too large")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("Send a valid form")
            if self.path == "/api/review":
                if self.headers.get_content_type() != "application/json":
                    raise ValueError("Send this action from Ensign Grader")
                student_id = self._student_id(payload.get("student_id"))
                record_id = payload.get("record_id")
                if not isinstance(record_id, str) or not re.fullmatch(r"[0-9a-f]{32}", record_id):
                    raise ValueError("Invalid grading decision")
                batch_rubric = bulk.rubric_for_record(self.authenticated_user, record_id)
                rubric = batch_rubric or rubric_for_week(recommendation_week(record_id, self.authenticated_user))
                decision = save_review(record_id, payload.get("ratings"),
                                       payload.get("scores"), payload.get("total"),
                                       payload.get("note", ""), rubric, self.authenticated_user,
                                       student_id, payload.get("feedback", ""), batch=batch_rubric is not None)
                self._json(200, decision)
                return
            week = payload.get("week")
            if type(week) is not int or not 1 <= week <= 8:
                raise ValueError("Choose an assignment")
            submission = payload.get("submission", "")
            if not isinstance(submission, str) or len(submission) > 100_000:
                raise ValueError("Paste a submission under 100,000 characters")
            upload = payload.get("document")
            if upload is not None:
                if week != 8 or not isinstance(upload, dict):
                    raise ValueError("Document uploads are available for the design assignment")
                extracted = extract_uploaded_document(upload.get("name"), upload.get("base64"))
                submission = f"{extracted}\n\n[Instructor-provided additional text]\n{submission}" if submission.strip() else extracted
            if not submission.strip() or len(submission) > 120_000:
                raise ValueError("Paste or upload a submission under 120,000 characters")
            assignment = load_weeks()[week - 1]
            if not assignment["prompt"].strip():
                raise ValueError(f"Week {week} prompt has not been configured yet")
            rubric = rubric_for_week(week)
            try:
                calibration = calibration_examples(week, self.authenticated_user)
            except (OSError, sqlite3.Error):
                calibration = []
            deep = self.path == "/api/deepen"
            if deep and week == 8:
                raise ValueError("The design assignment already uses Qwen for its main review")
            needs_qwen = deep or week == 8
            if needs_qwen and not DEEP_LOCK.acquire(blocking=False):
                self._json(503, {"code": "DEEP_BUSY", "error": "Qwen is already reviewing a submission. Try again after it finishes."})
                return
            model = DEEP_MODEL if needs_qwen else os.environ.get("OLLAMA_MODEL", "phi4:14b")
            try:
                if week == 8:
                    result = grade_design(submission, rubric, model, os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"), 300, assignment_prompt=assignment["prompt"], calibration=calibration)
                else:
                    result = grade(submission, rubric, model, os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"), 180 if deep else 120, assignment_prompt=assignment["prompt"], technical_focus=assignment.get("technical_focus"), calibration=calibration, week_number=week)
            finally:
                if needs_qwen:
                    DEEP_LOCK.release()
            result["judgment_calls"] = build_judgment_calls(submission, rubric, result)
            if deep:
                self._json(200, {"model": model, "week": week, "assignment_title": assignment["title"], "rubric": rubric, **result})
                return
            try:
                record_id = save_recommendation(week, assignment["title"], result, self.authenticated_user)
                storage_warning = None
            except (OSError, sqlite3.Error):
                record_id = None
                storage_warning = "This result could not be saved for instructor review or trends."
            self._json(200, {"assignment": rubric["assignment"], "week": week, "assignment_title": assignment["title"], "assignment_prompt": assignment["prompt"], "rubric": rubric, "model": model, "record_id": record_id, "storage_warning": storage_warning, **result})
        except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            self._json(400, {"error": str(exc)})
        except OSError as exc:
            self._json(500, {"error": str(exc)})
        except RuntimeError as exc:
            self._json(502, {"code": "MODEL_ERROR", "error": str(exc)})
        except sqlite3.Error as exc:
            self._json(500, {"error": f"Could not save instructor decision: {exc}"})


def main():
    host = os.environ.get("GRADER_HOST", "127.0.0.1")
    port = int(os.environ.get("GRADER_PORT", "8080"))
    if not os.environ.get("GRADER_PASSWORD") or not os.environ.get("GRADER_TEST_PASSWORD"):
        raise SystemExit("Set GRADER_PASSWORD and GRADER_TEST_PASSWORD before starting the web app")
    print(f"Serving EnsignGrader on {host}:{port}", flush=True)
    bulk.initialize()
    threading.Thread(target=bulk.run, args=(grade_batch_submission,), daemon=True).start()
    print("Local Ponder batch worker started", flush=True)
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
