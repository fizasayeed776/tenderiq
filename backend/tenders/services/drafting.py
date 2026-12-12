"""Drafts and verifies proposal sections against retrieved company evidence."""
import logging
import re

from ..models import Chunk
from . import llm
from .rag import retrieve

log = logging.getLogger(__name__)

SECTIONS = [
    ("Executive Summary", "Open with the client's need and why our company is the right partner. Be specific and confident."),
    ("Understanding of Requirements", "Show we understand the client's goals, constraints and the key mandatory requirements."),
    ("Technical Approach", "Explain how we will deliver: architecture, methodology, tools and quality assurance."),
    ("Relevant Experience & Past Performance", "Summarise comparable past projects and results, using only the evidence provided."),
    ("Compliance Summary", None),  # generated from the checklist, no AI needed
    ("Project Plan & Timeline", "Give phases (mobilise, design, deliver, handover) with durations and the team structure."),
]

SYSTEM = (
    "You are a senior proposal writer. Write persuasive, specific and truthful proposal text in clear professional English. "
    "Use only facts present in the supplied company evidence from the capability library. Never restate or paraphrase "
    "an RFP requirement as a company fact, capability, or commitment; when discussing it, attribute it to the client "
    "or tender. Claims about staffing, locations, named roles, numbers, certifications, response times, pricing, "
    "timelines, and customers are allowed only when directly supported by retrieved company evidence. If evidence "
    "is missing, write '[To be confirmed: <what is needed>]'. Every number, metric, past result, experience duration, "
    "and proposed commitment must be supported by that evidence. Never copy a threshold or target from the tender "
    "and present it as the company's own figure. If the library states a "
    "different figure, use the library figure and explain that it exceeds the tender requirement when that is "
    "factually supported. Take years of experience only from an explicit library statement; never calculate them. "
    "Where evidence is missing, write '[To be confirmed: ...]' instead of inventing facts or commitments. "
    "Never include square-bracket numbers, evidence indices, or citations anywhere in the proposal text; "
    "the only square-bracket text allowed is a '[To be confirmed: ...]' note."
)

CITATION_OR_NOTE_RE = re.compile(r"\[To be confirmed:[^\]]*\]|\[[^\]\r\n]*\]", re.I)
CONFIRMATION_START_RE = re.compile(r"\[To be confirmed:", re.I)
CLAIM_SPLIT_RE = re.compile(r"((?<=[.!?;])[ \t]+|\r?\n(?:[ \t]*\r?\n)*)")
RISKY_CLAIM_RE = re.compile(
    r"\b(?:will|shall|guarantee(?:d|s)?|dedicated|named|certified|certification|based\s+in|"
    r"supports?|offers?|provides?|delivers?|operates?|includes?|maintains?|implements?|"
    r"within\s+\d+(?:\.\d+)?\s+(?:business\s+)?(?:hours?|days?|minutes?)|"
    r"clients?|customers?|(?:account|project)\s+manager|team\s+of|staff(?:ing)?|team|role|"
    r"location|response\s+times?|pricing|prices?|timeline)\b|"
    r"\b\d+(?:[.,]\d+)?%?\b|[$€£]\s?\d",
    re.I,
)
PUFFERY_RE = re.compile(
    r"\b(?:exceptionally\s+well[- ]positioned|well[- ]positioned|trusted\s+partner|"
    r"robust\s+(?:suite|platform|solution)|industry[- ]leading|best[- ]in[- ]class)\b",
    re.I,
)
MARKETING_FILLER_RE = re.compile(
    r"\b(?:robust|proven|fully\s+prepared|exceptionally|world[- ]class|trusted\s+partner|seamless(?:ly)?|advanced|critical\s+transformation)\b",
    re.I,
)
COURTESY_CLAIM_RE = re.compile(
    r"\b(?:welcomes?\s+the\s+opportunity|is\s+pleased\s+to\s+submit|we\s+look\s+forward\s+to)\b",
    re.I,
)
FACT_STOPWORDS = {
    "a", "an", "and", "are", "as", "be", "been", "being", "by", "for", "from", "has",
    "have", "in", "is", "it", "of", "on", "or", "our", "the", "their", "this", "to",
    "we", "will", "with", "shall", "company", "provides", "provide", "delivers", "deliver",
}
NO_EVIDENCE_NOTICE = (
    "No company evidence found for this section. Add documents to the Capability library "
    "or supply the items below."
)


def _fallback_claim_supported(claim, evidence):
    if not evidence:
        return False
    return any(_passage_supports_claim(claim, passage) for passage in evidence)


def _passage_supports_claim(claim, passage):
    claim_lower = " ".join(claim.lower().split())
    evidence_lower = " ".join(passage.lower().split())
    for role in ("project manager", "account manager", "technical lead"):
        if role in claim_lower and role not in evidence_lower:
            return False
    tokens = set(re.findall(r"[a-z0-9]+", claim_lower)) - FACT_STOPWORDS
    evidence_tokens = set(re.findall(r"[a-z0-9]+", evidence_lower))
    numbers = re.findall(r"\b\d+(?:[.,]\d+)?%?\b", claim_lower)
    if any(
        re.search(rf"(?<!\d){re.escape(number)}(?!\d)", evidence_lower) is None
        for number in numbers
    ):
        return False
    for required in ("dedicated", "named", "guarantee", "certified", "certification"):
        if required in claim_lower and required not in evidence_lower:
            return False
    if "based in" in claim_lower:
        location = claim_lower.split("based in", 1)[1]
        location_terms = re.findall(r"[a-z]+", location)
        if not location_terms or not any(term in evidence_tokens for term in location_terms[:3]):
            return False
    return bool(tokens) and len(tokens & evidence_tokens) / len(tokens) >= 0.6


def _is_attributed_requirement(claim, requirements=()):
    if re.search(
        r"\b(?:we|our (?:company|team)|the company)\s+"
        r"(?:will|shall|can|must|provide|provides|deliver|delivers|offer|offers|guarantee(?:s|d)?)\b",
        claim,
        re.I,
    ):
        return False
    if re.search(
        r"\b(?:client|buyer|tender|rfp)\s+(?:requirement|requires|specifies|calls for|asks for|states)\b"
        r"|\b(?:for|under)\s+(?:this\s+)?(?:tender|rfp)\b",
        claim,
        re.I,
    ):
        return True
    if re.search(
        r"^(?:(?:the|this)\s+)?(?:[A-Z][\w&'-]*\s+){0,4}"
        r"(?:hospital|health\s+system|client|buyer|authority|department|agency)\b"
        r".{0,100}\b(?:requires|needs|seeks|wants|is\s+replacing|is\s+looking\s+for)\b",
        claim,
        re.I,
    ):
        return True
    if not requirements or not re.search(r"\b(?:shall|must|should|required|needs? to)\b", claim, re.I):
        return False
    claim_terms = set(re.findall(r"[a-z0-9]+", claim.lower())) - FACT_STOPWORDS
    if not claim_terms:
        return False
    for requirement in requirements:
        requirement_terms = set(re.findall(r"[a-z0-9]+", requirement.lower())) - FACT_STOPWORDS
        if requirement_terms and len(claim_terms & requirement_terms) / len(claim_terms) >= 0.5:
            return True
    return False


def _limit_confirmation_body(body):
    words = []
    dangling = {"to", "and", "or", "with", "of", "the", "a", "an", "supply"}
    for word in body.split():
        if len(words) >= 12:
            break
        candidate = " ".join(words + [word])
        if len(f"[To be confirmed: {candidate}]") > 120:
            break
        words.append(word)
    candidate = " ".join(words).strip(" ,;:.!?")
    while candidate and candidate.rsplit(None, 1)[-1].casefold().strip(".,;:!?") in dangling:
        candidate = candidate.rsplit(None, 1)[0].strip(" ,;:.!?")
    return candidate


def _normalize_confirmation_notes(text):
    cursor = 0
    while True:
        match = CONFIRMATION_START_RE.search(text, cursor)
        if not match:
            return text
        depth = 1
        end = match.end()
        while end < len(text) and text[end] not in "\r\n" and depth:
            if text[end] == "[":
                depth += 1
            elif text[end] == "]":
                depth -= 1
            end += 1
        body_end = end - 1 if depth == 0 else end
        body = re.sub(r"[\[\]]", "", text[match.end():body_end])
        body = re.sub(r"^\s*verify\b\s*", "", body, flags=re.I)
        body = re.sub(r"[\s:;,.]+", " ", body).strip()
        body = _limit_confirmation_body(body)
        if not body:
            text = text[:match.start()] + text[end:]
            cursor = match.start()
            continue
        note = f"[To be confirmed: {body}]"
        text = text[:match.start()] + note + text[end:]
        cursor = match.start() + len(note)


def _unwrap_legacy_verify_markers(text):
    cursor = 0
    while True:
        match = CONFIRMATION_START_RE.search(text, cursor)
        if not match:
            return text
        depth = 1
        end = match.end()
        while end < len(text) and text[end] not in "\r\n" and depth:
            if text[end] == "[":
                depth += 1
            elif text[end] == "]":
                depth -= 1
            end += 1
        body_end = end - 1 if depth == 0 else end
        body = re.sub(r"[\[\]]", "", text[match.end():body_end]).strip()
        legacy = re.match(r"^verify\s+(.+)$", body, re.I)
        if (
            (legacy and len(legacy.group(1).split()) > 12)
            or len(body.split()) > 12
            or re.search(r"[.!?]\s*$", body)
        ):
            claim = legacy.group(1).strip() if legacy else body
            if claim and claim[-1] not in ".!?":
                claim += "."
            text = text[:match.start()] + claim + text[end:]
            cursor = match.start() + len(claim)
        else:
            cursor = end


def _missing_fact_description(claim):
    clean_claim = re.sub(r"[\[\]]", "", claim)
    role = re.search(
        r"\b(?:(?:dedicated|named)\s*,?\s*)*(?:account\s+manager|project\s+manager|"
        r"technical\s+lead|support\s+team|team\s+of\s+\d+)"
        r"(?:\s+(?:based\s+in|located\s+in)\s+[A-Za-z][A-Za-z -]*)?",
        clean_claim,
        re.I,
    )
    if role:
        clean_claim = role.group(0)
    else:
        clean_claim = re.sub(
            r"^\s*(?:(?:our\s+company|the\s+company|clients?|customers?|we|"
            r"the\s+(?:vendor|supplier)|(?:vendor|supplier)|"
            r"[A-Z][\w&'-]*(?:\s+[A-Z][\w&'-]*){0,2})\s+"
            r"(?:will\s+be\s+supported\s+by|(?:(?:will|shall|must|should|can|does|do|"
            r"guarantees?|offers?|provides?|provide|delivers?|deliver|includes?|include|"
            r"maintains?|maintain|is|are|has)\s+)+))",
            "",
            clean_claim,
            flags=re.I,
        )
        clean_claim = re.sub(
            r"^\s*(?:to\s+be|a|an|the|that|for|as|your|exceptionally|well[- ]positioned)\s+",
            "",
            clean_claim,
            flags=re.I,
        )
    clean_claim = re.sub(r"^\s*verify\b\s*", "", clean_claim, flags=re.I)
    clean_claim = re.sub(r"[\[\]:;,.!?]+", " ", clean_claim)
    clean_claim = re.sub(r"\s+", " ", clean_claim).strip()
    description = _limit_confirmation_body(clean_claim)
    original_words = re.sub(r"[\[\]:;,.!?]+", " ", claim)
    original_words = re.sub(r"\s+", " ", original_words).strip()
    if not description:
        return ""
    if (
        description.casefold() == original_words.casefold()
        or original_words.casefold().startswith(description.casefold())
    ):
        return ""
    words = description.split()
    if len(words) > 12 or len(f"[To be confirmed: {description}]") > 120:
        return ""
    if words[-1].casefold().strip(".,;:!?") in {"to", "and", "or", "with", "of", "the", "a", "an", "supply"}:
        return ""
    return description


def _confirmation_note(claim):
    description = _missing_fact_description(claim)
    return f"[To be confirmed: {description}]" if description else ""


def _remove_marketing_filler(text):
    text = re.sub(r"\brobust\s+(?:and\s+)?", "", text, flags=re.I)
    text = re.sub(r"\bfully\s+prepared\s+(?:and\s+)?", "", text, flags=re.I)
    text = MARKETING_FILLER_RE.sub("", text)
    text = re.sub(r"\s{2,}", " ", text)
    text = re.sub(r"\s+([.,;:!?])", r"\1", text)
    return text.strip(" ,;")


def verify_claims(text, evidence, requirements=(), workspace_id=None):
    """Replace unsupported factual/commitment claims and return the replacement count."""
    text = _unwrap_legacy_verify_markers(text)
    parts = CLAIM_SPLIT_RE.split(text.strip())
    claims = parts[::2]
    section_evidence = [item["content"] for item in evidence]
    company_evidence = list(section_evidence)
    requirement_texts = [item.text if hasattr(item, "text") else str(item) for item in requirements]
    candidates = [
        (index, claim)
        for index, claim in enumerate(claims)
        if not re.search(r"\[To be confirmed:", claim, re.I)
        and not _is_attributed_requirement(claim, requirement_texts)
    ]
    if workspace_id is not None:
        for _, claim in candidates:
            if RISKY_CLAIM_RE.search(claim) and not _fallback_claim_supported(claim, company_evidence):
                for hit in retrieve(claim, k=4, workspace_id=workspace_id):
                    if hit["content"] not in company_evidence:
                        company_evidence.append(hit["content"])
    verdicts = {}
    if llm.enabled() and candidates:
        prompt = (
            "Check each numbered proposal claim against ONLY the company evidence. A claim is supported only if "
            "the evidence entails its company facts and commitments. Do not treat an RFP requirement as company "
            "evidence. A statement that only describes the client's need is allowed when it is clearly attributed "
            "to the client/tender and does not promise that the company will meet it. Be conservative. "
            "Return JSON array [{\"id\": integer, \"supported\": boolean}].\n\n"
            "CLAIMS:\n"
            + "\n".join(f"{index}: {claim}" for index, claim in candidates)
            + "\n\nRFP REQUIREMENTS:\n"
            + ("\n".join(f"- {item}" for item in requirement_texts) or "(none)")
            + "\n\nCOMPANY EVIDENCE:\n"
            + ("\n".join(company_evidence) if company_evidence else "(none)")
        )
        try:
            result = llm.ask_json(
                "You are a conservative fact checker. Never infer support from an RFP requirement.", prompt
            )
            if isinstance(result, dict):
                result = result.get("claims") or result.get("results")
            if isinstance(result, list):
                for item in result:
                    if isinstance(item, dict) and isinstance(item.get("supported"), bool):
                        verdicts[int(item["id"])] = item["supported"]
            if set(verdicts) != {index for index, _claim in candidates}:
                log.warning("AI claim verification returned incomplete results; using rule-based verification")
                verdicts.clear()
        except Exception:  # noqa: BLE001
            log.exception("AI claim verification failed; using rule-based verification")

    replaced = 0
    for index, claim in enumerate(claims):
        position = index * 2
        claim = claim.strip()
        if re.search(r"\[To be confirmed:", claim, re.I) or _is_attributed_requirement(claim, requirement_texts):
            continue
        if COURTESY_CLAIM_RE.search(claim):
            parts[position] = ""
            continue
        cleaned_claim = _remove_marketing_filler(claim)
        if not cleaned_claim:
            parts[position] = ""
            continue
        if cleaned_claim != claim:
            replaced += 1
            parts[position] = cleaned_claim
            continue
        if PUFFERY_RE.search(claim):
            parts[position] = ""
            replaced += 1
            continue
        risky = bool(RISKY_CLAIM_RE.search(claim))
        supported = verdicts.get(index)
        if supported is None:
            unsupported = risky and not _fallback_claim_supported(claim, company_evidence)
        else:
            unsupported = not supported
            if unsupported and _fallback_claim_supported(claim, company_evidence):
                unsupported = False
        if unsupported:
            clean_claim = re.sub(r"^[-*]\s*", "", claim).strip()
            note = _confirmation_note(clean_claim)
            parts[position] = note
            if note:
                replaced += 1
    return _normalize_confirmation_notes("".join(parts).strip()), replaced


def remove_citation_markers(text):
    def replace(match):
        return match.group(0) if match.group(0).lower().startswith("[to be confirmed:") else ""

    text = _normalize_confirmation_notes(text)
    text = CITATION_OR_NOTE_RE.sub(replace, text)
    text = _remove_marketing_filler(text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return re.sub(r"\s+([.,;:!?])", r"\1", text)


def _top_requirements(reqs, n=20):
    ordered = sorted((r for r in reqs if r.category != "Information"), key=lambda r: (not r.mandatory, r.order))
    return ordered[:n]


def _compliance_text(reqs):
    reqs = [r for r in reqs if r.category != "Information"]
    scored = [r for r in reqs if r.fit_score is not None]
    strong = sum(1 for r in scored if r.fit_score >= 70)
    partial = sum(1 for r in scored if 40 <= r.fit_score < 70)
    gaps = [r for r in scored if r.fit_score < 40]
    avg = round(sum(r.fit_score for r in scored) / len(scored)) if scored else None
    lines = [
        f"We reviewed {len(reqs)} requirements ({sum(1 for r in reqs if r.mandatory)} mandatory).",
        f"Average fit against our capability library: {avg}/100." if avg is not None else "Fit scoring has not been run yet.",
        f"Strong fit: {strong}  |  Partial fit: {partial}  |  Gaps: {len(gaps)}",
    ]
    if gaps:
        lines.append("")
        lines.append("Items needing attention before submission:")
        lines += [f"- {r.text[:160]} (score {r.fit_score})" for r in gaps[:12]]
    return "\n".join(lines)


def _fallback(title, rfp, reqs, hits):
    key = "\n".join(f"- Client requirement: {r.text[:150]}" for r in _top_requirements(reqs, 6))
    evidence = "\n".join(f"- {h['doc_title']}: {h['content'][:220]}" for h in hits[:4])
    if title == "Executive Summary":
        return f"Relevant company evidence:\n{evidence or '- [To be confirmed: company capabilities and differentiators]'}"
    if title == "Understanding of Requirements":
        return f"Key tender requirements for review (these are client requirements, not company performance figures):\n{key}"
    if title == "Technical Approach":
        return (
            f"Relevant company evidence:\n{evidence or '- [To be confirmed: delivery approach and technical capabilities]'}\n\n"
            "- [To be confirmed: proposed approach, tools, quality checks, and delivery commitments]"
        )
    if title.startswith("Relevant Experience"):
        return evidence or "[To be confirmed: comparable projects, outcomes, and explicitly documented years of experience.]"
    return (
        "- Phase 1 Mobilisation: [To be confirmed: weeks]\n- Phase 2 Design: [To be confirmed: weeks]\n"
        "- Phase 3 Delivery: [To be confirmed: weeks]\n- Phase 4 Handover and support: [To be confirmed: weeks]"
    )


def _no_evidence_section(title):
    items = {
        "Executive Summary": [
            "Company overview, differentiators, and relevant services.",
            "Evidence of outcomes relevant to this tender.",
        ],
        "Understanding of Requirements": [
            "Evidence mapping the tender's key requirements to company capabilities.",
            "Known gaps or constraints that need a response.",
        ],
        "Technical Approach": [
            "Architecture, delivery method, integrations, and security controls.",
            "Testing, support, and operational commitments.",
        ],
        "Relevant Experience & Past Performance": [
            "Comparable projects, customer references, and documented outcomes.",
            "Explicitly documented experience duration, if relevant.",
        ],
        "Project Plan & Timeline": [
            "Delivery phases, durations, staffing, and dependencies.",
            "Handover and support commitments.",
        ],
    }.get(title, ["Company evidence relevant to this section."])
    return f"{NO_EVIDENCE_NOTICE}\n\nItems to supply:\n" + "\n".join(f"- {item}" for item in items)


def _only_confirmation_notes(text):
    remaining = re.sub(r"\[To be confirmed:[^\]]*\]", "", text, flags=re.I)
    remaining = re.sub(r"(?m)^\s*[-*]\s*", "", remaining)
    return not re.search(r"[a-z0-9]", remaining, re.I)


def _restore_supported_project_manager(text, workspace_id):
    marker = re.compile(r"\[To be confirmed:\s*(?:a\s+)?dedicated project manager\]", re.I)
    if not marker.search(text):
        return text

    # Require a positive, general staffing policy from a ready company profile.
    evidence_pattern = r"every[[:space:]]+project[[:space:]]+has[[:space:]]+a[[:space:]]+dedicated[[:space:]]+project[[:space:]]+manager"
    passages = Chunk.objects.filter(
        workspace_id=workspace_id,
        doc__workspace_id=workspace_id,
        doc__status="ready",
        doc__doc_type="capability",
        doc__looks_like_rfp=False,
        content__iregex=evidence_pattern,
    ).values_list("content", flat=True)
    for passage in passages:
        for line in passage.splitlines():
            normalized = " ".join(line.lstrip("-* ").split())
            if re.fullmatch(
                r"Every project has a dedicated project manager(?: and a named technical lead)?(?: for the full contract period)?[.!]?",
                normalized,
                re.I,
            ):
                return marker.sub("Every project has a dedicated project manager.", text)
    return text


def write_section(title, instruction, rfp, reqs):
    if title == "Compliance Summary":
        return _compliance_text(reqs), 0
    query = f"{title} {rfp.summary[:300]} " + " ".join(r.text for r in _top_requirements(reqs, 5))
    hits = retrieve(query, k=3, doc_type="past_proposal", workspace_id=rfp.workspace_id)
    seen = {h["content"] for h in hits}
    hits += [
        h for h in retrieve(query, k=3, workspace_id=rfp.workspace_id) if h["content"] not in seen
    ]
    hits = hits[:5]

    if not hits:
        return _no_evidence_section(title), 0

    if llm.enabled():
        req_text = "\n".join(
            f"- {'[MANDATORY] ' if r.mandatory else ''}{r.text} (fit {r.fit_score if r.fit_score is not None else 'n/a'})"
            for r in _top_requirements(reqs)
        )
        evidence = "\n".join(f"[{i}] ({h['doc_title']}) {h['content']}" for i, h in enumerate(hits, 1)) or "(none)"
        prompt = (
            f"Write the proposal section \"{title}\" for this tender.\n\nTender: {rfp.title}\nIssuer: {rfp.issuer or 'n/a'}\n"
            f"Summary: {rfp.summary}\n\nKey requirements:\n{req_text}\n\nCompany evidence:\n{evidence}\n\n"
            f"Instruction: {instruction}\n"
            "Never restate or paraphrase an RFP requirement as a company fact or commitment. Keep client thresholds "
            "clearly attributed to the tender, never to the company. Claims about staffing, locations, named roles, "
            "numbers, certifications, response times, pricing, timelines, and customers require direct company "
            "evidence; otherwise write '[To be confirmed: <what is needed>]'. Use the company's own "
            "evidence value when it differs; only say it exceeds the requirement when the comparison is supported. "
            "Do not make an unsupported promise. Never include numeric citation markers or square-bracket citations; "
            "only '[To be confirmed: ...]' notes may appear in square brackets. Length: 150-300 words. "
            "Use short paragraphs or '- ' bullets. No markdown headings."
        )
        text = llm.ask(SYSTEM, prompt)
        if text:
            verified, replaced = verify_claims(text, hits, reqs, rfp.workspace_id)
            if not _only_confirmation_notes(verified):
                return _restore_supported_project_manager(verified, rfp.workspace_id), replaced
    fallback = _fallback(title, rfp, reqs, hits)
    verified, replaced = verify_claims(fallback, hits, reqs, rfp.workspace_id)
    if _only_confirmation_notes(verified):
        return _no_evidence_section(title), replaced
    return verified, replaced


def proposal_open_items(sections):
    items = {}
    for section in sections:
        for match in re.finditer(r"\[To be confirmed:\s*([^\]\r\n]+)\]", section.content, re.I):
            item = " ".join(match[1].split())
            if item:
                _, titles = items.setdefault(item.casefold(), (item, []))
                if section.title not in titles:
                    titles.append(section.title)
    return items
