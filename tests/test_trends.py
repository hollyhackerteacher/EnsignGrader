import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from ensign_grader.cli import load_rubric
from ensign_grader.trends import score_snapshot, summarize_recent, temper_unverified_claims


class TrendAnnouncementTests(unittest.TestCase):
    def test_canvas_announcement_uses_exact_saved_statistics(self):
        rubric = load_rubric(Path(__file__).parent.parent / "examples" / "rubric.json")
        scores = [(4, 8, 8), (5, 9, 9), (7, 11, 12)]
        rows = []
        for index, area_scores in enumerate(scores):
            criteria = [{"name": item["name"], "points": points, "rating": "Satisfactory", "feedback": "Example."}
                        for item, points in zip(rubric["criteria"], area_scores)]
            rows.append({"week": 1, "recommendation": {"criteria": criteria},
                         "final_scores": criteria if index == 0 else None,
                         "final_total": 20 if index == 0 else None,
                         "teacher_note": "The first response needed a personal example." if index == 0 else ""})
        snapshot = score_snapshot(rows, rubric)
        self.assertEqual((snapshot["submission_count"], snapshot["reviewed_count"]), (3, 1))
        self.assertEqual(snapshot["score_ranges"], [
            {"range": "0–9", "count": 0}, {"range": "10–19", "count": 0},
            {"range": "20–29", "count": 2}, {"range": "30–40", "count": 1}])
        answer = {"teacher_summary": "One confirmed grade and two recommendations show uneven depth.",
                  "class_opening": "Many of you are beginning to connect faith and technical learning.",
                  "strengths": ["You are engaging with the week's spiritual question."],
                  "growth_areas": ["Describe one real class action, what happened, and how it changed your thinking."],
                  "class_closing": "I look forward to seeing your reflections become more specific."}
        response = io.BytesIO(json.dumps({"message": {"content": json.dumps(answer)}}).encode())
        with patch("ensign_grader.trends.urlopen", return_value=response):
            result = summarize_recent(rows, rubric, "phi4:14b", "http://model:11434")
        announcement = result["canvas_feedback"]
        self.assertIn("Submissions reviewed: 3", announcement)
        self.assertIn("Instructor-confirmed scores: 1; model recommendations awaiting instructor review: 2", announcement)
        self.assertIn("Average rubric scores", announcement)
        self.assertIn("Life Experience Reflection: 5.3/10", announcement)
        self.assertIn("20–29 points: 2 submissions", announcement)
        self.assertIn("30–40 points: 1 submission", announcement)
        self.assertIn("what the output showed", announcement)
        self.assertIn("Final comments, observations, and grading decisions", announcement)
        self.assertNotIn("highest score", announcement)

    def test_unsupported_universal_claims_are_removed(self):
        snapshot = {"submission_count": 10, "reviewed_count": 4, "average_total": 21.7,
                    "possible_total": 40,
                    "areas": [{"name": "Life Experience Reflection", "average": 4.8, "possible": 10},
                              {"name": "Connection Between Spiritual and Technical Concepts", "average": 8.6, "possible": 15}]}
        answer = {"teacher_summary": "Every student showed deep understanding.",
                  "class_opening": "You have all reflected deeply.",
                  "strengths": ["Every submission showed sincere faith."],
                  "growth_areas": ["Most students need a technical example."],
                  "class_closing": "All of you have mastered this skill."}
        cautious = temper_unverified_claims(answer, snapshot)
        self.assertIn("Life Experience Reflection", cautious["teacher_summary"])
        for value in [cautious["teacher_summary"], cautious["class_opening"],
                      cautious["class_closing"], *cautious["strengths"], *cautious["growth_areas"]]:
            self.assertNotIn("every student", value.lower())
            self.assertNotIn("all of you", value.lower())
            self.assertNotIn("most students", value.lower())


if __name__ == "__main__":
    unittest.main()
