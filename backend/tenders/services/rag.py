"""RAG: chunk -> embed -> pgvector -> retrieve -> score.

Embeddings use a lightweight hashing model (no downloads, works offline). To use a
stronger model later, only replace `embed()` and keep DIM = 384 (or change the
VectorField dimensions and re-index the library).
"""
import hashlib
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request

import numpy as np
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

SCORE_SYSTEM = (
    "You are a bid manager checking whether a company can satisfy tender requirements. "
    "Judge ONLY from the evidence given for each requirement. Never assume capabilities that are not in the evidence."
)


def _tokens(text):
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP and len(w) > 1]
    return words + [f"{a}_{b}" for a, b in zip(words, words[1:])]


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
        progress(f"Indexing {len(chunks)} passages")
    doc.chunks.all().delete()
    embeddings = embed_many(chunks)
    Chunk.objects.bulk_create(
        [Chunk(doc=doc, position=i, content=c, embedding=e) for i, (c, e) in enumerate(zip(chunks, embeddings))]
    )
    return len(chunks)


def retrieve(query, k=4, doc_type=None):
    if not query.strip():
        return []
    if not _api_mode() and not _tokens(query):
        return []
    try:
        query_vec = embed(query)
    except Exception as exc:  # noqa: BLE001
        log.warning("Query embedding failed: %s", exc)
        return []
    qs = Chunk.objects.filter(doc__status="ready").select_related("doc")
    if doc_type:
        qs = qs.filter(doc__doc_type=doc_type)
    qs = qs.annotate(distance=CosineDistance("embedding", query_vec)).order_by("distance")[:k]
    hits = []
    for c in qs:
        sim = 1 - float(c.distance)
        hits.append(
            {
                "doc_id": c.doc_id,
                "doc_title": c.doc.title,
                "doc_type": c.doc.doc_type,
                "similarity": round(sim if sim == sim else 0.0, 3),
                "content": c.content,
            }
        )
    return hits


def _sources(hits):
    return [
        {"doc_id": h["doc_id"], "doc": h["doc_title"], "similarity": h["similarity"], "snippet": h["content"][:240]}
        for h in hits
    ]


def score_requirements(rfp, progress=None):
    reqs = list(rfp.requirements.all())
    if not reqs:
        return
    library_ready = Chunk.objects.filter(doc__status="ready").exists()
    evidence = {}
    for r in reqs:
        hits = retrieve(r.text, k=6) if library_ready else []
        evidence[r.id] = hits
        r.matched_sources = _sources(hits)
        if not library_ready:
            r.fit_score = None
            r.fit_reason = "Capability library is empty. Upload company documents in the Library, then re-score."
        elif not hits:
            r.fit_score = 0
            r.fit_reason = "No related passage found in the capability library."
        else:
            top = hits[0]
            sim = top["similarity"]
            if _api_mode():
                r.fit_score = int(max(0, min(95, round((sim - 0.45) / 0.4 * 100))))
            else:
                r.fit_score = int(max(0, min(95, round(sim * 200))))
            r.fit_reason = f"Closest match: “{top['doc_title']}” (similarity {top['similarity']:.2f})."

    if llm.enabled() and library_ready:
        batch_size = 6
        for start in range(0, len(reqs), batch_size):
            batch = reqs[start : start + batch_size]
            if progress:
                progress(f"AI scoring requirements {start + 1}-{start + len(batch)} of {len(reqs)}")
            blocks = []
            for r in batch:
                ev = "\n".join(
                    f"  [{i}] ({h['doc_title']}) {h['content'][:700]}" for i, h in enumerate(evidence[r.id], 1)
                ) or "  (no evidence found)"
                blocks.append(f"### id={r.id}\nRequirement: {r.text}\nEvidence:\n{ev}")
            prompt = (
                "Score how well the company meets each requirement.\n"
                "Scale: 90-100 fully proven with specific evidence; 60-89 mostly met; 30-59 partly met; 0-29 no real evidence.\n"
                'Return a JSON array: [{"id": <int>, "score": <0-100>, "reason": "<plain English only, no square brackets, evidence numbers or citations such as [1] or [1(4)]; at most 25 words>"}]\n\n'
                + "\n\n".join(blocks)
            )
            data = llm.ask_json(SCORE_SYSTEM, prompt)
            if isinstance(data, dict):
                data = data.get("scores") or data.get("results")
            by_id = {r.id: r for r in batch}
            for item in data if isinstance(data, list) else []:
                try:
                    target = by_id.get(int(item["id"]))
                    if target:
                        target.fit_score = max(0, min(100, int(item["score"])))
                        target.fit_reason = str(item.get("reason", ""))[:400] or target.fit_reason
                except (KeyError, TypeError, ValueError):
                    continue
    Requirement.objects.bulk_update(reqs, ["fit_score", "fit_reason", "matched_sources"])
