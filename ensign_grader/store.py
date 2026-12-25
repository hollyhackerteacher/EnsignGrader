"""Instructor grading decisions and short-lived aggregate history."""

import json
import os
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


RETENTION_SECONDS = 90 * 24 * 60 * 60
OWNERS = {"instructor", "instructortestuser"}


def _check_owner(owner):
    if owner not in OWNERS:
        raise ValueError("Unknown instructor account")


@contextmanager
def _connect():
    path = Path(os.environ.get("GRADER_DB_PATH", "/var/lib/ensigngrader/grades.sqlite3"))
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("""CREATE TABLE IF NOT EXISTS grades (
        id TEXT PRIMARY KEY,
        created_at REAL NOT NULL,
        week INTEGER NOT NULL,
        assignment_title TEXT NOT NULL,
        recommendation TEXT NOT NULL,
        final_scores TEXT,
        final_total INTEGER,
        teacher_note TEXT,
        reviewed_at REAL,
        owner TEXT NOT NULL DEFAULT 'instructor'
    )""")
    columns = {row[1] for row in connection.execute("PRAGMA table_info(grades)")}
    if "final_total" not in columns:
        connection.execute("ALTER TABLE grades ADD COLUMN final_total INTEGER")
    if "owner" not in columns:
        connection.execute("ALTER TABLE grades ADD COLUMN owner TEXT NOT NULL DEFAULT 'instructor'")
    for column, kind in (("student_id", "TEXT"), ("feedback", "TEXT"), ("possible", "INTEGER")):
        if column not in columns:
            try:
                connection.execute(f"ALTER TABLE grades ADD COLUMN {column} {kind}")
            except sqlite3.OperationalError as exc:
                if "duplicate column name" not in str(exc).lower():
                    raise
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def save_recommendation(week, title, result, owner):
    with _connect() as db:
        return insert_recommendation(db, week, title, result, owner)


def insert_recommendation(db, week, title, result, owner):
    _check_owner(owner)
    record_id = uuid.uuid4().hex
    recommendation = {"summary": result["summary"], "criteria": result["criteria"]}
    now = time.time()
    bulk_available = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ponder_rows'").fetchone()
    keep = "AND NOT EXISTS (SELECT 1 FROM ponder_rows WHERE result_id=grades.id)" if bulk_available else ""
    db.execute(f"DELETE FROM grades WHERE created_at < ? AND student_id IS NULL {keep}", (now - RETENTION_SECONDS,))
    db.execute("INSERT INTO grades (id, created_at, week, assignment_title, recommendation, owner) VALUES (?, ?, ?, ?, ?, ?)",
               (record_id, now, week, title, json.dumps(recommendation, ensure_ascii=False), owner))
    return record_id


def recommendation_week(record_id, owner):
    """Find the saved assignment before accepting instructor score fields."""
    _check_owner(owner)
    if not isinstance(record_id, str) or len(record_id) != 32:
        raise ValueError("Invalid grading decision")
    with _connect() as db:
        row = db.execute("SELECT week FROM grades WHERE id=? AND owner=?", (record_id, owner)).fetchone()
    if row is None:
        raise ValueError("This grading result is no longer available")
    return row["week"]


def save_review(record_id, ratings, scores, total, note, rubric, owner, student_id, feedback="", *, batch=False):
    _check_owner(owner)
    if not isinstance(record_id, str) or len(record_id) != 32 or not isinstance(ratings, dict) or not isinstance(scores, dict):
        raise ValueError("Invalid grading decision")
    if not isinstance(note, str) or len(note) > 5000:
        raise ValueError("Instructor note must be under 5,000 characters")
    if not isinstance(student_id, str) or not re.fullmatch(r"[0-9a-f]{32}", student_id):
        raise ValueError("Choose a student from your roster")
    if not isinstance(feedback, str) or len(feedback) > 8000:
        raise ValueError("Keep student feedback under 8,000 characters")
    expected = {item["name"] for item in rubric["criteria"]}
    if set(ratings) != expected or set(scores) != expected:
        raise ValueError("Choose a final rating and whole-point score for every rubric area")
    final = []
    for criterion in rubric["criteria"]:
        choices = {rating["name"]: rating["points"] for rating in criterion["ratings"]}
        chosen = ratings[criterion["name"]]
        if chosen not in choices:
            raise ValueError(f"Invalid rating for {criterion['name']}")
        score = scores[criterion["name"]]
        if type(score) is not int or not 0 <= score <= criterion["max_points"]:
            raise ValueError(f"Choose whole points from 0 to {criterion['max_points']} for {criterion['name']}")
        final.append({"name": criterion["name"], "rating": chosen, "points": score})
    possible = sum(item["max_points"] for item in rubric["criteria"])
    if type(total) is not int or not 0 <= total <= possible:
        raise ValueError(f"Final total must be a whole number from 0 to {possible}")
    with _connect() as db:
        cursor = db.execute("""UPDATE grades SET final_scores = ?, final_total = ?, teacher_note = ?,
                            reviewed_at = ?, student_id = ?, feedback = ?, possible = ?
                            WHERE id = ? AND owner = ? AND (student_id IS NULL OR student_id = ?)
                            AND (? = 0 OR final_total IS NULL)""",
                            (json.dumps(final), total, note.strip(), time.time(), student_id,
                             feedback.strip(), possible, record_id, owner, student_id, batch))
        if cursor.rowcount != 1:
            raise ValueError("This grading result is no longer available")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ponder_rows'").fetchone():
            db.execute("UPDATE ponder_rows SET submission=NULL, student_id=? WHERE result_id=?", (student_id, record_id))
    return {"criteria": final, "total": total, "area_total": sum(item["points"] for item in final)}


def calibration_examples(week, owner, limit=5):
    _check_owner(owner)
    with _connect() as db:
        rows = db.execute("""SELECT recommendation, final_scores, final_total, teacher_note FROM grades
                             WHERE week = ? AND owner = ? AND reviewed_at IS NOT NULL
                             ORDER BY reviewed_at DESC LIMIT ?""", (week, owner, limit)).fetchall()
    examples = []
    for row in rows:
        recommended = json.loads(row["recommendation"])
        final = json.loads(row["final_scores"])
        if not row["teacher_note"] and all(
                prior["points"] == chosen["points"]
                for prior, chosen in zip(recommended["criteria"], final)) and row["final_total"] == sum(item["points"] for item in recommended["criteria"]):
            continue
        examples.append({"model_ratings": [{"name": item["name"], "rating": item["rating"], "points": item["points"]}
                                            for item in recommended["criteria"]],
                         "instructor_ratings": [{"name": item["name"], "rating": item["rating"], "points": item["points"]}
                                                for item in final],
                         "instructor_total": row["final_total"],
                         "instructor_note": row["teacher_note"] or ""})
    return examples


def recent_grades(owner, hours=24):
    _check_owner(owner)
    cutoff = time.time() - hours * 60 * 60
    with _connect() as db:
        rows = db.execute("""SELECT created_at, week, assignment_title, recommendation,
                                    final_scores, final_total, teacher_note FROM grades
                             WHERE created_at >= ? AND owner = ? ORDER BY created_at DESC""", (cutoff, owner)).fetchall()
    return [{"created_at": row["created_at"], "week": row["week"],
             "assignment_title": row["assignment_title"],
             "recommendation": json.loads(row["recommendation"]),
             "final_scores": json.loads(row["final_scores"]) if row["final_scores"] else None,
             "final_total": row["final_total"],
             "teacher_note": row["teacher_note"] or ""} for row in rows]


def recent_finalized_grades(owner, hours=24):
    """Small instructor-only receipt list for finalized scores."""
    _check_owner(owner)
    cutoff = time.time() - hours * 60 * 60
    with _connect() as db:
        rows = db.execute("""SELECT reviewed_at, week, assignment_title, final_total FROM grades
                             WHERE reviewed_at >= ? AND owner = ? AND final_total IS NOT NULL
                             ORDER BY reviewed_at DESC""", (cutoff, owner)).fetchall()
    return [{"reviewed_at": row["reviewed_at"], "week": row["week"], "assignment_title": row["assignment_title"],
             "final_total": row["final_total"]} for row in rows]


def student_grades(owner, rubric, design_rubric=None):
    _check_owner(owner)
    ponder_limits = {item["name"]: item["max_points"] for item in rubric["criteria"]}
    design_limits = {item["name"]: item["max_points"] for item in design_rubric["criteria"]} if design_rubric else ponder_limits
    with _connect() as db:
        rows = db.execute("""SELECT id, week, assignment_title, recommendation, final_scores,
                                    final_total, reviewed_at, student_id, feedback, possible, teacher_note
                             FROM grades WHERE owner = ? AND final_total IS NOT NULL AND student_id IS NOT NULL
                             ORDER BY reviewed_at DESC""", (owner,)).fetchall()
    result = []
    for row in rows:
        limits = design_limits if row["week"] == 8 else ponder_limits
        proposed = json.loads(row["recommendation"])
        prior = {item["name"]: item for item in proposed["criteria"]}
        criteria = [
            {**item, "possible": limits.get(item["name"]), "recommended": prior.get(item["name"], {}).get("points"),
             "reason": prior.get(item["name"], {}).get("feedback") or prior.get(item["name"], {}).get("reason", "")}
            for item in json.loads(row["final_scores"])
        ]
        result.append({
            "id": row["id"], "type": "ponder", "student_id": row["student_id"], "week": row["week"],
            "assignment": row["assignment_title"], "total": row["final_total"],
            "possible": row["possible"] or sum(limits.values()), "finalized_at": row["reviewed_at"],
            "note": row["teacher_note"] or "", "feedback": row["feedback"] or "", "criteria": criteria,
            "summary": proposed["summary"],
        })
    return result

