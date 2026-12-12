"""Turns RFP text into: summary / issuer / deadline + a compliance checklist of requirements."""
import json
import re
from datetime import date

from django.utils import timezone

from . import llm

CATEGORIES = [
    "Technical", "Commercial", "Legal", "Compliance", "Submission", "Submission rules", "Other", "Information",
    "Staffing", "SLA and support", "Security", "Delivery and timeline", "Reporting", "Pricing",
]
MAX_WINDOWS = 30
MAX_REQUIREMENTS = 200

SYSTEM_REQ = (
    "You are a senior bid manager. Extract only actionable obligations a bidder must or should satisfy. "
    "Do not turn headings, table-of-contents entries, background, invitations, descriptions, or other "
    "non-obligatory statements into requirements. Exclude these rather than paraphrasing them as obligations. "
    "Classify page limits, document formats, currency or price format, submission deadlines, sealed envelopes, "
    "number of copies, response language, and validity periods as 'Submission rules'; these are response "
    "constraints, not company capabilities."
)
REQ_PROMPT = (
    "Extract all distinct actionable obligations from this RFP excerpt. An obligation usually says shall, "
    "must, should, required, need to, will provide, minimum, or gives a direct instruction to the bidder. "
    "Headings (including 'Proposal Format and Submission'), table-of-contents lines, background/introduction "
    "sentences (such as an organisation inviting vendors to submit proposals), and descriptions with no "
    "obligation are not requirements. Never prefix a requirement with a section heading, such as Scope. Do not invent obligations or turn RFP thresholds into company claims. "
    "Classify page limits, document formats, currency or price format (including AUD/GST requirements), "
    "submission deadlines, sealed envelopes, number of copies, response language, and validity periods as "
    "'Submission rules'. These items must not be scored as company capabilities. If a non-obligation needs to "
    "be returned for context, label its category 'Information' and mandatory=false.\n"
    'Return a JSON array of objects: {{"text": "<one clear sentence>", "category": one of '
    f"{json.dumps(CATEGORIES)}, "
    '"mandatory": true or false}}.\n'
    "Ignore boilerplate, page headers and table-of-contents lines. If there are no obligations return [].\n\nEXCERPT:\n{excerpt}"
)
SYSTEM_META = "You are a bid manager who summarises tender documents accurately."
META_PROMPT = (
    "Read the start of this RFP and return JSON: "
    '{"summary": "<3-4 sentence plain-English summary of what is being procured>", '
    '"issuer": "<organisation issuing the RFP or empty string>", '
    '"deadline": "<proposal submission deadline as YYYY-MM-DD, or null if not stated>"}\n\nRFP TEXT:\n'
)

REQ_RE = re.compile(
    r"\b(shall|must|should|required(?:\s+to)?|need(?:s)?\s+to|will\s+(?:provide|deliver|maintain|include|meet)|"
    r"minimum(?:\s+of)?|at\s+least)\b|^\s*(?:submit|provide|include|ensure|maintain|deliver|demonstrate|"
    r"attach|complete|certify|respond|comply)\b",
    re.I,
)
MAND_RE = re.compile(r"\b(shall|must|required|mandatory|minimum|at least|need(?:s)? to)\b", re.I)
CATEGORY_RULES = [
    (
        "Submission rules",
        r"\b(?:page limits?|not exceed\s+\d+\s+pages?|no more than\s+\d+\s+pages?|"
        r"document format|response format|file format|price format|pricing format|"
        r"\b(?:pdf|docx|word|excel)\b|currency|aud\b|usd\b|gbp\b|"
        r"excluding gst|including gst|gst\b|sealed envelopes?|number of copies|"
        r"\d+\s+copies|response language|language of the response|validity period|valid for\s+\d+\s+days?|"
        r"submission deadline|submission date|closing date|deadline|submit(?:ted)? by|due by|due date)\b",
    ),
    (
        "Submission",
        r"\bsubmit\b|\bsubmission\b|\bdeadline\b|\bformat\b|\bcopies\b|\benvelope\b|\bportal\b|"
        r"page limit|proposal must",
    ),
    ("Staffing", r"\b(?:staffing|personnel|project managers?|account managers?|technical leads?|key staff)\b"),
    ("SLA and support", r"\b(?:sla|service levels?|response times?|help desk|helpdesk|(?:p[1-4]|priority [1-4]) response|24/7 support)\b"),
    ("Security", r"\b(?:security|encryption|access control|penetration testing|authentication)\b"),
    ("Delivery and timeline", r"\b(?:delivery timeline|milestones?|handover|implementation schedule|delivery dates?)\b"),
    ("Reporting", r"\b(?:reports?|reporting|reporting cadence)\b"),
    ("Pricing", r"\b(?:price|prices|pricing|rate card)\b"),
    ("Commercial", r"price|pricing|cost|fee|payment|invoice|budget|currency|tax"),
    ("Legal", r"liabilit|indemn|contract|terms|law|insurance|penalt|confidential"),
    ("Compliance", r"iso|certif|standard|complian|audit|regulat|gdpr|security"),
    ("Technical", r"system|software|hardware|api|integrat|platform|data|network|technical|performance|support|implement|develop|deliver"),
]


def _category(text):
    for name, pattern in CATEGORY_RULES:
        if re.search(pattern, text, re.I):
            return name
    return "Other"


def _sentences(text):
    paragraphs = []
    lines = []
    for raw in text.replace("\r", "").splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        if not line:
            if lines:
                paragraphs.append(" ".join(lines))
                lines = []
            continue
        if re.fullmatch(r"(?:page\s+)?\d+(?:\s+of\s+\d+)?", line, re.I):
            continue
        if (
            len(line) <= 80
            and (len(line.split()) >= 3 or re.fullmatch(r"(?:\d+(?:\.\d+)*[.)]?\s+)?(?:scope|requirements|deliverables|overview|background)", line, re.I))
            and re.match(r"^(?:\d+(?:\.\d+)*[.)]?\s+)?[A-Z][\w &/,()-]{2,}$", line)
            and not re.search(r"\b(?:shall|must|should|required|minimum)\b", line, re.I)
        ):
            if lines:
                paragraphs.append(" ".join(lines))
                lines = []
            paragraphs.append(line)
            continue
        if lines and re.search(r"[.!?;:]$", lines[-1]):
            paragraphs.append(" ".join(lines))
            lines = []
        lines.append(line)
    if lines:
        paragraphs.append(" ".join(lines))
    parts = [sentence for paragraph in paragraphs for sentence in re.split(r"(?<=[.!?])\s+", paragraph)]
    return [re.sub(r"\s+", " ", p).strip() for p in parts if 25 <= len(p.strip()) <= 500]


def _heuristic(excerpt):
    return [
        {"text": s, "category": _category(s), "mandatory": bool(MAND_RE.search(s))}
        for s in _sentences(excerpt)
        if REQ_RE.search(s)
    ]


def _clean_llm(data):
    if isinstance(data, dict):
        data = data.get("requirements")
    if not isinstance(data, list):
        return None
    out = []
    for item in data:
        if isinstance(item, dict) and isinstance(item.get("text"), str) and len(item["text"].strip()) > 10:
            text = re.sub(r"\s+", " ", item["text"]).strip()
            text = re.sub(
                r"^(?:(?:\d+(?:\.\d+)*[.)]?)\s+)?(?:Scope|Requirements|Deliverables|Overview)\s*[:–-]?\s+(?=(?:The |A )?(?:supplier|bidder|contractor|vendor)\b)",
                "",
                text,
                flags=re.I,
            )
            if len(text) <= 80 and not REQ_RE.search(text) and not re.search(r"[.!?]", text):
                continue
            category = "Submission rules" if _category(text) == "Submission rules" else (
                item.get("category") if item.get("category") in CATEGORIES else "Other"
            )
            if not REQ_RE.search(text):
                category = "Information"
            out.append(
                {
                    "text": text[:600],
                    "category": category,
                    "mandatory": category != "Information" and bool(item.get("mandatory", True)),
                }
            )
    return out


def _windows(text, size=8000, overlap=400):
    out, pos = [], 0
    while pos < len(text):
        out.append(text[pos : pos + size])
        pos += size - overlap
    return out


def extract_requirements(text, progress=None):
    windows = _windows(text)[:MAX_WINDOWS]
    found = []
    for i, window in enumerate(windows, 1):
        if progress:
            progress(f"Extracting requirements ({i}/{len(windows)})")
        items = None
        if llm.enabled():
            items = _clean_llm(llm.ask_json(SYSTEM_REQ, REQ_PROMPT.format(excerpt=window)))
        found.extend(items if items is not None else _heuristic(window))
    seen, unique = set(), []
    for req in found:
        key = re.sub(r"\W+", " ", req["text"].lower()).strip()[:120]
        if key and key not in seen:
            seen.add(key)
            unique.append(req)
    return unique[:MAX_REQUIREMENTS]


def guess_deadline(text):
    from dateutil import parser as date_parser

    pattern = re.compile(
        r"(deadline|due date|closing date|submission date|submit(?:ted)? (?:by|before|no later than)|closes? on)[^\n]{0,80}",
        re.I,
    )
    this_year = timezone.localdate().year
    for match in pattern.finditer(text):
        try:
            found = date_parser.parse(match.group(0), fuzzy=True).date()
        except (ValueError, OverflowError):
            continue
        if this_year <= found.year <= this_year + 3:
            return found
    return None


def analyze_rfp(text):
    summary, issuer, deadline = "", "", None
    data = llm.ask_json(SYSTEM_META, META_PROMPT + text[:12000]) if llm.enabled() else None
    if isinstance(data, dict):
        summary = str(data.get("summary") or "")[:1500]
        issuer = str(data.get("issuer") or "")[:255]
        try:
            deadline = date.fromisoformat(str(data.get("deadline")))
        except (TypeError, ValueError):
            deadline = None
    if not summary:
        summary = " ".join(_sentences(text)[:3])[:500]
    if not deadline:
        deadline = guess_deadline(text)
    return {"summary": summary, "issuer": issuer, "deadline": deadline}
