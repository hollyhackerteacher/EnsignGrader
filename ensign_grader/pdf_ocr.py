"""Bounded OCR fallback for PDFs without a useful text layer."""

import re
import subprocess
import tempfile
from pathlib import Path


def read_pdf(raw, *, page_limit=15, text_limit=100_000):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "submission.pdf"
        path.write_bytes(raw)
        info = subprocess.run(["pdfinfo", str(path)], capture_output=True, text=True,
                              timeout=15, check=True).stdout
        match = re.search(r"^Pages:\s*(\d+)", info, re.MULTILINE)
        page_count = int(match.group(1)) if match else 0
        if not 1 <= page_count <= page_limit:
            raise ValueError(f"PDF must have between 1 and {page_limit} pages for review")
        images = subprocess.run(["pdfimages", "-list", str(path)], capture_output=True, text=True,
                                timeout=15).stdout
        image_count = max(0, len(images.splitlines()) - 2)
        output = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", str(path), "-"],
                                capture_output=True, timeout=30, check=True).stdout.decode("utf-8", errors="replace")
        pages = output.split("\f")[:page_count]
        if len(pages) < page_count:
            pages.extend([""] * (page_count - len(pages)))
        ocr_pages = []
        for index, page in enumerate(pages):
            if len(re.findall(r"\w+", page)) >= 40:
                continue
            image_prefix = Path(directory) / f"page-{index + 1}"
            subprocess.run(["pdftoppm", "-f", str(index + 1), "-l", str(index + 1),
                            "-scale-to", "1800", "-gray", "-png", "-singlefile", str(path),
                            str(image_prefix)], capture_output=True, timeout=35, check=True)
            recognized = subprocess.run(["tesseract", str(image_prefix) + ".png", "stdout"],
                                    capture_output=True, timeout=35, check=True).stdout.decode("utf-8", errors="replace")
            if len(recognized.strip()) > len(page.strip()):
                pages[index] = recognized
                ocr_pages.append(index + 1)
        body = "\n\n".join(f"[PDF page {i}]\n{page.strip()}" for i, page in enumerate(pages, 1) if page.strip())
        if len(body) > text_limit:
            raise ValueError("The PDF contains too much text")
        if not re.search(r"[A-Za-z0-9]", body):
            raise ValueError("No readable text was found in the PDF, including OCR")
        return body, page_count, ocr_pages, image_count
