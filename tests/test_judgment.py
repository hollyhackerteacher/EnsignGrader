import unittest

from ensign_grader.judgment import build_judgment_calls


class JudgmentExcerptTests(unittest.TestCase):
    def test_access_and_ai_calls_quote_real_pdf_pages(self):
        source = ("[PDF page 3]\nShared Folder   NTFS Permissions\n"
                  "Admin Reports    Modify for manager only. Advisors have no access.\n"
                  "[PDF page 4]\nAppendix B2 Review Prompt\nAsk AI to grade this out of 100.\n")
        rubric = {"assignment": "Design an IT Environment with AI", "criteria": [
            {"name": "Users, groups, and folder access", "max_points": 10},
            {"name": "AI process, feedback decisions, and verification", "max_points": 10},
        ]}
        result = {"criteria": [
            {"name": "Users, groups, and folder access", "points": 7,
             "feedback": "The table only lists 'NTFS Permissions' and lacks share rights."},
            {"name": "AI process, feedback decisions, and verification", "points": 5,
             "feedback": "The second AI score is missing."},
        ]}
        calls = build_judgment_calls(source, rubric, result)
        self.assertEqual(len(calls), 2)
        for call in calls:
            self.assertEqual(source[call["source_start"]:call["source_end"]], call["excerpt"])
        access = next(call for call in calls if call["area"].startswith("Users"))
        self.assertEqual(access["page"], "PDF page 3")
        self.assertIn("Shared Folder   NTFS Permissions", access["excerpt"])
        self.assertIn("share-level principals", access["question"])

    def test_perfect_design_still_surfaces_visual_and_ai_review(self):
        source = ("Figure 1. OU structure\nensignsuccess.corp > Staff > Computers: SUCCESS-PC01\n"
                  "Appendix B2 — review prompt\nCopilot recommended 31.5/40 after review.\n")
        rubric = {"assignment": "Design an IT Environment with AI", "criteria": [
            {"name": "Business needs, OU structure, and visual", "max_points": 8},
            {"name": "AI process, feedback decisions, and verification", "max_points": 10},
        ]}
        result = {"criteria": [
            {"name": "Business needs, OU structure, and visual", "points": 8,
             "feedback": "The diagram shows the Computers OU."},
            {"name": "AI process, feedback decisions, and verification", "points": 10,
             "feedback": "The appendix reports 'Copilot recommended 31.5/40'."},
        ]}
        calls = build_judgment_calls(source, rubric, result)
        self.assertEqual(len(calls), 2)
        self.assertIn("Figure 1", calls[0]["excerpt"])
        self.assertIn("staff workstations", calls[0]["question"])
        self.assertTrue(all(source[c["source_start"]:c["source_end"]] == c["excerpt"] for c in calls))

    def test_empty_submission_has_no_excerpts(self):
        self.assertEqual(build_judgment_calls("", {"criteria": []}, {"criteria": []}), [])


if __name__ == "__main__":
    unittest.main()
