import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from ensign_grader.cli import load_rubric
from ensign_grader.store import calibration_examples, recent_finalized_grades, recent_grades, save_recommendation, save_review
from ensign_grader.trends import score_snapshot


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "grades.sqlite3"
        self.environment = patch.dict("os.environ", {"GRADER_DB_PATH": str(self.db_path)})
        self.environment.start()
        self.rubric = load_rubric(Path(__file__).parent.parent / "examples" / "rubric.json")
        self.recommendation = {"summary": "The technical link is vague.", "criteria": [
            {"name": "Life Experience Reflection", "rating": "Proficient", "points": 8, "feedback": "Personal example."},
            {"name": "Connection Between Spiritual and Technical Concepts", "rating": "Needs Improvement", "points": 7, "feedback": "Does not explain VM resource allocation."},
            {"name": "Depth of Exploration", "rating": "Satisfactory", "points": 11, "feedback": "Some exploration."},
        ]}

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def test_teacher_correction_drives_calibration_and_aggregate_scores(self):
        first = save_recommendation(2, "Hardware and Virtualization", self.recommendation, "instructor")
        save_recommendation(2, "Hardware and Virtualization", self.recommendation, "instructor")
        ratings = {"Life Experience Reflection": "Excellent",
                   "Connection Between Spiritual and Technical Concepts": "Satisfactory",
                   "Depth of Exploration": "Proficient"}
        scores = {"Life Experience Reflection": 10,
                  "Connection Between Spiritual and Technical Concepts": 11,
                  "Depth of Exploration": 13}
        decision = save_review(first, ratings, scores, 33, "The student did explain how separate VMs help with demand.", self.rubric, "instructor", "a" * 32)
        self.assertEqual((decision["total"], decision["area_total"]), (33, 34))
        examples = calibration_examples(2, "instructor")
        self.assertEqual(len(examples), 1)
        self.assertEqual(examples[0]["instructor_note"], "The student did explain how separate VMs help with demand.")
        self.assertEqual(examples[0]["instructor_total"], 33)
        rows = recent_grades("instructor")
        snapshot = score_snapshot(rows, self.rubric)
        self.assertEqual((snapshot["submission_count"], snapshot["reviewed_count"]), (2, 1))
        self.assertEqual(snapshot["average_total"], 29.5)
        self.assertEqual(snapshot["areas"][1]["ratings"]["Satisfactory"], 1)
        with closing(sqlite3.connect(self.db_path)) as db:
            saved = db.execute("SELECT recommendation FROM grades WHERE id = ?", (first,)).fetchone()[0]
        self.assertNotIn("submission", saved)
        self.assertEqual(len(json.loads(saved)["criteria"]), 3)

    def test_review_rejects_invalid_rating(self):
        record_id = save_recommendation(2, "Hardware and Virtualization", self.recommendation, "instructor")
        with self.assertRaisesRegex(ValueError, "Invalid rating"):
            save_review(record_id, {item["name"]: "Almost Excellent" for item in self.rubric["criteria"]},
                        {item["name"]: 0 for item in self.rubric["criteria"]}, 0, "", self.rubric, "instructor", "a" * 32)

    def test_finalized_receipts_only_show_recent_decisions_for_account(self):
        primary = save_recommendation(2, "Hardware and Virtualization", self.recommendation, "instructor")
        save_recommendation(2, "Unfinalized", self.recommendation, "instructor")
        other = save_recommendation(2, "Other account", self.recommendation, "instructortestuser")
        ratings = {item["name"]: "Excellent" for item in self.rubric["criteria"]}
        scores = {item["name"]: item["max_points"] for item in self.rubric["criteria"]}
        save_review(primary, ratings, scores, 35, "", self.rubric, "instructor", "a" * 32)
        save_review(other, ratings, scores, 38, "", self.rubric, "instructortestuser", "b" * 32)
        receipts = recent_finalized_grades("instructor")
        self.assertEqual(len(receipts), 1)
        self.assertEqual((receipts[0]["week"], receipts[0]["final_total"]), (2, 35))
        self.assertIn("reviewed_at", receipts[0])
        self.assertEqual(recent_finalized_grades("instructortestuser")[0]["final_total"], 38)
        with closing(sqlite3.connect(self.db_path)) as db:
            db.execute("UPDATE grades SET reviewed_at = ? WHERE id = ?", (time.time() - 25 * 60 * 60, primary))
            db.commit()
        self.assertEqual(recent_finalized_grades("instructor"), [])

    def test_accounts_have_separate_history_calibration_and_reviews(self):
        primary = save_recommendation(2, "Hardware and Virtualization", self.recommendation, "instructor")
        test = save_recommendation(2, "Hardware and Virtualization", self.recommendation, "instructortestuser")
        self.assertEqual(len(recent_grades("instructor")), 1)
        self.assertEqual(len(recent_grades("instructortestuser")), 1)
        ratings = {item["name"]: "Excellent" for item in self.rubric["criteria"]}
        scores = {item["name"]: item["max_points"] for item in self.rubric["criteria"]}
        with self.assertRaisesRegex(ValueError, "no longer available"):
            save_review(primary, ratings, scores, 40, "Wrong account", self.rubric, "instructortestuser", "b" * 32)
        save_review(test, ratings, scores, 40, "Test account correction", self.rubric, "instructortestuser", "b" * 32)
        self.assertEqual(calibration_examples(2, "instructor"), [])
        self.assertEqual(len(calibration_examples(2, "instructortestuser")), 1)
        self.assertIsNone(recent_grades("instructor")[0]["final_total"])
        self.assertEqual(recent_grades("instructortestuser")[0]["final_total"], 40)

    def test_existing_rows_migrate_to_original_instructor(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            db.execute("""CREATE TABLE grades (id TEXT PRIMARY KEY, created_at REAL NOT NULL,
                        week INTEGER NOT NULL, assignment_title TEXT NOT NULL,
                        recommendation TEXT NOT NULL, final_scores TEXT, final_total INTEGER,
                        teacher_note TEXT, reviewed_at REAL)""")
            db.execute("INSERT INTO grades (id, created_at, week, assignment_title, recommendation) VALUES (?, ?, ?, ?, ?)",
                       ("old", time.time(), 2, "Older grade", json.dumps(self.recommendation)))
            db.commit()
        self.assertEqual(len(recent_grades("instructor")), 1)
        self.assertEqual(recent_grades("instructortestuser"), [])


if __name__ == "__main__":
    unittest.main()
