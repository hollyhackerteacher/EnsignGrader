import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from ensign_grader.cli import AI_DISCLOSURE, apply_week_one_anchor, apply_week_two_anchor, grade, grade_design, load_rubric, main, model_generation_options, model_thinking_option, remove_unsupported_snapshot_claims, response_schema, rewrite_student_feedback, score_totals, student_feedback_needs_rewrite, validate_feedback

RUBRIC = {"assignment": "Ponder", "criteria": [{"name": "Evidence", "description": "Use evidence", "max_points": 4}]}


class FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None


class GraderTests(unittest.TestCase):
    def test_design_grading_uses_five_area_schema_and_no_ponder_prompt(self):
        rubric = load_rubric(Path(__file__).parent.parent / "examples" / "design_it_environment_rubric.json")
        payloads = []
        def fake_urlopen(request, timeout):
            payloads.append(json.loads(request.data))
            return FakeResponse()
        model_result = {"summary": "The plan is incomplete.", "student_feedback": "You identified the groups. Explain both permission layers.",
                        "criteria": [{"name": area["name"], "points": 2, "feedback": "Some evidence."} for area in rubric["criteria"]]}
        with patch("ensign_grader.cli.urlopen", side_effect=fake_urlopen), \
                patch("ensign_grader.cli.json.load", return_value={"message": {"content": json.dumps(model_result)}}):
            result = grade_design("I planned a manager group.", rubric, "phi4:14b", "http://localhost:11434", 10, "Design an IT Environment with AI")
        self.assertEqual(result["recommended_total"], 10)
        self.assertEqual(len(payloads[0]["format"]["properties"]["criteria"]["items"]["properties"]["name"]["enum"]), 5)
        self.assertIn("domain account password policy", payloads[0]["messages"][0]["content"])
        self.assertNotIn("learning by faith", payloads[0]["messages"][0]["content"])
        self.assertTrue(result["student_feedback"].endswith(AI_DISCLOSURE))
    def test_qwen_structured_output_has_room_for_final_json(self):
        self.assertEqual(model_thinking_option("qwen3.5:9b"), {"think": False})
        self.assertEqual(model_generation_options("qwen3.5:9b")["num_ctx"], 8192)
        self.assertEqual(model_generation_options("qwen3.5:9b")["num_predict"], 2048)
        self.assertEqual(model_thinking_option("phi4:14b"), {})

    def test_rejects_out_of_range_score(self):
        with self.assertRaises(ValueError):
            validate_feedback({"summary": "x", "student_feedback": "Try adding evidence.", "criteria": [{"name": "Evidence", "points": 5, "feedback": "x"}]}, RUBRIC)

    def test_pasted_submission_to_feedback_files(self):
        calls = []

        def fake_urlopen(request, timeout):
            calls.append(json.loads(request.data))
            return FakeResponse()

        result = {"summary": "Clear example.", "student_feedback": "You give a clear example. Explain it further next time.", "criteria": [{"name": "Evidence", "points": 3, "feedback": "The class example supports the idea."}]}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            rubric = root / "rubric.json"
            rubric.write_text(json.dumps(RUBRIC), encoding="utf-8")
            out = root / "feedback"
            with patch("ensign_grader.cli.urlopen", side_effect=fake_urlopen), patch("ensign_grader.cli.json.load", return_value={"message": {"content": json.dumps(result)}}), patch("sys.stdin", io.StringIO("I asked a classmate for an example.")), redirect_stderr(io.StringIO()):
                self.assertEqual(main(["--rubric", str(rubric), "--out", str(out)]), 0)
            self.assertEqual(json.loads(out.with_suffix(".json").read_text())["criteria"][0]["points"], 3)
            self.assertIn("3/4", out.with_suffix(".md").read_text())
            self.assertIn(AI_DISCLOSURE, out.with_suffix(".md").read_text())
            self.assertIn("classmate", calls[0]["messages"][1]["content"])

    def test_assignment_prompt_is_sent_to_model(self):
        request_payloads = []

        def fake_urlopen(request, timeout):
            request_payloads.append(json.loads(request.data))
            return FakeResponse()

        result = {"summary": "The response addresses the prompt.", "student_feedback": "You included an example. Explain its meaning further.", "criteria": [{"name": "Evidence", "points": 3, "feedback": "A concrete example is present."}]}
        with patch("ensign_grader.cli.urlopen", side_effect=fake_urlopen), patch("ensign_grader.cli.json.load", return_value={"message": {"content": json.dumps(result)}}):
            feedback = grade("My response", RUBRIC, "test-model", "http://127.0.0.1:11434", 10, assignment_prompt="What did you learn by faith?")
        self.assertIn("What did you learn by faith?", request_payloads[0]["messages"][1]["content"])
        self.assertEqual(json.loads(request_payloads[0]["messages"][1]["content"])["approximate_word_count"], 2)
        self.assertTrue(feedback["student_feedback"].endswith(AI_DISCLOSURE))
        self.assertEqual(feedback["recommended_total"], 3)

    def test_canvas_ratings_map_to_whole_point_recommendations(self):
        rubric = load_rubric(Path(__file__).parent.parent / "examples" / "rubric.json")
        result = {"summary": "Specific reflection.", "student_feedback": "You reflected on your experience.", "criteria": [
            {"name": "Life Experience Reflection", "rating": "Proficient", "feedback": "A clear personal example is present."},
            {"name": "Connection Between Spiritual and Technical Concepts", "rating": "Satisfactory", "feedback": "The connection needs more detail."},
            {"name": "Depth of Exploration", "rating": "Needs Improvement", "feedback": "The exploration is brief."},
        ]}
        validated = validate_feedback(result, rubric)
        self.assertEqual([item["points"] for item in validated["criteria"]], [8, 11, 7])

    def test_canvas_rubric_rejects_unknown_rating(self):
        rubric = load_rubric(Path(__file__).parent.parent / "examples" / "rubric.json")
        result = {"summary": "x", "student_feedback": "x", "criteria": [
            {"name": item["name"], "rating": "Almost Excellent", "feedback": "x"}
            for item in rubric["criteria"]
        ]}
        with self.assertRaisesRegex(ValueError, "invalid criterion rating or points"):
            validate_feedback(result, rubric)

    def test_canvas_exact_points_infer_rating(self):
        rubric = load_rubric(Path(__file__).parent.parent / "examples" / "rubric.json")
        result = {"summary": "Brief response.", "student_feedback": "Expand your response.", "criteria": [
            {"name": "Life Experience Reflection", "points": 0, "feedback": "No personal example."},
            {"name": "Connection Between Spiritual and Technical Concepts", "points": 6.6, "feedback": "Weak connection."},
            {"name": "Depth of Exploration", "points": 6.6, "feedback": "Limited exploration."},
        ]}
        validated = validate_feedback(result, rubric)
        self.assertEqual([item["rating"] for item in validated["criteria"]], ["Unsatisfactory", "Needs Improvement", "Needs Improvement"])
        self.assertEqual([item["points"] for item in validated["criteria"]], [0, 7, 7])

    def test_minimal_effort_can_score_below_canvas_rating_values(self):
        rubric = load_rubric(Path(__file__).parent.parent / "examples" / "rubric.json")
        result = {"summary": "Generic effort without a concrete incident or mechanism.",
                  "student_feedback": "Describe one actual technical problem and what you learned.",
                  "criteria": [
                      {"name": "Life Experience Reflection", "points": 4, "feedback": "Only general roles and habits."},
                      {"name": "Connection Between Spiritual and Technical Concepts", "points": 3, "feedback": "Names a platform without explaining a mechanism."},
                      {"name": "Depth of Exploration", "points": 3, "feedback": "Repeats one general faith-and-effort idea."},
                  ]}
        validated = validate_feedback(result, rubric)
        self.assertEqual(score_totals(validated, rubric), (10, 40))
        self.assertEqual([item["rating"] for item in validated["criteria"]], ["Needs Improvement"] * 3)

    def test_week_one_high_anchor_floors_at_instructor_minimum(self):
        rubric = load_rubric(Path(__file__).parent.parent / "examples" / "rubric.json")
        result = {"summary": "Underestimated reflection.", "student_feedback": "Name one exact command.",
                  "criteria": [{"name": item["name"], "points": points, "feedback": "Initial feedback."}
                               for item, points in zip(rubric["criteria"], (8, 11, 12))]}
        calibrated = apply_week_one_anchor(result, {"anchor": "high", "reason": "Developed evidence"}, rubric,
                                           "I learn by trying a command, examining what happens, and correcting my misunderstanding.")
        self.assertEqual([item["points"] for item in calibrated["criteria"]], [9, 12, 14])
        self.assertEqual(score_totals(calibrated, rubric), (35, 40))
        self.assertIn("exemplary", calibrated["summary"])
        self.assertIn("PowerShell command", calibrated["student_feedback"])

    def test_week_one_low_anchor_caps_generic_work(self):
        rubric = load_rubric(Path(__file__).parent.parent / "examples" / "rubric.json")
        result = {"summary": "Too generous.", "student_feedback": "Good work.",
                  "criteria": [{"name": item["name"], "points": points, "feedback": "Initial feedback."}
                               for item, points in zip(rubric["criteria"], (9, 8, 12))]}
        calibrated = apply_week_one_anchor(result, {"anchor": "low", "reason": "Generic effort"}, rubric)
        self.assertEqual([item["points"] for item in calibrated["criteria"]], [4, 3, 3])
        self.assertEqual(score_totals(calibrated, rubric), (10, 40))
        self.assertIn("specific to this course", calibrated["student_feedback"])

    def test_week_two_full_credit_anchor_uses_cumulative_evidence(self):
        rubric = load_rubric(Path(__file__).parent.parent / "examples" / "rubric.json")
        result = {"summary": "Initial assessment", "student_feedback": "You share several applied examples.",
                  "criteria": [{"name": item["name"], "points": points, "feedback": "Initial feedback."}
                               for item, points in zip(rubric["criteria"], (8, 9, 11))]}
        submission = ("The assigned talk made me think about how the internet can serve the Lord. If the talk were given today, I think it would discuss apps and social media alongside the websites it described years ago. I have seen how a timely message can reach people who might never enter a church building. That possibility matters to me because sharing the gospel is not only a technical delivery problem; it is a way to care for individual people. "
                      "I can imagine missionary email, the Preach my Gospel app, and ads as distinct workloads. A hypervisor could keep their virtual machines on one host while assigning CPU and RAM according to the needs of each service. I would want an administrator to keep an advertising surge from taking resources needed by people using email or looking up information. I am describing a possible design, not claiming to know what systems the Church actually runs. I like that this makes resource stewardship part of the technical discussion. "
                      "I set up Kali Linux in VirtualBox because I wanted to try Wireshark without installing everything directly on my main machine. I opened the tool, watched the traffic from my practice network, and learned that the virtual environment gave me a place to experiment with less worry about my usual computer setup. If something went wrong, I could back out of the experiment. That experience made virtualization more than a vocabulary word to me. I could see why a shared physical system might support several separate jobs. "
                      "On my mission, digital records were a real help. We could sync a contact and see the record on another device, so a companion did not have to reconstruct the teaching history. I used those records while preparing a visit and while finding where someone lived. I know that a phone app is not itself proof of a particular virtual machine, but the experience helped me see what reliable services make possible for missionary work. People could continue conversations and remember what mattered to the person they were teaching. "
                      "I am grateful that the Lord has allowed useful technology to develop. I also see a responsibility to use it thoughtfully and to avoid treating a convenient app as a replacement for genuine care. The technical examples are different from one another, yet each made me consider how the tools behind a service affect the people using it. I would like to keep learning enough about the systems to make them dependable for those people.")
        calibrated = apply_week_two_anchor(validate_feedback(result, rubric), rubric, submission)
        self.assertEqual(score_totals(calibrated, rubric), (40, 40))
        self.assertEqual([item["rating"] for item in calibrated["criteria"]], ["Excellent"] * 3)
        self.assertIn("firsthand virtualization", calibrated["criteria"][0]["feedback"])
        self.assertIn("Kali Linux in VirtualBox", calibrated["student_feedback"])
        self.assertIn("missionary email and app workloads", calibrated["student_feedback"])
        self.assertNotIn("snapshots", calibrated["student_feedback"])
        self.assertNotIn("week2_full_credit_match", response_schema(rubric)["properties"])

    def test_week_two_generic_work_does_not_receive_anchor(self):
        rubric = load_rubric(Path(__file__).parent.parent / "examples" / "rubric.json")
        result = {"summary": "Generic response", "student_feedback": "You mention technology.",
                  "criteria": [{"name": item["name"], "points": points, "feedback": "Initial feedback."}
                               for item, points in zip(rubric["criteria"], (4, 3, 3))]}
        submission = ("I used VirtualBox with Kali and Wireshark. The Church might use a hypervisor for missionary email, the PMG app, and ads. CPU and RAM matter. On my mission we synced records. The talk would sound different today, and I thank the Lord for technology.")
        calibrated = apply_week_two_anchor(validate_feedback(result, rubric), rubric, submission)
        self.assertEqual(score_totals(calibrated, rubric), (10, 40))

    def test_does_not_invent_snapshot_use(self):
        text = "You used Kali Linux in VirtualBox, noting how snapshots allow you to reverse errors. Your mission experience adds context."
        corrected = remove_unsupported_snapshot_claims(text, "I ran Kali Linux in VirtualBox and could reverse mistakes.")
        self.assertEqual(corrected, "You used Kali Linux in VirtualBox. Your mission experience adds context.")

    def test_student_feedback_is_addressed_to_the_student(self):
        self.assertTrue(student_feedback_needs_rewrite("The student explains the PowerShell step. They could name the command."))
        self.assertTrue(student_feedback_needs_rewrite("You discuss faith, but their reflection needs detail."))
        self.assertFalse(student_feedback_needs_rewrite("You describe a PowerShell step. Name the output you observed."))
        response = {"summary": "The student shows effort.",
                    "student_feedback": "The student shows effort. They should name the command.",
                    "criteria": [{"name": "Evidence", "points": 3, "feedback": "The student gave an example."}]}
        with patch("ensign_grader.cli.urlopen", return_value=FakeResponse()), \
                patch("ensign_grader.cli.json.load", return_value={"message": {"content": json.dumps(response)}}), \
                patch("ensign_grader.cli.rewrite_student_feedback", return_value="You show effort. Name the command you used.") as rewrite:
            result = grade("My response", RUBRIC, "test-model", "http://127.0.0.1:11434", 10)
        rewrite.assert_called_once()
        self.assertTrue(result["student_feedback"].startswith("You show effort."))
        self.assertEqual(result["summary"], "The student shows effort.")

    def test_rewrite_retries_until_feedback_uses_you(self):
        responses = iter([{"message": {"content": json.dumps({"feedback": "The student should add detail."})}},
                          {"message": {"content": json.dumps({"feedback": "You should name one technical result."})}}])
        with patch("ensign_grader.cli.urlopen", return_value=FakeResponse()), patch("ensign_grader.cli.json.load", side_effect=lambda _: next(responses)):
            rewritten = rewrite_student_feedback("The student should add detail.", "test-model", "http://127.0.0.1:11434", 10)
        self.assertEqual(rewritten, "You should name one technical result.")


if __name__ == "__main__":
    unittest.main()
