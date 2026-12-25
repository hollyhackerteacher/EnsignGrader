import http.client
import io
import json
import time
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode
from unittest.mock import patch

from ensign_writing_helper.coach import coach, validate_coaching
from ensign_writing_helper.web import Handler, REQUESTS, SESSIONS, FAILED_LOGINS, SESSION_LOCK, SESSION_IDLE_SECONDS, public_weeks


EXAMPLE = {
    "what_works": "You connect effort with faith.",
    "revision_priorities": [
        {"focus": "Specific experience", "in_your_draft": "You mention AWS.",
         "try_this": "Describe one actual configuration problem, your action, and its result."},
        {"focus": "Technical connection", "in_your_draft": "The mechanism is not explained.",
         "try_this": "Explain what the service did and how it connects to your reflection."},
    ],
    "technical_connection_example": "For example, a VM can receive more memory during demand; use this only if it fits your experience.",
    "reflection_question": "What did you personally learn from a specific troubleshooting moment?",
}


class CoachTests(unittest.TestCase):
    def test_output_has_no_scoring_fields(self):
        self.assertEqual(validate_coaching(EXAMPLE), EXAMPLE)
        with self.assertRaises(ValueError):
            validate_coaching({**EXAMPLE, "score": 10})
        with self.assertRaises(ValueError):
            validate_coaching({**EXAMPLE, "what_works": "Your grade is 20/40."})

    def test_model_gets_assignment_and_draft_without_rubric(self):
        response = io.BytesIO(json.dumps({"message": {"content": json.dumps(EXAMPLE)}}).encode())
        assignment = public_weeks()[0]
        with patch("ensign_writing_helper.coach.urlopen", return_value=response) as request:
            result = coach("I tried AWS and prayed.", assignment, "phi4:14b", "http://model:11434")
        sent = json.loads(request.call_args.args[0].data)
        self.assertEqual(result, EXAMPLE)
        self.assertEqual(sent["messages"][1]["content"].count("I tried AWS and prayed."), 1)
        self.assertNotIn("rubric", sent["messages"][1]["content"].lower())
        self.assertNotIn("points", json.dumps(sent["format"]).lower())


class WebTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict("os.environ", {"HELPER_USER": "test-student", "HELPER_PASSWORD": "test-password"})
        self.environment.start()
        class QuietHandler(Handler):
            def log_message(self, *_args):
                pass
        REQUESTS.clear()
        with SESSION_LOCK:
            SESSIONS.clear()
            FAILED_LOGINS.clear()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        REQUESTS.clear()
        with SESSION_LOCK:
            SESSIONS.clear()
            FAILED_LOGINS.clear()
        self.environment.stop()

    def request(self, method, path, body=None, cookie=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        headers = {"Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        conn.close()
        return result

    def login(self):
        status, headers, _ = self.request("POST", "/login", urlencode({"username": "test-student", "password": "test-password"}))
        self.assertEqual(status, 303)
        return headers.get("Set-Cookie", "").split(";", 1)[0]

    def test_login_protects_page_assets_prompts_and_coaching(self):
        for path in ("/", "/app.js", "/style.css"):
            status, headers, _ = self.request("GET", path)
            self.assertEqual((status, headers.get("Location")), (303, "login?expired=1"))
        for path in ("/api/weeks", "/api/session"):
            status, _, _ = self.request("GET", path)
            self.assertEqual(status, 401)
        status, _, _ = self.request("POST", "/api/coach", json.dumps({"week": 1, "draft": "Text"}))
        self.assertEqual(status, 401)
        status, _, page = self.request("GET", "/login")
        self.assertEqual(status, 200)
        self.assertIn(b"15 minutes of inactivity", page)
        self.assertNotIn(b"Learning by the Spirit", page)

    def test_prompt_excludes_instructor_focus_after_login(self):
        cookie = self.login()
        status, _, body = self.request("GET", "/api/weeks", cookie=cookie)
        weeks = json.loads(body)["weeks"]
        self.assertEqual(status, 200)
        self.assertEqual(len(weeks), 7)
        self.assertEqual(set(weeks[0]), {"week", "title", "prompt"})
        self.assertNotIn("technical_focus", body.decode())

    def test_coaching_does_not_call_grader_or_store_submission(self):
        cookie = self.login()
        with patch("ensign_writing_helper.web.coach", return_value=EXAMPLE) as model:
            status, _, body = self.request("POST", "/api/coach", json.dumps({"week": 1, "draft": "My draft"}), cookie)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), EXAMPLE)
        self.assertEqual(model.call_args.args[0], "My draft")

    def test_rejects_invalid_input_and_limits_requests(self):
        cookie = self.login()
        status, _, _ = self.request("POST", "/api/coach", json.dumps({"week": 9, "draft": "Text"}), cookie)
        self.assertEqual(status, 400)
        with patch("ensign_writing_helper.web.coach", return_value=EXAMPLE) as model:
            for _ in range(12):
                status, _, _ = self.request("POST", "/api/coach", json.dumps({"week": 1, "draft": "Text"}), cookie)
                self.assertEqual(status, 200)
            status, _, body = self.request("POST", "/api/coach", json.dumps({"week": 1, "draft": "Text"}), cookie)
        self.assertEqual(status, 429)
        self.assertEqual(model.call_count, 12)
        self.assertIn(b"hourly feedback limit", body)

    def test_three_sessions_busy_message_and_signout_releases_slot(self):
        cookies = [self.login() for _ in range(3)]
        self.assertTrue(all(cookies))
        status, headers, _ = self.request("POST", "/login", urlencode({"username": "test-student", "password": "test-password"}))
        self.assertEqual((status, headers.get("Location")), (303, "login?busy=1"))
        self.assertNotIn("Set-Cookie", headers)
        status, _, page = self.request("GET", "/login?busy=1")
        self.assertEqual(status, 200)
        self.assertIn(b"busy with three active sessions", page)
        status, _, _ = self.request("POST", "/logout", cookie=cookies[0])
        self.assertEqual(status, 303)
        self.assertTrue(self.login())

    def test_inactivity_expires_session_and_frees_slot(self):
        cookies = [self.login() for _ in range(3)]
        with SESSION_LOCK:
            oldest = next(iter(SESSIONS))
            SESSIONS[oldest] = time.monotonic() - SESSION_IDLE_SECONDS - 1
        status, _, _ = self.request("GET", "/api/session", cookie=cookies[0])
        self.assertEqual(status, 401)
        self.assertTrue(self.login())


if __name__ == "__main__":
    unittest.main()
