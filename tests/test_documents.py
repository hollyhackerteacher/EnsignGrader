import base64
import io
import unittest
import zipfile

from ensign_grader.documents import extract_uploaded_document


class DocumentTests(unittest.TestCase):
    def test_word_document_extracts_plan_text_and_visual_metadata(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as doc:
            doc.writestr("word/document.xml", "<w:document xmlns:w='http://schemas.openxmlformats.org/wordprocessingml/2006/main'><w:body><w:p><w:r><w:t>Student Success Center</w:t></w:r></w:p><w:p><w:r><w:t>Advisors cannot access Admin Reports.</w:t></w:r></w:p></w:body></w:document>")
            doc.writestr("word/media/diagram.png", b"image")
        text = extract_uploaded_document("plan.docx", base64.b64encode(data.getvalue()).decode())
        self.assertIn("Advisors cannot access Admin Reports", text)
        self.assertIn("1 embedded image", text)
        self.assertIn("require instructor inspection", text)

    def test_rejects_unsupported_document(self):
        with self.assertRaisesRegex(ValueError, "PDF or Word"):
            extract_uploaded_document("plan.doc", base64.b64encode(b"abc").decode())


if __name__ == "__main__":
    unittest.main()
