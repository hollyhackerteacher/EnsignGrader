import io
import http.client
import json
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode
from unittest.mock import patch

from ensign_grader.cli import load_rubric
from ensign_grader import bulk
from ensign_grader.web import AUTH_LOCK, FAILED_LOGINS, SESSIONS, SESSION_SECONDS, Handler


class WebTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = self.temp.name + "/grades.sqlite3"
        self.environment = patch.dict("os.environ", {"GRADER_DB_PATH": self.db_path})
        self.environment.start()

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def handler(self, payload):
        body = json.dumps(payload).encode()
        handler = Handler.__new__(Handler)
        handler.path = "/api/grade"
        handler.headers = {"Content-Length": str(len(body))}
        handler.rfile = io.BytesIO(body)
        responses = []
        handler._json = lambda status, data: responses.append((status, data))
        handler._require_login = lambda api=False: True
        handler.authenticated_user = "instructor"
        return handler, responses

    def test_design_assignment_uses_separate_rubric_and_model_route(self):
        from ensign_grader.web import load_weeks, rubric_for_week
        rubric = rubric_for_week(8)
        self.assertEqual(load_weeks()[-1]["title"], "Design an IT Environment with AI")
        self.assertEqual([area["max_points"] for area in rubric["criteria"]], [8, 10, 8, 4, 10])
        self.assertIn("one Word document or PDF", load_weeks()[-1]["prompt"])
        handler, responses = self.handler({"week": 8, "submission": "My design plan"})
        result = {"summary": "Design evidence", "student_feedback": "You explain your plan.",
                  "recommended_total": 20, "possible_total": 40,
                  "criteria": [{"name": area["name"], "rating": "Partial", "points": 4, "feedback": "Some detail."}
                               for area in rubric["criteria"]]}
        with patch("ensign_grader.web.grade_design", return_value=result) as design, patch("ensign_grader.web.grade") as ponder:
            handler.do_POST()
        self.assertEqual(responses[0][0], 200)
        self.assertEqual(responses[0][1]["model"], "qwen3.5:27b-q4_K_M")
        self.assertEqual(len(responses[0][1]["rubric"]["criteria"]), 5)
        self.assertIn("ensignsuccess.corp", design.call_args.kwargs["assignment_prompt"])
        ponder.assert_not_called()
        self.assertEqual(design.call_args.args[0], "My design plan")

    def test_design_document_text_is_extracted_before_model_call(self):
        handler, responses = self.handler({"week": 8, "document": {"name": "plan.docx", "base64": "ignored"}})
        result = {"summary": "Design", "student_feedback": "You planned groups.", "criteria": [],
                  "recommended_total": 0, "possible_total": 40}
        with patch("ensign_grader.web.extract_uploaded_document", return_value="[Document: Word]\nOU diagram") as extract, \
                patch("ensign_grader.web.grade_design", return_value=result) as design:
            handler.do_POST()
        self.assertEqual(responses[0][0], 200)
        extract.assert_called_once_with("plan.docx", "ignored")
        self.assertIn("OU diagram", design.call_args.args[0])

    def test_ponder_summary_does_not_mix_design_rubric(self):
        handler, responses = self.handler({})
        handler.path = "/api/trends"
        history = [{"week": 2, "recommendation": {"criteria": []}},
                   {"week": 8, "recommendation": {"criteria": []}}]
        with patch("ensign_grader.web.recent_grades", return_value=history), \
                patch("ensign_grader.web.summarize_recent", return_value={"submission_count": 1}) as summary:
            handler.do_POST()
        self.assertEqual(responses[0][0], 200)
        self.assertEqual([row["week"] for row in summary.call_args.args[0]], [2])

    def test_grades_valid_submission(self):
        handler, responses = self.handler({"week": 1, "submission": "A class example", "rubric": {"assignment": "Fake"}})
        result = {"summary": "Good", "student_feedback": "You gave a useful example. AI was used to assist with reviewing this submission for grading. Final grading decisions and scores are made by the professor.", "recommended_total": 3, "possible_total": 40, "criteria": [{"name": "Evidence", "points": 3, "feedback": "Example given"}]}
        with patch.dict("os.environ", {"GRADER_PASSWORD": "secret", "OLLAMA_MODEL": "test-model"}), patch("ensign_grader.web.grade", return_value=result) as grade:
            handler.do_POST()
        self.assertEqual(responses[0][0], 200)
        self.assertEqual(responses[0][1]["model"], "test-model")
        self.assertEqual(responses[0][1]["week"], 1)
        self.assertIn("Final grading decisions", responses[0][1]["student_feedback"])
        self.assertEqual(grade.call_args.args[0], "A class example")
        self.assertEqual(grade.call_args.args[1]["assignment"], "Ponder Assignments")
        self.assertEqual(sum(item["max_points"] for item in grade.call_args.args[1]["criteria"]), 40)
        self.assertIn("learning by faith", grade.call_args.kwargs["assignment_prompt"])
        self.assertEqual(grade.call_args.kwargs["week_number"], 1)

    def test_deeper_review_uses_qwen_without_saving_another_grade(self):
        handler, responses = self.handler({"week": 2, "submission": "A detailed class example"})
        handler.path = "/api/deepen"
        result = {"summary": "Second opinion", "recommended_total": 31, "possible_total": 40,
                  "student_feedback": "You connected the technical mechanism to your reflection.",
                  "criteria": [{"name": "Life Experience Reflection", "rating": "Proficient", "points": 8, "feedback": "Detailed example."}]}
        with patch("ensign_grader.web.grade", return_value=result) as grade, patch("ensign_grader.web.save_recommendation") as save:
            handler.do_POST()
        self.assertEqual(responses[0][0], 200)
        self.assertEqual(responses[0][1]["model"], "qwen3.5:27b-q4_K_M")
        self.assertNotIn("record_id", responses[0][1])
        self.assertEqual(grade.call_args.args[2], "qwen3.5:27b-q4_K_M")
        self.assertEqual(grade.call_args.args[4], 180)
        save.assert_not_called()

    def test_deeper_review_requires_login(self):
        handler, responses = self.handler({"week": 2, "submission": "A detailed class example"})
        handler.path = "/api/deepen"
        handler._require_login = lambda api=False: False
        with patch("ensign_grader.web.grade") as grade:
            handler.do_POST()
        self.assertEqual(responses, [])
        grade.assert_not_called()

    def test_rejects_week_without_prompt(self):
        rubric = {"assignment": "Ponder", "criteria": [{"name": "Evidence", "description": "Use evidence", "max_points": 4}]}
        handler, responses = self.handler({"week": 7, "submission": "A class example", "rubric": rubric})
        from ensign_grader.web import load_weeks
        weeks = load_weeks()
        weeks[6] = {**weeks[6], "prompt": ""}
        with patch.dict("os.environ", {"GRADER_PASSWORD": "secret"}), patch("ensign_grader.web.load_weeks", return_value=weeks), patch("ensign_grader.web.grade") as grade:
            handler.do_POST()
        self.assertEqual(responses[0][0], 400)
        self.assertIn("not been configured", responses[0][1]["error"])
        grade.assert_not_called()

    def test_week_two_includes_all_assignment_questions(self):
        rubric = {"assignment": "Ponder", "criteria": [{"name": "Evidence", "description": "Use evidence", "max_points": 4}]}
        handler, responses = self.handler({"week": 2, "submission": "A class example", "rubric": rubric})
        result = {"summary": "Good", "criteria": [{"name": "Evidence", "points": 3, "feedback": "Example given"}]}
        with patch.dict("os.environ", {"GRADER_PASSWORD": "secret"}), patch("ensign_grader.web.grade", return_value=result) as grade:
            handler.do_POST()
        self.assertEqual(responses[0][0], 200)
        prompt = grade.call_args.kwargs["assignment_prompt"]
        self.assertIn("How can virtualization be used", prompt)
        self.assertIn("How do you think this talk would sound today", prompt)
        self.assertIn("increase your testimony", prompt)
        self.assertIn("do not infer technical depth or full credit", grade.call_args.kwargs["technical_focus"])
        self.assertIn("CPU or memory", grade.call_args.kwargs["technical_focus"])

    def test_week_five_includes_followup_questions(self):
        rubric = {"assignment": "Ponder", "criteria": [{"name": "Evidence", "description": "Use evidence", "max_points": 4}]}
        handler, responses = self.handler({"week": 5, "submission": "A class example", "rubric": rubric})
        result = {"summary": "Good", "criteria": [{"name": "Evidence", "points": 3, "feedback": "Example given"}]}
        with patch.dict("os.environ", {"GRADER_PASSWORD": "secret"}), patch("ensign_grader.web.grade", return_value=result) as grade:
            handler.do_POST()
        self.assertEqual(responses[0][0], 200)
        prompt = grade.call_args.kwargs["assignment_prompt"]
        self.assertIn("spiritual security", prompt)
        self.assertIn("identity-based security", prompt)
        self.assertIn("church systems", prompt)

    def test_week_six_includes_troubleshooting_questions(self):
        rubric = {"assignment": "Ponder", "criteria": [{"name": "Evidence", "description": "Use evidence", "max_points": 4}]}
        handler, responses = self.handler({"week": 6, "submission": "A class example", "rubric": rubric})
        result = {"summary": "Good", "criteria": [{"name": "Evidence", "points": 3, "feedback": "Example given"}]}
        with patch.dict("os.environ", {"GRADER_PASSWORD": "secret"}), patch("ensign_grader.web.grade", return_value=result) as grade:
            handler.do_POST()
        self.assertEqual(responses[0][0], 200)
        prompt = grade.call_args.kwargs["assignment_prompt"]
        self.assertIn("why does it matter", prompt)
        self.assertIn("troubleshooting techniques", prompt)
        self.assertIn("additional insights", prompt)

    def test_week_seven_includes_final_project_questions(self):
        rubric = {"assignment": "Ponder", "criteria": [{"name": "Evidence", "description": "Use evidence", "max_points": 4}]}
        handler, responses = self.handler({"week": 7, "submission": "A class example", "rubric": rubric})
        result = {"summary": "Good", "criteria": [{"name": "Evidence", "points": 3, "feedback": "Example given"}]}
        with patch.dict("os.environ", {"GRADER_PASSWORD": "secret"}), patch("ensign_grader.web.grade", return_value=result) as grade:
            handler.do_POST()
        self.assertEqual(responses[0][0], 200)
        prompt = grade.call_args.kwargs["assignment_prompt"]
        self.assertIn("Why did I do this project?", prompt)
        self.assertIn("What did I learn about myself", prompt)
        self.assertIn("impact others or the field itself", prompt)


class LoginFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict("os.environ", {"GRADER_PASSWORD": "test-secret", "GRADER_USER": "instructor",
                                                   "GRADER_TEST_PASSWORD": "test-account-secret",
                                                   "GRADER_DB_PATH": self.temp.name + "/grades.sqlite3"})
        self.environment.start()
        bulk.initialize()
        with AUTH_LOCK:
            SESSIONS.clear()
            FAILED_LOGINS.clear()
        class QuietHandler(Handler):
            def log_message(self, *_args):
                pass
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.environment.stop()
        self.temp.cleanup()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        connection.close()
        return result

    def test_login_protects_page_assets_and_api_then_logout_revokes_session(self):
        for path in ("/", "/index.html", "/app.js", "/style.css"):
            status, headers, _ = self.request("GET", path)
            self.assertEqual((status, headers["Location"]), (303, "/login?expired=1"))
        for path in ("/api/weeks", "/api/rubric", "/api/model-status", "/api/session", "/api/recent-finalized"):
            status, _, _ = self.request("GET", path)
            self.assertEqual(status, 401)
        status, _, page = self.request("GET", "/login")
        self.assertEqual(status, 200)
        self.assertIn(b"Sign in to grade", page)
        self.assertNotIn(b"Learning by the Spirit", page)

        body = urlencode({"username": "instructor", "password": "wrong"})
        status, headers, _ = self.request("POST", "/login", body, {"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual((status, headers["Location"]), (303, "/login?error=1"))
        self.assertNotIn("Set-Cookie", headers)

        body = urlencode({"username": "instructor", "password": "test-secret"})
        status, headers, _ = self.request("POST", "/login", body, {"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual((status, headers["Location"]), (303, "/"))
        self.assertIn("HttpOnly; Secure; SameSite=Strict", headers["Set-Cookie"])
        self.assertNotIn("Max-Age", headers["Set-Cookie"])
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        status, _, page = self.request("GET", "/", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertIn(b"Student-facing prompt", page)
        self.assertIn(b'/video/', page)
        self.assertIn(b'/video/students', page)
        rubric_status, _, design_rubric = self.request("GET", "/api/rubric?week=8", headers={"Cookie": cookie})
        self.assertEqual(rubric_status, 200)
        self.assertEqual(len(json.loads(design_rubric)["criteria"]), 5)
        status, _, weeks = self.request("GET", "/api/weeks", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(weeks)["weeks"]), 8)
        self.assertEqual(json.loads(weeks)["weeks"][-1]["title"], "Design an IT Environment with AI")

        result = {"summary": "Test", "student_feedback": "You made a connection.",
                  "recommended_total": 26, "possible_total": 40,
                  "criteria": [{"name": "Life Experience Reflection", "rating": "Proficient", "points": 8, "feedback": "Example."},
                               {"name": "Connection Between Spiritual and Technical Concepts", "rating": "Needs Improvement", "points": 7, "feedback": "Vague connection."},
                               {"name": "Depth of Exploration", "rating": "Satisfactory", "points": 11, "feedback": "Basic exploration."}]}
        with patch("ensign_grader.web.grade", return_value=result) as grade:
            status, _, body = self.request("POST", "/api/grade", json.dumps({"week": 1, "submission": "Test"}), {"Cookie": cookie, "Content-Type": "application/json"})
            record_id = json.loads(body)["record_id"]
            review = {"record_id": record_id, "ratings": {
                "Life Experience Reflection": "Proficient",
                "Connection Between Spiritual and Technical Concepts": "Satisfactory",
                "Depth of Exploration": "Satisfactory"},
                "scores": {"Life Experience Reflection": 8,
                           "Connection Between Spiritual and Technical Concepts": 11,
                           "Depth of Exploration": 11},
                "total": 31,
                "note": "The technical mechanism was stronger than the model recognized.",
                "student_id": "a" * 32, "feedback": "You explained a technical mechanism."}
            with patch.object(Handler, "_student_id", return_value="a" * 32):
                review_status, _, review_body = self.request("POST", "/api/review", json.dumps(review), {"Cookie": cookie, "Content-Type": "application/json"})
            second_status, _, _ = self.request("POST", "/api/grade", json.dumps({"week": 1, "submission": "Another test"}), {"Cookie": cookie, "Content-Type": "application/json"})
        self.assertEqual(status, 200)
        self.assertEqual(review_status, 200, review_body)
        self.assertEqual((json.loads(review_body)["total"], json.loads(review_body)["area_total"]), (31, 30))
        receipt_status, _, receipt_body = self.request("GET", "/api/recent-finalized", headers={"Cookie": cookie})
        self.assertEqual(receipt_status, 200)
        self.assertEqual(len(json.loads(receipt_body)["grades"]), 1)
        self.assertEqual(json.loads(receipt_body)["grades"][0]["final_total"], 31)
        self.assertEqual(second_status, 200)
        self.assertEqual(grade.call_count, 2)
        self.assertIn("stronger than the model", grade.call_args.kwargs["calibration"][0]["instructor_note"])
        with patch("ensign_grader.web.summarize_recent", return_value={"submission_count": 2, "canvas_feedback": "Class advice."}) as summarize:
            trend_status, _, trend_body = self.request("POST", "/api/trends", headers={"Cookie": cookie})
        self.assertEqual(trend_status, 200)
        self.assertEqual(json.loads(trend_body)["submission_count"], 2)
        self.assertEqual(len(summarize.call_args.args[0]), 2)
        status, headers, _ = self.request("POST", "/logout", headers={"Cookie": cookie})
        self.assertEqual((status, headers["Location"]), (303, "/login"))
        status, headers, _ = self.request("GET", "/", headers={"Cookie": cookie})
        self.assertEqual((status, headers["Location"]), (303, "/login?expired=1"))

    def test_concurrent_sessions_and_independent_logout(self):
        primary = urlencode({"username": "instructor", "password": "test-secret"})
        secondary = urlencode({"username": "instructortestuser", "password": "test-account-secret"})
        cookies = []
        for body in (primary, secondary, primary):
            status, headers, _ = self.request("POST", "/login", body, {"Content-Type": "application/x-www-form-urlencoded"})
            self.assertEqual((status, headers["Location"]), (303, "/"))
            cookies.append(headers["Set-Cookie"].split(";", 1)[0])
        self.assertEqual(len(set(cookies)), 3)
        status, headers, _ = self.request("POST", "/logout", headers={"Cookie": cookies[0]})
        self.assertEqual((status, headers["Location"]), (303, "/login"))
        status, _, _ = self.request("GET", "/api/session", headers={"Cookie": cookies[0]})
        self.assertEqual(status, 401)
        for cookie, owner in zip(cookies[1:], ("instructortestuser", "instructor")):
            status, _, response = self.request("GET", "/api/session", headers={"Cookie": cookie})
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(response)["user"], owner)

    def test_thirty_minute_inactivity_expires_session(self):
        primary = urlencode({"username": "instructor", "password": "test-secret"})
        secondary = urlencode({"username": "instructortestuser", "password": "test-account-secret"})
        cookies = []
        for body in (primary, secondary):
            _, headers, _ = self.request("POST", "/login", body, {"Content-Type": "application/x-www-form-urlencoded"})
            cookies.append(headers["Set-Cookie"].split(";", 1)[0])
        with AUTH_LOCK:
            oldest = next(iter(SESSIONS))
            SESSIONS[oldest]["last"] = time.monotonic() - SESSION_SECONDS - 1
        status, _, _ = self.request("GET", "/api/session", headers={"Cookie": cookies[0]})
        self.assertEqual(status, 401)
        status, headers, _ = self.request("POST", "/login", primary, {"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual((status, headers["Location"]), (303, "/"))

    def test_test_account_history_is_excluded_from_original_account_trends(self):
        def login(username, password):
            body = urlencode({"username": username, "password": password})
            _, headers, _ = self.request("POST", "/login", body, {"Content-Type": "application/x-www-form-urlencoded"})
            return headers["Set-Cookie"].split(";", 1)[0]
        primary = login("instructor", "test-secret")
        secondary = login("instructortestuser", "test-account-secret")
        result = {"summary": "Draft", "student_feedback": "Revise this example.",
                  "recommended_total": 10, "possible_total": 40,
                  "criteria": [{"name": "Life Experience Reflection", "rating": "Needs Improvement", "points": 4, "feedback": "Context only."},
                               {"name": "Connection Between Spiritual and Technical Concepts", "rating": "Needs Improvement", "points": 3, "feedback": "Broad link."},
                               {"name": "Depth of Exploration", "rating": "Needs Improvement", "points": 3, "feedback": "Thin reflection."}]}
        with patch("ensign_grader.web.grade", side_effect=[result, {**result, "summary": "Test account draft"}]):
            _, _, primary_body = self.request("POST", "/api/grade", json.dumps({"week": 1, "submission": "First"}), {"Cookie": primary})
            _, _, secondary_body = self.request("POST", "/api/grade", json.dumps({"week": 1, "submission": "Second"}), {"Cookie": secondary})
        primary_id = json.loads(primary_body)["record_id"]
        secondary_id = json.loads(secondary_body)["record_id"]
        self.assertNotEqual(primary_id, secondary_id)
        from ensign_grader.store import recent_grades
        self.assertEqual(len(recent_grades("instructor")), 1)
        self.assertEqual(len(recent_grades("instructortestuser")), 1)
        rubric = load_rubric(Path(__file__).parent.parent / "examples" / "rubric.json")
        review = {"record_id": primary_id,
                  "ratings": {item["name"]: "Needs Improvement" for item in rubric["criteria"]},
                  "scores": {item["name"]: 1 for item in rubric["criteria"]},
                  "total": 3, "note": "Cross-account attempt"}
        status, _, _ = self.request("POST", "/api/review", json.dumps(review), {"Cookie": secondary})
        self.assertEqual(status, 400)
        with patch("ensign_grader.web.summarize_recent", return_value={"submission_count": 1, "canvas_feedback": "Draft"}) as summarize:
            self.request("POST", "/api/trends", headers={"Cookie": secondary})
        self.assertEqual(len(summarize.call_args.args[0]), 1)
        self.assertEqual(summarize.call_args.args[0][0]["recommendation"]["summary"], "Test account draft")

    def test_unauthenticated_grading_never_calls_model(self):
        with patch("ensign_grader.web.grade") as grade:
            status, _, _ = self.request("POST", "/api/grade", json.dumps({"week": 1, "submission": "Test"}), {"Content-Type": "application/json"})
        self.assertEqual(status, 401)
        grade.assert_not_called()

    def test_model_status_explains_missing_or_unreachable_model(self):
        body = urlencode({"username": "instructor", "password": "test-secret"})
        _, headers, _ = self.request("POST", "/login", body, {"Content-Type": "application/x-www-form-urlencoded"})
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        with patch("ensign_grader.web.urlopen", return_value=io.BytesIO(json.dumps({"models": [{"name": "phi4:14b"}]}).encode())):
            status, _, content = self.request("GET", "/api/model-status", headers={"Cookie": cookie})
        self.assertEqual((status, json.loads(content)["status"]), (200, "ok"))
        with patch("ensign_grader.web.urlopen", return_value=io.BytesIO(json.dumps({"models": []}).encode())):
            status, _, content = self.request("GET", "/api/model-status", headers={"Cookie": cookie})
        self.assertEqual((status, json.loads(content)["code"]), (503, "MODEL_MISSING"))
        with patch("ensign_grader.web.urlopen", side_effect=URLError("connection refused")):
            status, _, content = self.request("GET", "/api/model-status", headers={"Cookie": cookie})
        self.assertEqual((status, json.loads(content)["code"]), (502, "MODEL_UNREACHABLE"))


if __name__ == "__main__":
    unittest.main()
