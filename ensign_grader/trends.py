"""Aggregate recent grading decisions into instructor and class feedback."""

import json
import re
from collections import Counter
from decimal import Decimal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .cli import model_generation_options, model_thinking_option


def score_snapshot(rows, rubric):
    count = len(rows)
    possible = sum(item["max_points"] for item in rubric["criteria"])
    if not count:
        return {"submission_count": 0, "reviewed_count": 0, "average_total": 0,
                "average_percent": 0, "possible_total": possible,
                "score_ranges": [], "areas": [], "weeks": {}}
    area_scores = {item["name"]: [] for item in rubric["criteria"]}
    area_ratings = {item["name"]: Counter() for item in rubric["criteria"]}
    totals = []
    weeks = Counter()
    reviewed = 0
    notes = []
    connection_examples = []
    for row in rows:
        weeks[row["week"]] += 1
        if row["final_scores"]:
            reviewed += 1
        criteria = row["final_scores"] or row["recommendation"]["criteria"]
        total = Decimal("0")
        for item in criteria:
            area_scores[item["name"]].append(Decimal(str(item["points"])))
            area_ratings[item["name"]][item["rating"]] += 1
            total += Decimal(str(item["points"]))
        totals.append(Decimal(str(row.get("final_total") if row.get("final_total") is not None else total)))
        if row["teacher_note"] and len(notes) < 20:
            notes.append(row["teacher_note"][:500])
        connection = next((item for item in row["recommendation"]["criteria"]
                           if item["name"].startswith("Connection Between")), None)
        if connection and connection["rating"] in ("Needs Improvement", "Satisfactory") and len(connection_examples) < 12:
            connection_examples.append(connection["feedback"][:350])
    def average(values):
        return round(float(sum(values) / len(values)), 1)
    bands = [("0–9", 0, 10), ("10–19", 10, 20), ("20–29", 20, 30), ("30–40", 30, possible + 1)]
    return {"submission_count": count, "reviewed_count": reviewed,
            "average_total": average(totals),
            "average_percent": round(float(sum(totals) / count / possible * 100), 2),
            "possible_total": possible,
            "score_ranges": [{"range": label, "count": sum(lower <= total < upper for total in totals)}
                             for label, lower, upper in bands],
            "weeks": dict(sorted(weeks.items())),
            "areas": [{"name": criterion["name"], "average": average(area_scores[criterion["name"]]),
                       "possible": criterion["max_points"],
                       "ratings": dict(area_ratings[criterion["name"]])}
                      for criterion in rubric["criteria"]],
            "teacher_notes": notes, "connection_feedback_examples": connection_examples}


def render_canvas_feedback(snapshot, observations):
    """Put exact stored statistics around editable model-written class advice."""
    count = snapshot["submission_count"]
    reviewed = snapshot["reviewed_count"]
    model_only = count - reviewed
    weeks = ", ".join(f"Week {week}" for week in snapshot["weeks"])
    area_lines = [f"- {area['name']}: {area['average']}/{area['possible']}"
                  for area in snapshot["areas"]]
    range_lines = [f"- {item['range']} points: {item['count']} submission{'s' if item['count'] != 1 else ''}"
                   for item in snapshot["score_ranges"]]
    examples = {
        1: "If you actually practiced a PowerShell command, explain what you ran, what the output showed, how you corrected a misunderstanding, and how that experience changed your approach to studying and seeking spiritual guidance.",
        2: "If you used virtual machines, explain how separating workloads and adjusting CPU or memory affects a service when demand changes, then connect that stewardship to the spiritual idea. This is an illustration, not a claim about the Church's infrastructure.",
        3: "If you configured a network, name a protocol, IP setting, route, or firewall rule, describe what happens when it is wrong, and connect that real dependence on communication to the spiritual prompt.",
        4: "If you managed accounts, explain how group membership grants a permission and how least privilege limits access, then consider what that organization helps you understand about callings and responsibilities.",
        5: "If you worked with identity-based security, describe a concrete check such as multifactor authentication or a least-privilege role, what it protects, and how that informs your reflection on spiritual safety.",
        6: "If you troubleshot a service, describe the symptom, one log or test you checked, the change you tried, and the result; then connect that process to studying a question out before seeking confirmation.",
        7: "Use your actual final project: name a technical choice, what you tested, what result you observed, and how that experience changed your learning or perspective.",
    }
    if len(snapshot["weeks"]) == 1:
        example = examples.get(next(iter(snapshot["weeks"])))
    else:
        example = ("Choose one real tool or configuration from the week you are writing about. Explain what you did, "
                   "what happened, and why that technical process changed your thinking about the spiritual principle.")
    lines = [f"Ponder assignment feedback — {weeks}", "", observations["class_opening"].strip(), "",
             "By the numbers", f"- Submissions reviewed: {count}",
             f"- Average saved score: {snapshot['average_total']}/{snapshot['possible_total']} ({snapshot['average_percent']}%)",
             f"- Instructor-confirmed scores: {reviewed}; model recommendations awaiting instructor review: {model_only}",
             "", "Average rubric scores", *area_lines, "", "Score ranges", *range_lines,
             "", "What is going well", *[f"- {item.strip()}" for item in observations["strengths"]],
             "", "Where we can go deeper", *[f"- {item.strip()}" for item in observations["growth_areas"]],
             "", "One possible direction (use only if it fits your own work)", example,
             "", "Questions to ask before submitting", "- What did I personally learn or rethink?",
             "- What specific technical concept or class-related action did I try, observe, or explain?",
             "- How does that experience connect to the spiritual principle?",
             "- What will I do differently because of it?", "", observations["class_closing"].strip(),
             "", "AI tools assisted in organizing this announcement. Final comments, observations, and grading decisions are reviewed and determined by the instructor."]
    return "\n".join(lines)


def temper_unverified_claims(answer, snapshot):
    """Keep model prose from presenting unsupported class-wide counts as observations."""
    def overstates(text):
        return bool(re.search(r"\b(?:all|every|everyone|each|many|most)\b", text, re.I))
    if overstates(answer["teacher_summary"]):
        weakest = min(snapshot["areas"], key=lambda area: area["average"] / area["possible"])
        answer["teacher_summary"] = (
            f"The {snapshot['submission_count']} saved submissions average {snapshot['average_total']}/{snapshot['possible_total']}; "
            f"{snapshot['reviewed_count']} have instructor-confirmed scores. "
            f"{weakest['name']} has the lowest average share of available points, so review its feedback for a useful class-wide next step.")
    if overstates(answer["class_opening"]):
        answer["class_opening"] = ("Thank you for reflecting on how faith, learning, and technology connect. "
                                   "The saved feedback offers useful starting points and shows where more personal and course-specific detail can help.")
    strengths = [item for item in answer["strengths"] if not overstates(item)]
    if not strengths:
        strengths = ["The saved rubric scores show attempts to connect spiritual ideas with technical learning."]
    answer["strengths"] = strengths
    growth = [item for item in answer["growth_areas"] if not overstates(item)]
    if not growth:
        growth = ["Describe one real class-related technical action or concept, what happened or why it works, and how it affected your spiritual insight."]
    answer["growth_areas"] = growth
    if overstates(answer["class_closing"]):
        answer["class_closing"] = ("I look forward to seeing your next reflections become more personal, specific, and connected to what we practice in class.")
    return answer


def summarize_recent(rows, rubric, model, url, timeout=120, technical_focus=None):
    snapshot = score_snapshot(rows, rubric)
    if snapshot["submission_count"] < 2:
        raise ValueError("At least two graded submissions are needed for a 24-hour summary")
    system = ("You help an instructor write encouraging, honest class-wide Ponder feedback. "
              "Use only the aggregate score data and anonymized notes supplied. Do not invent counts, "
              "percentages, score distributions, themes, student quotes, or individual details. "
              "Return teacher_summary as two or three sentences for the instructor, class_opening as a "
              "short paragraph addressed directly to the class as 'you', one or two strengths, one to "
              "three growth areas, and a brief encouraging class_closing. The app inserts exact counts, "
              "rubric averages, score ranges, reflection questions, and an AI disclosure separately; "
              "do not repeat numbers or a disclosure in your prose. "
              "The announcement should resemble an instructor's constructive Canvas note: value genuine "
              "effort, distinguish polished generalities from a personal aha moment, and explain what a "
              "stronger response would do. Be concrete about the spiritual and technical connection: name "
              "a class concept or action, how it works or what was observed, and why that changed the "
              "student's thinking. Do not require a low-level configuration for a week whose prompt does "
              "not name one. Use weekly_technical_focus only as an illustration, not a required answer. "
              "Mention a class-wide weakness or strength only when the snapshot or notes support it. "
              "Do not say all, every, many, or most students showed a particular belief, effort, "
              "experience, or skill: these aggregate records do not establish such counts. Prefer "
              "'the saved feedback suggests' or 'one recurring area for growth' and avoid claims "
              "about spiritual sincerity. "
              "If only model recommendations are available, call trends provisional. Never judge anyone's "
              "spiritual sincerity or assert that the Church uses a specific unverified architecture. "
              "No individual scores or identifying details. Return only JSON.")
    schema = {"type": "object", "additionalProperties": False,
              "properties": {"teacher_summary": {"type": "string"},
                             "class_opening": {"type": "string"},
                             "strengths": {"type": "array", "minItems": 1, "maxItems": 2, "items": {"type": "string"}},
                             "growth_areas": {"type": "array", "minItems": 1, "maxItems": 3, "items": {"type": "string"}},
                             "class_closing": {"type": "string"}},
              "required": ["teacher_summary", "class_opening", "strengths", "growth_areas", "class_closing"]}
    payload = json.dumps({"model": model, "stream": False, "format": schema, **model_thinking_option(model),
                          "options": model_generation_options(model),
                          "messages": [{"role": "system", "content": system},
                                       {"role": "user", "content": json.dumps({"score_snapshot": snapshot,
                                                                                  "weekly_technical_focus": technical_focus or {}},
                                                                                 ensure_ascii=False)}]}).encode()
    endpoint = url.rstrip("/") + "/api/chat"
    try:
        with urlopen(Request(endpoint, data=payload, headers={"Content-Type": "application/json"}), timeout=timeout) as response:
            answer = json.loads(json.load(response)["message"]["content"])
    except (HTTPError, URLError, TimeoutError, KeyError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Could not summarize recent grades: {exc}") from exc
    if not all(isinstance(answer.get(key), str) and answer[key].strip()
               for key in ("teacher_summary", "class_opening", "class_closing")):
        raise RuntimeError("The summary model returned an incomplete response")
    if not all(isinstance(answer.get(key), list) and answer[key]
               and all(isinstance(item, str) and item.strip() for item in answer[key])
               for key in ("strengths", "growth_areas")):
        raise RuntimeError("The summary model returned incomplete class themes")
    answer = temper_unverified_claims(answer, snapshot)
    return {**snapshot, "teacher_summary": answer["teacher_summary"],
            "canvas_feedback": render_canvas_feedback(snapshot, answer)}
