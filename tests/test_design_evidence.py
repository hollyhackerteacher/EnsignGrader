import unittest
import io
import zipfile

from ensign_grader.cli import _contradicts_domain_root, _design_evidence_index, _review_uses_wrong_rubric, _pdf_design_page_count, _ai_process_missing_both, _access_ntfs_only_no_denial_test, _review_prompt_false_missing, _configuration_claimed_as_access_test, _verbatim_feedback_false_requirement, _extra_source_check_false_requirement, direct_address_fallback, student_feedback_needs_rewrite
from ensign_grader.bulk import _grading_error
from ensign_grader.bulk import written_content


class DesignEvidenceTests(unittest.TestCase):
    def test_flags_missing_second_ai_score_and_source_together(self):
        self.assertTrue(_ai_process_missing_both("Gemini designed it. Claude reviewed it. Recommended score out of 100 requested."))
        self.assertTrue(_ai_process_missing_both("The backup administrator uses a secure account."))
        self.assertFalse(_ai_process_missing_both("Claude recommended 35/40. No source noted."))
        self.assertFalse(_ai_process_missing_both("No score. Microsoft Learn checked domain password policy."))

    def test_ntfs_only_table_does_not_imply_share_acl_or_denial_test(self):
        table = ("Shared Folder  Domain Local Group  NTFS Permissions\n"
                 "Advising Documents  DL_AdvisingDocs_Modify  Modify for all staff\n"
                 "Admin Reports  DL_AdminReports_Modify  Modify for manager; advisors have no access.\n")
        self.assertTrue(_access_ntfs_only_no_denial_test(table))
        self.assertFalse(_access_ntfs_only_no_denial_test(table +
                         "Share Permissions: DL_AdvisingDocs_Modify Change; manager Change.\n"))
        self.assertFalse(_access_ntfs_only_no_denial_test(table +
                         "Test: sign in as an advisor and attempt Admin Reports.\n"))

    def test_word_batch_includes_body_text_after_image_metadata(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as document:
            document.writestr("word/document.xml",
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body><w:p><w:r><w:t>My actual design plan</w:t></w:r></w:p></w:body></w:document>')
            document.writestr("word/media/image1.png", b"image")
        _, text = written_content(stream.getvalue(), ".docx")
        self.assertIn("1 embedded image", text)
        self.assertIn("My actual design plan", text)
        self.assertNotIn("{body}", text)

    def test_counts_pdf_design_pages_before_appendix(self):
        document = "".join(f"[PDF page {n}]\nPart A design work\n" for n in range(1, 7))
        document += "[PDF page 7]\nPart B — AI Appendix\n"
        self.assertEqual(_pdf_design_page_count(document), 6)
        mixed = "[PDF page 5]\nPlan\n[PDF page 6]\n" + "backup plan " * 20 + "\nPart B — AI Appendix\n"
        self.assertEqual(_pdf_design_page_count(mixed), 6)
        self.assertIsNone(_pdf_design_page_count("Word document without page markers"))

    def test_batch_error_explains_model_timeout(self):
        self.assertIn("timed out", _grading_error(TimeoutError("timed out")))

    def test_detects_review_against_wrong_four_area_rubric(self):
        prompt = ("Grading Rubric (40 Points Total): Business Needs & OU Structure (10 pts): "
                  "Users, Groups & Folder Access (10 pts): Group Policy Plan (10 pts): "
                  "Backup Administrator Plan (10 pts):")
        self.assertTrue(_review_uses_wrong_rubric(prompt))
        self.assertFalse(_review_uses_wrong_rubric("Business needs 8; Access 10; GPO 8; Backup 4; AI process 10"))

    def test_evidence_index_surfaces_late_review_prompt(self):
        submission = "Default Domain Policy at domain root.\n" + "design\n" * 100 + \
            "Appendix B2 — Microsoft Copilot review prompt\nAct as an instructor and score the design."
        index = _design_evidence_index(submission)
        self.assertTrue(any(item["label"] == "review prompt" and "Act as an instructor" in item["excerpt"]
                            for item in index))

    def test_rejects_claim_that_reproduced_review_prompt_is_missing(self):
        submission = ("Appendix B2 — Microsoft Copilot review prompt\n"
                      "Act as a college instructor. I need you to independently review my Word "
                      "document against the scenario and all five categories of the grading rubric. "
                      "Identify errors, recommend a score out of 40, and suggest revisions.\n")
        result = {"summary": "The AI appendix lacks the specific review prompt text.",
                  "criteria": [{"name": "AI process, feedback decisions, and verification",
                                "feedback": "The review prompt is described but not fully reproduced."}]}
        self.assertTrue(_review_prompt_false_missing(submission, result))
        result["summary"] = "The appendix includes both prompts."
        result["criteria"][0]["feedback"] = "The Copilot prompt is reproduced."
        self.assertFalse(_review_prompt_false_missing(submission, result))

    def test_inheritance_change_is_not_a_blocked_access_test(self):
        result = {"criteria": [{"name": "Users, groups, and folder access",
                                "feedback": "The plan says deny NTFS inheritance to block advisors, "
                                            "which satisfies the blocked-access check requirement."}]}
        self.assertTrue(_configuration_claimed_as_access_test(result))

    def test_relevant_ai_feedback_does_not_need_verbatim_transcript(self):
        submission = "Accepted: Add a Servers OU to separate the file server from staff policy.\n"
        result = {"criteria": [{"name": "AI process, feedback decisions, and verification",
                                "feedback": "The actual feedback text from Gemini is not provided."}]}
        self.assertTrue(_verbatim_feedback_false_requirement(submission, result))

    def test_direct_address_fallback_keeps_grade_usable(self):
        original = ("The student provides an OU diagram and describes their backup account. "
                    "They should show where staff computers are located.")
        repaired = direct_address_fallback(original)
        self.assertEqual(repaired, "You provide an OU diagram and describe your backup account. "
                                   "You should show where staff computers are located.")
        self.assertFalse(student_feedback_needs_rewrite(repaired))

    def test_one_source_check_satisfies_rubric_requirement(self):
        result = {"summary": "Source check present", "student_feedback": "You have a clear design.",
                  "criteria": [{"name": "AI process, feedback decisions, and verification",
                                "feedback": "A second distinct technical claim check against a source is required for full credit."}]}
        self.assertTrue(_extra_source_check_false_requirement(result))

    def test_rejects_invented_users_ou_password_error(self):
        submission = "Default Domain Policy | Domain Root ensignsuccess.corp | Minimum password length 12."
        result = {"summary": "Critical Group Policy error", "student_feedback":
                  "You incorrectly linked the password policy to the Users OU.",
                  "criteria": [{"feedback": "Password policy scope is wrong."}]}
        self.assertTrue(_contradicts_domain_root(submission, result))

    def test_rejects_error_when_policy_table_wraps_across_lines(self):
        submission = ("GPO Name Setting Location\nDefault Domain Minimum password length Domain\n"
                      "Policy 12 characters root\nI would configure these settings in the "
                      "Default Domain Policy because domain password policies need to apply "
                      "at the domain level.")
        result = {"summary": "Critical Group Policy error", "student_feedback":
                  "You incorrectly stated that the password policy was linked to the Users OU.",
                  "criteria": [{"feedback": "Password policy scope is wrong."}]}
        self.assertTrue(_contradicts_domain_root(submission, result))

    def test_does_not_reject_supported_ou_error(self):
        submission = "Default Domain Policy linked only to the Staff Users OU."
        result = {"summary": "Incorrect password policy scope", "student_feedback":
                  "You linked the password policy to the Users OU.",
                  "criteria": [{"feedback": "The domain root link is missing."}]}
        self.assertFalse(_contradicts_domain_root(submission, result))

    def test_correct_policy_contrasted_with_wrong_example_is_not_an_allegation(self):
        submission = "Default Domain Policy linked at the domain root for password length 12."
        result = {"summary": "The student correctly scoped the password policy.",
                  "student_feedback": "You correctly place the password policy at the domain root; "
                                      "an incorrect password policy link to the Users OU would not work.",
                  "criteria": [{"feedback": "The student's policy placement is correct."}]}
        self.assertFalse(_contradicts_domain_root(submission, result))

    def test_rejects_invented_parent_ou_error(self):
        submission = "Default Domain Policy   ensignsuccess.corp (Domain Root)   12 characters"
        result = {"summary": "Critical scope error", "student_feedback":
                  "You placed the password policy in an OU-linked GPO.",
                  "criteria": [{"feedback": "Password policy is incorrectly placed in a GPO linked to OU=StudentSuccess."}]}
        self.assertTrue(_contradicts_domain_root(submission, result))


if __name__ == "__main__":
    unittest.main()
