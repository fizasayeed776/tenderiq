"""RAG: chunk -> embed -> pgvector -> retrieve -> score."""
import hashlib
import json
import logging
import os
import re
import time
import unicodedata
import urllib.error
import urllib.request

import numpy as np
from django.conf import settings
from pgvector.django import CosineDistance

from ..models import CapabilityDoc, Chunk, Requirement
from . import llm
from .documents import chunk_text, extract_text

log = logging.getLogger(__name__)

DIM = 384
STOP = set(
    "a an and are as at be by for from has have in is it its of on or that the this to was were will with "
    "shall must should may can our your their any all each per not no".split()
)
LEXICAL_STOP = STOP | {
    "bidder", "bidders", "buyer", "buyers", "client", "clients", "company", "companies", "proposal",
    "proposals", "provide", "provides", "provided", "providing", "requirement", "requirements",
    "required", "supplier", "suppliers", "tender", "tenders", "proposed",
}

SCORE_SYSTEM = (
    "You are a bid manager checking whether a company can satisfy tender requirements. "
    "Judge ONLY from the evidence given for each requirement. Never assume capabilities that are not in the evidence."
)


def _tokens(text):
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP and len(w) > 1]
    return words + [f"{a}_{b}" for a, b in zip(words, words[1:])]


def _lexical_similarity(query, passage):
    def terms(text):
        normalized = set()
        for word in re.findall(r"[a-z0-9]+", text.lower()):
            if word in LEXICAL_STOP:
                continue
            if len(word) > 3 and word.endswith("ies"):
                word = word[:-3] + "y"
            elif len(word) > 3 and word.endswith("s"):
                word = word[:-1]
            normalized.add(word)
        return normalized

    query_terms = terms(query)
    if not query_terms:
        return 0.0
    passage_terms = terms(passage)
    return len(query_terms & passage_terms) / len(query_terms)


def _api_mode():
    return (
        os.getenv("EMBEDDING_BACKEND", "hash").lower() == "api"
        and bool(os.getenv("OPENAI_API_KEY"))
        and bool(os.getenv("OPENAI_BASE_URL"))
    )


def _hash_embed(text):
    vec = np.zeros(DIM, dtype=np.float32)
    for tok in _tokens(text):
        h = int(hashlib.md5(tok.encode()).hexdigest(), 16)
        vec[h % DIM] += 1.0 if (h >> 20) & 1 else -1.0
    norm = float(np.linalg.norm(vec))
    if norm == 0:
        vec[0] = 1.0
        return vec.tolist()
    return (vec / norm).tolist()


def _api_embed_many(texts):
    url = os.environ["OPENAI_BASE_URL"].rstrip("/") + "/embeddings"
    model = os.getenv("EMBEDDING_MODEL", "gemini-embedding-001")
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]}
    out = []
    for start in range(0, len(texts), 50):
        batch = [t[:6000] for t in texts[start : start + 50]]
        body = json.dumps({"model": model, "input": batch}).encode()
        data = None
        for attempt, pause in enumerate((0, 5, 15), start=1):
            if pause:
                time.sleep(pause)
            try:
                data = json.load(urllib.request.urlopen(urllib.request.Request(url, body, headers), timeout=60))
                break
            except urllib.error.HTTPError as exc:
                if exc.code in (429, 500, 503) and attempt < 3:
                    continue
                raise RuntimeError(f"Embedding API error {exc.code}: {exc.read().decode()[:200]}")
            except Exception:  # noqa: BLE001
                if attempt < 3:
                    continue
                raise
        for row in data["data"]:
            vec = np.array(row["embedding"][:DIM], dtype=np.float32)  # keep first 384 dims, then normalise
            norm = float(np.linalg.norm(vec))
            out.append((vec / norm if norm else vec).tolist())
    return out


def embed_many(texts):
    if _api_mode():
        return _api_embed_many(texts)
    return [_hash_embed(t) for t in texts]


def embed(text):
    return embed_many([text])[0]


def index_document(doc, progress=None):
    text, _pages, _ocr = extract_text(doc.file.path, progress)
    chunks = chunk_text(text)
    if not chunks:
        raise ValueError("No readable text found in this document.")
    if progress:
        label = "passage" if len(chunks) == 1 else "passages"
        progress(f"Indexing {len(chunks)} {label}")
    doc.chunks.all().delete()
    embeddings = embed_many(chunks)
    Chunk.objects.bulk_create(
        [
            Chunk(doc=doc, workspace_id=doc.workspace_id, position=i, content=c, embedding=e)
            for i, (c, e) in enumerate(zip(chunks, embeddings))
        ]
    )
    return len(chunks)


def retrieve(query, k=4, doc_type=None, workspace_id=None):
    if not query.strip() or workspace_id is None:
        return []
    if not _api_mode() and not _tokens(query):
        return []
    try:
        query_vec = embed(query)
    except Exception:  # noqa: BLE001
        log.exception("Query embedding failed")
        raise
    qs = Chunk.objects.filter(
        workspace_id=workspace_id,
        doc__workspace_id=workspace_id,
        doc__status="ready",
    ).select_related("doc")
    if doc_type:
        qs = qs.filter(doc__doc_type=doc_type)
    candidate_limit = max(k * 5, 20)
    qs = qs.annotate(distance=CosineDistance("embedding", query_vec)).order_by("distance")[:candidate_limit]
    hits = []
    for c in qs:
        vector_similarity = 1 - float(c.distance)
        lexical_similarity = _lexical_similarity(query, c.content)
        sim = max(vector_similarity, lexical_similarity * 0.9)
        hits.append(
            {
                "doc_id": c.doc_id,
                "doc_title": c.doc.title,
                "doc_type": c.doc.doc_type,
                "similarity": round(sim if sim == sim else 0.0, 3),
                "content": c.content,
                "_raw_similarity": sim if sim == sim else 0.0,
            }
        )
    if not hits:
        return []
    hits.sort(key=lambda hit: hit["_raw_similarity"], reverse=True)
    best = hits[0]["_raw_similarity"]
    minimum = settings.LIBRARY_MIN_SIMILARITY
    relative_minimum = best * settings.LIBRARY_RELATIVE_SIMILARITY if best > 0 else minimum
    return [
        {key: value for key, value in hit.items() if key != "_raw_similarity"}
        for hit in hits
        if hit["_raw_similarity"] >= minimum and hit["_raw_similarity"] >= relative_minimum
    ][:k]


def _sources(hits):
    return [
        {
            "doc_id": h["doc_id"],
            "doc": h["doc_title"],
            "similarity": h["similarity"],
            "snippet": h["content"][:240],
            "content": h["content"],
        }
        for h in hits
    ]


def _normalized_evidence_text(text):
    normalized = []
    offsets = []
    for index, char in enumerate(text):
        if char.isspace() or unicodedata.category(char).startswith("P"):
            continue
        folded = char.casefold()
        normalized.append(folded)
        offsets.extend([index] * len(folded))
    return "".join(normalized), offsets


def _verified_evidence_quote(quote, hits):
    if not isinstance(quote, str) or not quote.strip() or len(quote.split()) > 20:
        return ""
    normalized_quote, _ = _normalized_evidence_text(quote.strip())
    if not normalized_quote:
        return ""
    for hit in hits:
        content = hit.get("content", "")
        normalized_content, offsets = _normalized_evidence_text(content)
        start = normalized_content.find(normalized_quote)
        while start >= 0:
            end = start + len(normalized_quote) - 1
            original_start = offsets[start]
            original_end = offsets[end]
            partial_word = (
                (
                    original_start > 0
                    and content[original_start].isalnum()
                    and content[original_start - 1].isalnum()
                )
                or (
                    original_end + 1 < len(content)
                    and content[original_end].isalnum()
                    and content[original_end + 1].isalnum()
                )
            )
            if not partial_word:
                return content[original_start : original_end + 1]
            start = normalized_content.find(normalized_quote, start + 1)
    return ""


def score_requirements(rfp, progress=None):
    all_reqs = list(rfp.requirements.all())
    reqs = [r for r in all_reqs if r.category not in ("Information", "Submission rules")]
    for r in all_reqs:
        if r.category == "Information":
            r.fit_score = None
            r.fit_is_basic = False
            r.fit_is_unverified = False
            r.fit_reason = "Informational content is not scored."
            r.fit_evidence_quote = ""
            r.matched_sources = []
        elif r.category == "Submission rules":
            r.fit_score = None
            r.fit_is_basic = False
            r.fit_is_unverified = False
            r.fit_reason = "Submission rules are response constraints, not company capabilities."
            r.fit_evidence_quote = ""
            r.matched_sources = []
    if not reqs:
        Requirement.objects.bulk_update(
            all_reqs,
            [
                "fit_score", "fit_is_basic", "fit_is_unverified", "fit_reason",
                "fit_evidence_quote", "matched_sources",
            ],
        )
        return False
    library_ready = Chunk.objects.filter(
        workspace_id=rfp.workspace_id,
        doc__workspace_id=rfp.workspace_id,
        doc__status="ready",
    ).exists()
    evidence = {}
    candidates = {}
    for r in reqs:
        hits = retrieve(r.text, k=6, workspace_id=rfp.workspace_id) if library_ready else []
        evidence[r.id] = hits
        if not library_ready:
            candidates[r.id] = (
                None, False,
                "Capability library is empty. Upload company documents in the Library, then re-score.",
                [], "", False,
            )
        elif not hits:
            candidates[r.id] = (
                0,
                not llm.enabled(),
                "No relevant evidence in the capability library",
                [],
                "",
                False,
            )
        else:
            top = hits[0]
            sim = top["similarity"]
            if _api_mode():
                score = int(max(0, min(95, round((sim - 0.45) / 0.4 * 100))))
            else:
                score = int(max(0, min(95, round(sim * 200))))
            candidates[r.id] = (
                score,
                not llm.enabled(),
                f"Closest match: “{top['doc_title']}” (similarity {top['similarity']:.2f}).",
                _sources(hits),
                "",
                False,
            )

    basic = not llm.enabled()
    scoreable_reqs = [r for r in reqs if evidence[r.id]]
    if llm.enabled() and library_ready and scoreable_reqs:
        batch_size = 6
        ai_candidates = {}
        try:
            for start in range(0, len(scoreable_reqs), batch_size):
                batch = scoreable_reqs[start : start + batch_size]
                if progress:
                    progress(
                        f"AI scoring requirements {start + 1}-{start + len(batch)} of {len(scoreable_reqs)}"
                    )
                blocks = []
                for r in batch:
                    ev = "\n".join(
                        f"  [{i}] ({h['doc_title']}) {h['content']}" for i, h in enumerate(evidence[r.id], 1)
                    ) or "  (no evidence found)"
                    blocks.append(f"### id={r.id}\nRequirement: {r.text}\nEvidence:\n{ev}")
                prompt = (
                    "Score how well the company meets each requirement using ONLY the supplied company evidence. "
                    "If there is no evidence, score 0. Do not infer capabilities.\n"
                    "Scale: 90-100 fully proven with specific evidence; 60-89 mostly met; 30-59 partly met; 0-29 no real evidence.\n"
                    "For each result, include evidence_quote: an exact quote of at most 20 words copied from a supplied passage "
                    "that directly supports the score. Do not paraphrase the quote. If no passage supports the requirement, "
                    "use an empty evidence_quote and score 0.\n"
                    'Return a JSON array: [{"id": <int>, "score": <0-100>, "reason": "<plain English only, no square brackets, evidence numbers or citations such as [1] or [1(4)]; at most 25 words>", "evidence_quote": "<exact passage quote, at most 20 words>"}]\n\n'
                    + "\n\n".join(blocks)
                )
                data = llm.ask_json(SCORE_SYSTEM, prompt)
                if isinstance(data, dict):
                    data = data.get("scores") or data.get("results")
                by_id = {r.id: r for r in batch}
                batch_results = {}
                for item in data if isinstance(data, list) else []:
                    try:
                        target = by_id.get(int(item["id"]))
                        if target:
                            score = max(0, min(100, int(item["score"])))
                            quote = _verified_evidence_quote(
                                item.get("evidence_quote"), evidence[target.id]
                            )
                            unverified = not quote
                            batch_results[target.id] = (
                                min(40, score) if unverified else score,
                                False,
                                (
                                    "No supporting statement found in the capability library"
                                    if unverified
                                    else str(item.get("reason", ""))[:400] or candidates[target.id][2]
                                ),
                                candidates[target.id][3],
                                quote,
                                unverified,
                            )
                    except (KeyError, TypeError, ValueError):
                        continue
                if len(batch_results) != len(batch):
                    raise ValueError("AI scoring did not return a complete result.")
                ai_candidates.update(batch_results)
            candidates.update(ai_candidates)
        except Exception:  # noqa: BLE001
            log.exception("AI scoring failed; preserving existing scores")
            raise

    for r in reqs:
        score, basic_score, reason, sources, quote, unverified = candidates[r.id]
        if evidence[r.id] and not llm.enabled():
            score = min(40, score)
            reason = "No supporting statement found in the capability library"
            unverified = True
        r.fit_score = score
        r.fit_is_basic = basic_score
        r.fit_reason = reason
        r.matched_sources = sources
        r.fit_evidence_quote = quote
        r.fit_is_unverified = unverified
    Requirement.objects.bulk_update(
        all_reqs,
        [
            "fit_score", "fit_is_basic", "fit_is_unverified", "fit_reason",
            "fit_evidence_quote", "matched_sources",
        ],
    )
    return basic and library_ready
