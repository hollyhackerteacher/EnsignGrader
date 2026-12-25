"""Locate real submission passages that merit an instructor's closer review."""

import re


_DESIGN_ANCHORS = {
    "Business needs, OU structure, and visual": r"Figure\s*\d+|OU structure|StudentSuccessCenter|Computers\s*\(OU\)",
    "Users, groups, and folder access": r"NTFS\s+Permissions|Share\s+Permissions|Advising\s+Documents|Admin\s+Reports",
    "Group Policy plan": r"Default\s+Domain\s+Policy|Group\s+Policy\s+Plan|GPO_",
    "Backup administrator plan": r"backup\s+administrator|Domain\s+Admins|adm[_-]backup",
    "AI process, feedback decisions, and verification": r"Appendix\s+B2|AI\s+review\s+and\s+revision|recommended\s+score|review\s+prompt",
}
_TECHNICAL = r"\b(?:virtualization|hypervisor|VMs?|cloud|AWS|Azure|server|network|cybersecurity|security|PowerShell|GPO|NTFS|troubleshooting)\b"
_SPIRITUAL = r"\b(?:Spirit|faith|gospel|Lord|prayer|temple|testimony|Christ)\b"
_GAP = re.compile(r"\b(?:however|but|lacks?|missing|unclear|does not|needs?|could|should|verify|limited)\b", re.I)
_WORDS = re.compile(r"[a-z][a-z0-9_-]{3,}", re.I)
_STOP = {"this", "that", "with", "from", "their", "there", "would", "could", "should", "student",
         "submission", "provides", "includes", "clearly", "specific", "points", "plan", "design"}


def _page_at(text, position):
    pages = list(re.finditer(r"\[PDF page (\d+)\]", text[:position]))
    return f"PDF page {pages[-1].group(1)}" if pages else None


def _quote_match(text, feedback):
    for match in re.finditer(r"['\"“‘]([^'\"”’\n]{7,100})['\"”’]", feedback):
        quote = match.group(1).strip()
        found = re.search(re.escape(quote).replace(r"\ ", r"\s+"), text, re.I)
        if found:
            return found.start(), found.end()
    return None


def _anchor_match(text, name):
    pattern = _DESIGN_ANCHORS.get(name)
    if pattern:
        found = re.search(pattern, text, re.I)
        if found:
            return found.start(), found.end()
    if "Spiritual and Technical" in name:
        technical = list(re.finditer(_TECHNICAL, text, re.I))
        spiritual = list(re.finditer(_SPIRITUAL, text, re.I))
        for match in technical:
            if any(abs(match.start() - other.start()) < 360 for other in spiritual):
                return match.start(), match.end()
    if "Life Experience" in name:
        found = re.search(r"\b(?:I|my)\b.{20,260}\b(?:when|during|learned|realized|tried|worked)\b", text, re.I | re.S)
        if found:
            return found.start(), min(found.start() + 60, found.end())
    if "Depth" in name:
        found = re.search(r"\b(?:I learned|I realized|because|this changed|I noticed|I would)\b", text, re.I)
        if found:
            return found.start(), found.end()
    return None


def _overlap_match(text, feedback):
    terms = {word.lower() for word in _WORDS.findall(feedback) if word.lower() not in _STOP}
    if not terms:
        return None
    best = None
    for match in re.finditer(r"[^\n]{40,450}", text):
        segment = match.group(0)
        if segment.startswith("[") or "rubric" in segment.lower() and "points" in segment.lower():
            continue
        score = len(terms.intersection(word.lower() for word in _WORDS.findall(segment)))
        if best is None or score > best[0]:
            best = score, match.start(), match.end()
    return (best[1], best[2]) if best and best[0] >= 2 else None


def _excerpt(text, match):
    start, end = match
    left = max(0, start - 115)
    right = min(len(text), end + 225)
    page_start = text.rfind("[PDF page ", 0, start)
    if page_start >= 0:
        marker_end = text.find("\n", page_start)
        if marker_end >= 0:
            left = max(left, marker_end + 1)
    next_page = text.find("[PDF page ", end)
    if next_page >= 0:
        right = min(right, next_page)
    if left > 0 and not text[left - 1].isspace():
        while left < start and not text[left].isspace():
            left += 1
    if right < len(text) and not text[right].isspace():
        while right > end and not text[right - 1].isspace():
            right -= 1
    if right <= left:
        left, right = start, end
    while left < right and text[left].isspace():
        left += 1
    while right > left and text[right - 1].isspace():
        right -= 1
    return left, right, text[left:right]


def _question(item, maximum, is_design):
    name = item["name"]
    feedback = item["feedback"].strip()
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])", feedback)
    gap = next((sentence for sentence in sentences if _GAP.search(sentence)), "")
    if is_design and name == "Users, groups, and folder access" and re.search(r"\bNTFS\b", feedback, re.I) and re.search(r"\bShare\b", feedback, re.I):
        return "Are share-level principals and rights stated separately from NTFS rights, and is an advisor denial test proposed?"
    if is_design and name == "AI process, feedback decisions, and verification" and item["points"] < maximum:
        return "Does the appendix document the second AI's 40-point score, feedback decisions, and one checked technical claim?"
    if is_design and name == "Business needs, OU structure, and visual" and item["points"] == maximum:
        return "Does the plan locate staff workstations and provide a useful visual, or only describe a lab test computer?"
    if is_design and name == "AI process, feedback decisions, and verification" and item["points"] == maximum:
        return "Confirm the two AI prompts, 40-point review score, feedback decisions, and one checked technical claim."
    if gap:
        if len(gap) > 175:
            gap = gap[:175].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
        return gap
    if item["points"] < maximum:
        return f"Does this passage support the recommended {item['points']}/{maximum} for this rubric area?"
    return "Confirm that the cited passage supports full credit in this rubric area."


def build_judgment_calls(submission, rubric, result, limit=None):
    """Return excerpts copied verbatim from the submission; never generate a student quote."""
    if not submission or not isinstance(result.get("criteria"), list):
        return []
    text = submission[:120_000]
    by_name = {item["name"]: item for item in result["criteria"]}
    is_design = rubric.get("assignment") == "Design an IT Environment with AI"
    if limit is None:
        limit = 2 if is_design else 3
    ranked = []
    for criterion in rubric.get("criteria", []):
        item = by_name.get(criterion["name"])
        if not item:
            continue
        maximum = criterion["max_points"]
        partial = item["points"] < maximum
        priority = (maximum - item["points"]) / maximum if maximum else 0
        if is_design and criterion["name"] in (_DESIGN_ANCHORS.keys()):
            if criterion["name"] == "Business needs, OU structure, and visual":
                priority += 0.20
            elif criterion["name"] == "AI process, feedback decisions, and verification":
                priority += 0.15
        elif not is_design and "Spiritual and Technical" in criterion["name"]:
            priority += 0.20
        elif not is_design and "Depth of Exploration" in criterion["name"]:
            priority += 0.10
        if not partial and priority == 0:
            continue
        if is_design and criterion["name"] == "Business needs, OU structure, and visual":
            match = _anchor_match(text, criterion["name"]) or _quote_match(text, item["feedback"])
        else:
            match = _quote_match(text, item["feedback"]) or _anchor_match(text, criterion["name"])
        if not match:
            match = _overlap_match(text, item["feedback"])
        if not match:
            continue
        start, end, quote = _excerpt(text, match)
        if len(quote) < 15:
            continue
        ranked.append((priority, criterion["name"], {
            "area": criterion["name"], "recommended_points": item["points"],
            "possible_points": maximum, "question": _question(item, maximum, is_design),
            "excerpt": quote, "page": _page_at(text, match[0]),
            "source_start": start, "source_end": end,
        }))
    ranked.sort(key=lambda row: (-row[0], row[1]))
    if is_design and not ranked:
        return []
    return [call for _, _, call in ranked[:limit]]
