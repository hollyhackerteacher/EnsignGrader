"""Private, restartable Ponder grading of written Canvas submissions."""

import io
import json
import logging
import re
import subprocess
import tempfile
import threading
import time
import uuid
import zipfile
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import PurePosixPath
from xml.etree import ElementTree

from .store import _connect, insert_recommendation
from .pdf_ocr import read_pdf
from .judgment import build_judgment_calls

LIMIT = 50 * 1024 ** 2
ROW_LIMIT = 100
FILE_LIMIT = 256 * 1024
DOCUMENT_LIMIT = 10 * 1024 ** 2
TEXT_LIMIT = 100_000
SUPPORTED = {".html", ".htm", ".txt", ".md", ".docx", ".pdf"}
WAKE = threading.Event()


class CanvasText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip = ""
        self.heading = []
        self.content = []

    def handle_starttag(self, tag, attrs):
        if self.skip:
            return
        if tag in {"script", "style", "title", "h1"}:
            self.skip = tag
        elif tag in {"p", "br", "div", "li", "tr", "blockquote"}:
            self.content.append("\n")

    def handle_endtag(self, tag):
        if tag == self.skip:
            self.skip = ""
        if tag in {"p", "div", "li", "tr", "blockquote"}:
            self.content.append("\n")

    def handle_data(self, data):
        if self.skip == "h1":
            self.heading.append(data)
        elif not self.skip:
            self.content.append(data)


def written_content(raw, extension):
    if extension in {".html", ".htm"}:
        parser = CanvasText()
        parser.feed(raw.decode("utf-8-sig", errors="replace"))
        heading = "".join(parser.heading)
        name = " ".join(heading.rsplit(":", 1)[1].split()) if ":" in heading else ""
        return name[:120], "".join(parser.content).strip()
    if extension in {".txt", ".md"}:
        return "", raw.decode("utf-8-sig", errors="replace").strip()
    if extension == ".pdf":
        try:
            body, count, ocr_pages, image_count = read_pdf(raw, text_limit=TEXT_LIMIT)
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError("Text could not be extracted from the PDF, including OCR.") from error
        note = (f"[Document: PDF, {count} pages; {image_count} embedded raster images; OCR used on pages {ocr_pages}. "
                "Instructor must inspect visuals, appendix images, and the Part A page boundary.]")
        return "", f"{note}\n\n{body}"
    if extension == ".docx":
        with zipfile.ZipFile(io.BytesIO(raw)) as document:
            body = document.getinfo("word/document.xml")
            if body.file_size > FILE_LIMIT:
                raise ValueError("The document is too large.")
            data = document.read(body)
            image_count = sum(name.startswith("word/media/") for name in document.namelist())
        namespace = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        xml = ElementTree.fromstring(data)
        body = "\n".join("".join(part.text or "" for part in paragraph.findall(".//w:t", namespace))
                         for paragraph in xml.findall(".//w:p", namespace)).strip()
        return "", (f"[Document: Word .docx; {image_count} embedded image(s). "
                    f"Visual and Part A page count require instructor inspection.]\n\n{body}")
    raise ValueError("Unsupported attachment.")


def parse_archive(raw):
    owners = {}
    expanded = 0
    has_pdf = False
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            if len(entries) > 1000:
                raise ValueError("The ZIP contains too many entries.")
            for info in entries:
                parts = PurePosixPath(info.filename.replace("\\", "/"))
                if info.is_dir() or any(part.startswith(".") or part == "__MACOSX" for part in parts.parts):
                    continue
                identity = re.fullmatch(r"(.+?)_(?:late_)?(\d{1,20})_(.+)", parts.name)
                key = identity[2] if identity else parts.name
                if key not in owners:
                    if len(owners) >= ROW_LIMIT:
                        raise ValueError("Use a ZIP with up to 100 student submissions.")
                    owners[key] = {"canvas_id": identity[2] if identity else "", "name": (
                        identity[1].replace("_", " ") if identity else parts.stem
                    )[:120], "texts": [], "unreadable": False, "submitted_document": False}
                row = owners[key]
                extension = parts.suffix.lower()
                pdf = extension == ".pdf"
                has_pdf |= pdf
                cap = DOCUMENT_LIMIT if extension in {".pdf", ".docx"} else FILE_LIMIT
                if info.file_size > cap or extension not in SUPPORTED:
                    row["unreadable"] = True
                    if pdf:
                        row["pdf_unreadable"] = True
                    continue
                expanded += info.file_size
                if expanded > LIMIT:
                    raise ValueError("The submissions expand to more than 50 MB.")
                try:
                    name, content = written_content(archive.read(info), extension)
                except (ValueError, RuntimeError, KeyError, OSError, zipfile.BadZipFile, ElementTree.ParseError, NotImplementedError):
                    row["unreadable"] = True
                    if pdf:
                        row["pdf_unreadable"] = True
                    continue
                if name:
                    row["name"] = name
                if extension in {".pdf", ".docx"} and content:
                    row["submitted_document"] = True
                if content and content not in row["texts"]:
                    row["texts"].append(content)
    except (OSError, zipfile.BadZipFile) as error:
        raise ValueError("Choose a readable Canvas submissions ZIP.") from error
    if not owners:
        raise ValueError("The ZIP contains no submissions.")
    rows = []
    for row in owners.values():
        text = "\n\n".join(row.pop("texts"))
        if len(text) > TEXT_LIMIT:
            row["unreadable"] = True
            text = ""
        rows.append({**row, "submission": text})
    if not has_pdf and not any(row["submission"] for row in rows):
        raise ValueError("No readable written submissions were found. Use a Canvas ZIP with HTML, TXT, DOCX or PDF files.")
    return rows


def initialize():
    with _connect() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS ponder_batches (
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, created_at REAL NOT NULL,
                week INTEGER NOT NULL, assignment TEXT NOT NULL, rubric TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ponder_rows (
                batch_id TEXT NOT NULL, position INTEGER NOT NULL, name TEXT NOT NULL,
                student_id TEXT, submission TEXT, state TEXT NOT NULL, warning TEXT NOT NULL,
                result_id TEXT, result TEXT, error TEXT NOT NULL DEFAULT '', canvas_submitted_at TEXT,
                PRIMARY KEY (batch_id, position)
            );
        """)
        if "canvas_submitted_at" not in {row["name"] for row in db.execute("PRAGMA table_info(ponder_rows)")}:
            db.execute("ALTER TABLE ponder_rows ADD COLUMN canvas_submitted_at TEXT")
        db.execute("UPDATE ponder_rows SET state='queued' WHERE state='processing'")


def enqueue(owner, assignment, rubric, rows, roster):
    batch_id = uuid.uuid4().hex
    by_canvas_id = {entry["identifier"].casefold(): entry for entry in roster}
    with _connect() as db:
        db.execute("INSERT INTO ponder_batches VALUES (?,?,?,?,?,?)", (
            batch_id, owner, time.time(), assignment["week"], json.dumps(assignment), json.dumps(rubric),
        ))
        for pos, row in enumerate(rows, 1):
            student = by_canvas_id.get(f"canvas {row['canvas_id']}", {})
            submission = row["submission"]
            warning = "Review the original in Canvas. Some files could not be read." if row["unreadable"] and submission else ""
            if assignment["week"] == 8 and submission:
                warning = " ".join(filter(None, (warning,
                    "Review the original Word/PDF visual, appendix images, and Part A page count before finalizing.",
                    "No readable Word/PDF attachment was found in this ZIP." if not row.get("submitted_document") else "")))
            error = "" if submission else "This row has no readable text. Open the original submission in Canvas."
            if not submission and row.get("pdf_unreadable"):
                error = "Text could not be extracted from the PDF. Review the original in Canvas."
            db.execute("""INSERT INTO ponder_rows
                          (batch_id, position, name, student_id, submission, state, warning, error)
                          VALUES (?,?,?,?,?,?,?,?)""",
                       (batch_id, pos, student.get("name", row["name"]), student.get("id"), submission,
                        "queued" if submission else "error", warning, error))
    WAKE.set()
    return batch_id


def batches(owner):
    with _connect() as db:
        return [{"id": b["id"], "week": b["week"], "title": json.loads(b["assignment"])["title"]}
                for b in db.execute("SELECT * FROM ponder_batches WHERE owner=? ORDER BY created_at DESC", (owner,))]


def batch(owner, batch_id):
    with _connect() as db:
        info = db.execute("SELECT * FROM ponder_batches WHERE id=? AND owner=?", (batch_id, owner)).fetchone()
        if info is None:
            return None
        rows = db.execute("""SELECT r.position,r.name,r.state,r.warning,r.error,g.final_total,r.canvas_submitted_at,
                                    r.result,length(trim(coalesce(g.feedback,'')))>0 AS has_feedback,
                                    r.submission IS NOT NULL AND length(r.submission)>0 AS can_retry
                             FROM ponder_rows r LEFT JOIN grades g ON g.id=r.result_id
                             WHERE r.batch_id=? ORDER BY r.position""", (batch_id,)).fetchall()
        output = []
        for row in rows:
            record = dict(row)
            stored = record.pop("result")
            result = json.loads(stored) if stored else {}
            record["proposed"] = result.get("recommended_total")
            record["can_finalize"] = (record["state"] == "ready" and record["final_total"] is None
                                      and not record["warning"] and record["proposed"] is not None)
            output.append(record)
        maximum = sum(item["max_points"] for item in json.loads(info["rubric"])["criteria"])
        return {"id": batch_id, "week": info["week"], "title": json.loads(info["assignment"])["title"],
                "possible": maximum, "rows": output}


def draft(owner, batch_id, position):
    with _connect() as db:
        row = db.execute("""SELECT r.name,r.student_id,r.submission,r.result,b.rubric,g.final_total,r.warning,
                                   r.canvas_submitted_at,
                                   g.final_scores,g.teacher_note,g.feedback
                            FROM ponder_rows r JOIN ponder_batches b ON b.id=r.batch_id
                            LEFT JOIN grades g ON g.id=r.result_id
                            WHERE b.owner=? AND b.id=? AND r.position=?""", (owner, batch_id, position)).fetchone()
        if row is None or not row["result"]:
            return None
        result = json.loads(row["result"])
        if "judgment_calls" not in result and row["submission"]:
            result["judgment_calls"] = build_judgment_calls(row["submission"], json.loads(row["rubric"]), result)
        return {"name": row["name"], "student_id": row["student_id"], "submission": row["submission"] or "",
                "result": result, "final_total": row["final_total"],
                "final_scores": json.loads(row["final_scores"]) if row["final_scores"] else None,
                "note": row["teacher_note"], "feedback": row["feedback"], "warning": row["warning"],
                "canvas_submitted_at": row["canvas_submitted_at"]}


def final_feedback(owner, batch_id, position):
    with _connect() as db:
        row = db.execute("""SELECT g.feedback FROM ponder_rows r
                            JOIN ponder_batches b ON b.id=r.batch_id
                            JOIN grades g ON g.id=r.result_id AND g.owner=b.owner
                            WHERE b.owner=? AND b.id=? AND r.position=? AND g.final_total IS NOT NULL""",
                         (owner, batch_id, position)).fetchone()
    return row["feedback"] if row else None


def mark_canvas_submission(owner, batch_id, position, submitted):
    with _connect() as db:
        stamp = datetime.now(timezone.utc).isoformat() if submitted else None
        row = db.execute("""UPDATE ponder_rows AS r
                            SET canvas_submitted_at=CASE WHEN ? THEN coalesce(canvas_submitted_at,?) ELSE NULL END
                            WHERE batch_id=? AND position=?
                            AND EXISTS (SELECT 1 FROM ponder_batches b JOIN grades g ON g.owner=b.owner
                                        WHERE b.id=r.batch_id AND b.owner=? AND g.id=r.result_id
                                        AND g.final_total IS NOT NULL)
                            RETURNING canvas_submitted_at""", (submitted, stamp, batch_id, position, owner)).fetchone()
        return dict(row) if row else None


def retry(owner, batch_id, position):
    with _connect() as db:
        cursor = db.execute("""UPDATE ponder_rows SET state='queued',error=''
                               WHERE batch_id=? AND position=? AND state='error' AND length(submission)>0
                               AND EXISTS (SELECT 1 FROM ponder_batches WHERE id=? AND owner=?)""",
                            (batch_id, position, batch_id, owner))
    if cursor.rowcount:
        WAKE.set()
    return bool(cursor.rowcount)


def rubric_for_record(owner, record_id):
    with _connect() as db:
        row = db.execute("""SELECT b.rubric FROM ponder_rows r JOIN ponder_batches b ON b.id=r.batch_id
                            WHERE b.owner=? AND r.result_id=?""", (owner, record_id)).fetchone()
        return json.loads(row["rubric"]) if row else None


def next_row():
    with _connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""SELECT r.*,b.owner,b.week,b.assignment,b.rubric
                            FROM ponder_rows r JOIN ponder_batches b ON b.id=r.batch_id WHERE r.state='queued'
                            ORDER BY b.created_at,r.position LIMIT 1""").fetchone()
        if row:
            db.execute("UPDATE ponder_rows SET state='processing' WHERE batch_id=? AND position=?",
                       (row["batch_id"], row["position"]))
        return row


def run(grade):
    while True:
        WAKE.clear()
        try:
            row = next_row()
            if row is None:
                WAKE.wait(10)
                continue
            key = (row["batch_id"], row["position"])
            assignment, rubric = json.loads(row["assignment"]), json.loads(row["rubric"])
            try:
                result = grade(row["submission"], assignment, rubric, row["owner"])
                with _connect() as db:
                    record_id = insert_recommendation(db, row["week"], assignment["title"], result, row["owner"])
                    body = json.dumps({**result, "record_id": record_id, "rubric": rubric})
                    db.execute("UPDATE ponder_rows SET state='ready',result_id=?,result=? WHERE batch_id=? AND position=?",
                               (record_id, body, *key))
            except Exception as exc:
                logging.exception("Batch grading failed for position %s", row["position"])
                with _connect() as db:
                    db.execute("UPDATE ponder_rows SET state='error',error=? WHERE batch_id=? AND position=?",
                               (_grading_error(exc), *key))
        except Exception:
            logging.error("The Ponder batch worker could not read or update the queue.")
            WAKE.wait(10)


def _grading_error(exc):
    detail = str(exc).lower()
    if "timed out" in detail or "timeout" in detail:
        return "Ollama timed out before finishing this submission. Retry it; if this repeats, check model availability."
    if "invalid design grading data" in detail or "invalid grading data" in detail:
        return "Ollama returned an invalid grading response twice. Retry this submission."
    if "urlopen error" in detail or "connection refused" in detail or "ollama request failed" in detail:
        return "The grader could not connect to Ollama. Check the model connection and retry."
    return f"Grading failed ({type(exc).__name__}). Retry this submission or check the service log."
