import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from ensign_grader import bulk
from ensign_grader.store import save_recommendation, save_review, student_grades
from ensign_grader.web import grade_batch_submission, load_weeks, rubric_for_week


class IntegratedDesignTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {"GRADER_DB_PATH": str(Path(self.temp.name) / "grades.sqlite3")})
        self.environment.start()
        bulk.initialize()

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    @staticmethod
    def canvas_zip():
        word = io.BytesIO()
        with zipfile.ZipFile(word, "w") as document:
            document.writestr("word/document.xml", "<w:document xmlns:w='http://schemas.openxmlformats.org/wordprocessingml/2006/main'><w:body><w:p><w:r><w:t>Student Success Center groups and permissions plan</w:t></w:r></w:p></w:body></w:document>")
            document.writestr("word/media/diagram.png", b"image")
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as canvas:
            canvas.writestr("Sample_123_design.docx", word.getvalue())
        return archive.getvalue()

    def test_design_canvas_zip_uses_existing_batch_queue_and_requires_visual_review(self):
        assignment = load_weeks()[-1]
        rubric = rubric_for_week(8)
        rows = bulk.parse_archive(self.canvas_zip())
        self.assertEqual(rows[0]["canvas_id"], "123")
        self.assertTrue(rows[0]["submitted_document"])
        batch_id = bulk.enqueue("instructor", assignment, rubric, rows, [])
        batch = bulk.batch("instructor", batch_id)
        self.assertEqual(batch["week"], 8)
        self.assertEqual(batch["possible"], 40)
        self.assertIn("visual", batch["rows"][0]["warning"])
        self.assertFalse(batch["rows"][0]["can_finalize"])

    def test_design_batch_uses_qwen_with_five_area_rubric(self):
        assignment = load_weeks()[-1]
        rubric = rubric_for_week(8)
        result = {"summary": "Draft", "student_feedback": "You planned the environment.",
                  "criteria": [{"name": area["name"], "rating": "Partial", "points": 2, "feedback": "Evidence."}
                               for area in rubric["criteria"]], "recommended_total": 10, "possible_total": 40}
        with patch("ensign_grader.web.grade_design", return_value=result) as design, \
                patch("ensign_grader.web.grade") as ponder:
            output = grade_batch_submission("Plan text", assignment, rubric, "instructor")
        self.assertEqual(output["model"], "qwen3.5:27b-q4_K_M")
        self.assertEqual(output["week"], 8)
        self.assertEqual(design.call_args.args[1], rubric)
        ponder.assert_not_called()

    def test_student_gradebook_uses_design_area_limits(self):
        rubric = rubric_for_week(8)
        result = {"summary": "Draft", "criteria": [{"name": area["name"], "rating": "Partial",
                  "points": 1, "feedback": "Evidence."} for area in rubric["criteria"]]}
        record = save_recommendation(8, "Design an IT Environment with AI", result, "instructor")
        ratings = {area["name"]: "Partial" for area in rubric["criteria"]}
        scores = {area["name"]: 1 for area in rubric["criteria"]}
        save_review(record, ratings, scores, 5, "", rubric, "instructor", "a" * 32, "You planned groups.")
        grade = student_grades("instructor", rubric_for_week(1), rubric)[0]
        self.assertEqual([area["possible"] for area in grade["criteria"]], [8, 10, 8, 4, 10])
        self.assertEqual(grade["possible"], 40)


if __name__ == "__main__":
    unittest.main()
