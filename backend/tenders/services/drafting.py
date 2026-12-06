"""Drafts proposal sections grounded in retrieved passages from past proposals / capability docs."""
import re

from . import llm
from .rag import retrieve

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
    "Use only facts present in the supplied company evidence from the capability library. Every number, metric, "
    "past result, experience duration, and proposed commitment must be supported by that evidence. Never copy a "
    "threshold or target from the tender and present it as the company's own figure. If the library states a "
    "different figure, use the library figure and explain that it exceeds the tender requirement when that is "
    "factually supported. Take years of experience only from an explicit library statement; never calculate them. "
    "Where evidence is missing, write '[To be confirmed: ...]' instead of inventing facts or commitments. "
    "Never include square-bracket numbers, evidence indices, or citations anywhere in the proposal text; "
    "the only square-bracket text allowed is a '[To be confirmed: ...]' note."
)

CITATION_OR_NOTE_RE = re.compile(r"\[To be confirmed:[^\]]*\]|\[[^\]\r\n]*\]", re.I)


def remove_citation_markers(text):
    def replace(match):
        return match.group(0) if match.group(0).lower().startswith("[to be confirmed:") else ""

    text = CITATION_OR_NOTE_RE.sub(replace, text)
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
    key = "\n".join(f"- {r.text[:170]}" for r in _top_requirements(reqs, 6))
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


def write_section(title, instruction, rfp, reqs):
    if title == "Compliance Summary":
        return _compliance_text(reqs)
    query = f"{title} {rfp.summary[:300]} " + " ".join(r.text for r in _top_requirements(reqs, 5))
    hits = retrieve(query, k=3, doc_type="past_proposal", workspace_id=rfp.workspace_id)
    seen = {h["content"] for h in hits}
    hits += [
        h for h in retrieve(query, k=3, workspace_id=rfp.workspace_id) if h["content"] not in seen
    ]
    hits = hits[:5]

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
            "Keep client thresholds clearly attributed to the tender, never to the company. Use the company's own "
            "evidence value when it differs; only say it exceeds the requirement when the comparison is supported. "
            "Do not make an unsupported promise. Never include numeric citation markers or square-bracket citations; "
            "only '[To be confirmed: ...]' notes may appear in square brackets. Length: 150-300 words. "
            "Use short paragraphs or '- ' bullets. No markdown headings."
        )
        text = llm.ask(SYSTEM, prompt)
        if text:
            return text
    return _fallback(title, rfp, reqs, hits)
