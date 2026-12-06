"""Drafts proposal sections grounded in retrieved passages from past proposals / capability docs."""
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
    "Use only facts present in the supplied company evidence. Where evidence is missing, write "
    "'[To be confirmed: ...]' instead of inventing facts."
)


def _top_requirements(reqs, n=20):
    ordered = sorted(reqs, key=lambda r: (not r.mandatory, r.order))
    return ordered[:n]


def _compliance_text(reqs):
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
    names = ", ".join(sorted({h["doc_title"] for h in hits})) or "our capability library"
    key = "\n".join(f"- {r.text[:170]}" for r in _top_requirements(reqs, 6))
    org = rfp.issuer or "the client"
    if title == "Executive Summary":
        return (
            f"{rfp.summary or 'This proposal responds to the tender.'}\n\n"
            f"We are pleased to submit our response to {org}. Our team combines proven delivery experience "
            f"with a clear, low-risk approach tailored to the requirements below.\n\n[To be confirmed: key differentiators and headline results.]"
        )
    if title == "Understanding of Requirements":
        return f"We understand that {org} needs a partner who can meet these key requirements:\n{key}"
    if title == "Technical Approach":
        evidence = "\n".join(f"- {h['content'][:200]}" for h in hits[:3])
        return (
            "Our approach follows four stages: discovery, design, delivery and handover, with quality checks at each stage.\n\n"
            f"Relevant capabilities from {names}:\n{evidence or '- [To be confirmed: relevant capabilities]'}"
        )
    if title.startswith("Relevant Experience"):
        evidence = "\n".join(f"- {h['doc_title']}: {h['content'][:220]}" for h in hits[:4])
        return evidence or "[To be confirmed: add comparable past projects and outcomes.]"
    return (
        "- Phase 1 Mobilisation: [To be confirmed: weeks]\n- Phase 2 Design: [To be confirmed: weeks]\n"
        "- Phase 3 Delivery: [To be confirmed: weeks]\n- Phase 4 Handover and support: [To be confirmed: weeks]"
    )


def write_section(title, instruction, rfp, reqs):
    if title == "Compliance Summary":
        return _compliance_text(reqs)
    query = f"{title} {rfp.summary[:300]} " + " ".join(r.text for r in _top_requirements(reqs, 5))
    hits = retrieve(query, k=3, doc_type="past_proposal")
    seen = {h["content"] for h in hits}
    hits += [h for h in retrieve(query, k=3) if h["content"] not in seen]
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
            f"Instruction: {instruction}\nLength: 150-300 words. Use short paragraphs or '- ' bullets. No markdown headings."
        )
        text = llm.ask(SYSTEM, prompt)
        if text:
            return text
    return _fallback(title, rfp, reqs, hits)
