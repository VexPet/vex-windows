"""Local intelligence helpers for Vex: retrieval, facts, patterns, decisions.

Pure Python, no heavy deps. State lives in the DPAPI-backed vex_memory store.
Personality stays a voice (snark 0.55-0.65, affection 1.0); this module is
the memory, context and decision layer. Never refuses work for character
or 'storage' reasons — overflow is consolidated, not rejected.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9'_-]{1,}", re.I)
WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9'_-]*")
FACT_CAP = 220
GOAL_CAP = 40
SUMMARY_CHARS = 900
CHAT_STORE = 40
RECENT_TURNS = 16
TOP_K = 6

STOP = {
    "the", "and", "for", "that", "with", "this", "from", "your", "you", "are",
    "was", "were", "have", "has", "had", "not", "but", "its", "it's", "his",
    "her", "their", "them", "then", "than", "into", "onto", "about", "just",
    "like", "will", "would", "could", "should", "want", "wants", "vex", "i",
    "me", "my", "we", "our", "a", "an", "of", "to", "in", "on", "at", "as",
    "or", "be", "is", "it", "do", "did", "if", "so", "too", "very", "also",
}

DIRECTIVE_HINTS = (
    "development batch", "i want vex", "i don't want a system",
    "i do not want a system", "personality is your voice",
    "memory is your continuity", "intelligence is your purpose",
    "proceed with", "additional directive", "operating layers",
    "become genuinely better", "retaining useful knowledge",
    "recognising patterns", "recognizing patterns", "making sound decisions",
)

FACT_LINE = re.compile(
    r"(?i)\b(?:i(?:'m| am|'ve| have)?|my|please remember|remember (?:that )?|"
    r"i (?:usually|prefer|like|love|hate|need|want|don't like|do not like|"
    r"always|never|work|live|drink|eat|sleep|wake))\b"
)


# ---------------------------------------------------------------------------
# Tokenise / BM25 + TF-IDF retrieval
# ---------------------------------------------------------------------------

def tokenize(text: str) -> list[str]:
    return [t.lower() for t in TOKEN_RE.findall(text or "") if t.lower() not in STOP]


def _word_bounds(text: str) -> list[str]:
    return [w.lower() for w in WORD_RE.findall(text or "")]


def care_keywords_hit(text: str) -> bool:
    """True only on whole-word care terms, never substrings like 'feedback'/'creating'."""
    words = set(_word_bounds(text))
    return bool(words & {"food", "feed", "feeds", "feeding", "hungry", "hunger",
                         "eat", "eats", "eating", "eaten", "nutrient", "snack",
                         "snacks", "meal", "meals"})


def is_development_directive(text: str) -> bool:
    low = (text or "").strip().lower()
    if not low:
        return False
    if any(h in low for h in DIRECTIVE_HINTS):
        return True
    if len(low) > 180 and any(w in low for w in ("directive", "development", "intelligence", "purpose")):
        return True
    return False


def bm25_rank(query: str, documents: list[dict[str, Any]], k: int = TOP_K,
              k1: float = 1.5, b: float = 0.75) -> list[dict[str, Any]]:
    """Okapi BM25 over a list of {text, ...} dicts. Returns the top-k with a _score."""
    q = tokenize(query)
    if not documents:
        return []
    tokenized = [tokenize(str(d.get("text") or d.get("summary") or d.get("label") or "")) for d in documents]
    n = len(documents)
    avgdl = sum(len(toks) for toks in tokenized) / max(1, n)
    df: dict[str, int] = defaultdict(int)
    for toks in tokenized:
        for w in set(toks):
            df[w] += 1
    scored: list[tuple[float, dict[str, Any]]] = []
    for doc, toks in zip(documents, tokenized):
        if not toks:
            scored.append((0.0, doc))
            continue
        tf: dict[str, int] = defaultdict(int)
        for w in toks:
            tf[w] += 1
        dl = len(toks)
        score = 0.0
        for w in q:
            freq = tf.get(w, 0)
            if not freq:
                continue
            idf = math.log(1.0 + (n - df[w] + 0.5) / (df[w] + 0.5))
            score += idf * (freq * (k1 + 1.0)) / (freq + k1 * (1.0 - b + b * dl / (avgdl or 1.0)))
        scored.append((score, doc))
    scored.sort(key=lambda p: p[0], reverse=True)
    out = []
    for score, doc in scored[: max(1, k)]:
        if score <= 0 and q:
            continue
        row = dict(doc)
        row["_score"] = round(score, 4)
        out.append(row)
    return out


def tfidf_rank(query: str, documents: list[dict[str, Any]], k: int = TOP_K) -> list[dict[str, Any]]:
    """Tiny TF-IDF cosine, used as a blend partner for BM25."""
    q = tokenize(query)
    if not documents or not q:
        return []
    docs_tok = [tokenize(str(d.get("text") or d.get("summary") or d.get("label") or "")) for d in documents]
    n = len(documents)
    df: dict[str, int] = defaultdict(int)
    for toks in docs_tok:
        for w in set(toks):
            df[w] += 1

    def vec(toks: list[str]) -> dict[str, float]:
        tf: dict[str, int] = defaultdict(int)
        for w in toks:
            tf[w] += 1
        out: dict[str, float] = {}
        length = len(toks) or 1
        for w, c in tf.items():
            idf = math.log((n + 1) / (1 + df.get(w, 0))) + 1.0
            out[w] = (c / length) * idf
        return out

    qv = vec(q)
    qnorm = math.sqrt(sum(v * v for v in qv.values())) or 1.0
    scored: list[tuple[float, dict[str, Any]]] = []
    for doc, toks in zip(documents, docs_tok):
        dv = vec(toks)
        dnorm = math.sqrt(sum(v * v for v in dv.values())) or 1.0
        dot = sum(qv[w] * dv.get(w, 0.0) for w in qv)
        scored.append((dot / (qnorm * dnorm), doc))
    scored.sort(key=lambda p: p[0], reverse=True)
    out = []
    for score, doc in scored[: max(1, k)]:
        if score <= 0:
            continue
        row = dict(doc)
        row["_score"] = round(score, 4)
        out.append(row)
    return out


def retrieve(query: str, documents: list[dict[str, Any]], k: int = TOP_K) -> list[dict[str, Any]]:
    """Blend BM25 and TF-IDF ranks. Prefer BM25, boost docs that appear in both."""
    if not documents:
        return []
    b_hits = bm25_rank(query, documents, k=max(k * 2, 8))
    t_hits = tfidf_rank(query, documents, k=max(k * 2, 8))
    scores: dict[str, float] = {}
    rows: dict[str, dict[str, Any]] = {}

    def key_for(doc: dict[str, Any]) -> str:
        return str(doc.get("id") or doc.get("hash") or doc.get("text") or id(doc))

    for i, doc in enumerate(b_hits):
        key = key_for(doc)
        rows[key] = doc
        scores[key] = scores.get(key, 0.0) + float(doc.get("_score") or 0) + 0.15 * (len(b_hits) - i)
    for i, doc in enumerate(t_hits):
        key = key_for(doc)
        rows.setdefault(key, doc)
        scores[key] = scores.get(key, 0.0) + 0.7 * float(doc.get("_score") or 0) + 0.10 * (len(t_hits) - i)
    ranked = sorted(scores.items(), key=lambda p: p[1], reverse=True)
    out = []
    for key, score in ranked[:k]:
        if score <= 0:
            continue
        row = dict(rows[key])
        row["_score"] = round(score, 4)
        out.append(row)
    return out


# ---------------------------------------------------------------------------
# Store helpers
# ---------------------------------------------------------------------------

def _store(store: Any | None = None) -> Any:
    if store is not None:
        return store
    import vex_memory
    return vex_memory.get_store()


def _doc(name: str, default: Any, store: Any | None = None) -> Any:
    st = _store(store)
    try:
        raw = st.get_kv(name)
    except Exception:
        raw = None
    return raw if raw is not None else default


def _save_doc(name: str, payload: Any, store: Any | None = None) -> None:
    st = _store(store)
    st.set_kv(name, payload)


def load_facts(store: Any | None = None) -> list[dict[str, Any]]:
    raw = _doc("facts", {"facts": []}, store)
    rows = raw.get("facts") if isinstance(raw, dict) else raw
    return [r for r in (rows or []) if isinstance(r, dict) and (r.get("text") or "").strip()]


def save_facts(rows: list[dict[str, Any]], store: Any | None = None) -> None:
    _save_doc("facts", {"facts": rows, "updated_at": time.time()}, store)


def load_goals(store: Any | None = None) -> list[dict[str, Any]]:
    raw = _doc("goals", {"goals": []}, store)
    rows = raw.get("goals") if isinstance(raw, dict) else raw
    return [g for g in (rows or []) if isinstance(g, dict) and (g.get("text") or "").strip()]


def save_goals(rows: list[dict[str, Any]], store: Any | None = None) -> None:
    _save_doc("goals", {"goals": rows, "updated_at": time.time()}, store)


def load_summary(store: Any | None = None) -> str:
    raw = _doc("convo_summary", {}, store)
    if isinstance(raw, dict):
        return str(raw.get("text") or "")
    return str(raw or "")


def save_summary(text: str, store: Any | None = None) -> None:
    _save_doc("convo_summary", {"text": (text or "")[:SUMMARY_CHARS], "updated_at": time.time()}, store)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _hash_text(text: str) -> str:
    return hashlib.sha1(_norm(text).encode("utf-8")).hexdigest()[:16]


def upsert_fact(text: str, kind: str = "fact", topic: str = "",
                confidence: float = 0.55, source: str = "heuristic",
                store: Any | None = None) -> dict[str, Any]:
    text = re.sub(r"\s+", " ", (text or "").strip())[:400]
    if not text:
        return {}
    kind = (kind or "fact").lower()
    if kind not in ("fact", "preference", "task", "goal"):
        kind = "fact"
    confidence = max(0.05, min(1.0, float(confidence)))
    rows = load_facts(store)
    digest = _hash_text(text)
    tokens = set(tokenize(text))
    now = time.time()
    for row in rows:
        if row.get("hash") == digest or _norm(row.get("text") or "") == _norm(text):
            row["usage"] = int(row.get("usage") or 1) + 1
            row["confidence"] = min(1.0, float(row.get("confidence") or 0.4) + 0.08)
            row["updated_at"] = now
            row["kind"] = kind or row.get("kind")
            if topic:
                row["topic"] = topic
            save_facts(rows, store)
            return row
        other = set(tokenize(row.get("text") or ""))
        if tokens and other and len(tokens & other) / max(1, len(tokens | other)) >= 0.72:
            # Dedupe near-duplicates by keeping the richer sentence.
            if len(text) > len(row.get("text") or ""):
                row["text"] = text
            row["usage"] = int(row.get("usage") or 1) + 1
            row["confidence"] = min(1.0, max(float(row.get("confidence") or 0.4), confidence))
            row["updated_at"] = now
            save_facts(rows, store)
            return row
    row = {
        "id": digest,
        "hash": digest,
        "text": text,
        "kind": kind,
        "topic": (topic or _guess_topic(text))[:40],
        "confidence": confidence,
        "usage": 1,
        "source": source,
        "created_at": now,
        "updated_at": now,
    }
    rows.append(row)
    if len(rows) > FACT_CAP:
        rows = consolidate_facts(rows)
    save_facts(rows, store)
    return row


def _guess_topic(text: str) -> str:
    toks = tokenize(text)
    return toks[0] if toks else "general"


def fact_score(row: dict[str, Any], now: float | None = None) -> float:
    now = time.time() if now is None else now
    conf = float(row.get("confidence") or 0.4)
    usage = math.log1p(float(row.get("usage") or 1.0))
    age_days = max(0.0, (now - float(row.get("updated_at") or row.get("created_at") or now)) / 86400.0)
    recency = 1.0 / (1.0 + age_days / 14.0)
    kind_boost = 1.15 if row.get("kind") in ("preference", "goal") else 1.0
    return conf * (0.55 + 0.25 * recency + 0.20 * min(usage, 3.0)) * kind_boost


def consolidate_facts(rows: list[dict[str, Any]] | None = None,
                      store: Any | None = None) -> list[dict[str, Any]]:
    """Merge near-duplicates and prune the lowest-value facts. Never refuses new knowledge."""
    rows = list(rows if rows is not None else load_facts(store))
    now = time.time()
    kept: list[dict[str, Any]] = []
    for row in sorted(rows, key=lambda r: fact_score(r, now), reverse=True):
        tokens = set(tokenize(row.get("text") or ""))
        merged = False
        for other in kept:
            ot = set(tokenize(other.get("text") or ""))
            if not tokens or not ot:
                continue
            if len(tokens & ot) / max(1, len(tokens | ot)) >= 0.65:
                if len(row.get("text") or "") > len(other.get("text") or ""):
                    other["text"] = row["text"]
                other["usage"] = int(other.get("usage") or 1) + int(row.get("usage") or 1)
                other["confidence"] = min(1.0, max(float(other.get("confidence") or 0),
                                                  float(row.get("confidence") or 0)) + 0.05)
                other["updated_at"] = max(float(other.get("updated_at") or 0),
                                          float(row.get("updated_at") or 0))
                merged = True
                break
        if not merged:
            kept.append(dict(row))
    if len(kept) > FACT_CAP:
        kept.sort(key=lambda r: fact_score(r, now), reverse=True)
        # Always keep goals/preferences a little longer.
        protected = [r for r in kept if r.get("kind") in ("goal", "preference")][:GOAL_CAP]
        rest = [r for r in kept if r not in protected]
        room = max(0, FACT_CAP - len(protected))
        kept = protected + rest[:room]
    save_facts(kept, store)
    return kept


# ---------------------------------------------------------------------------
# Goals / directives and fact extraction
# ---------------------------------------------------------------------------

def store_goals_from_text(text: str, store: Any | None = None) -> list[dict[str, Any]]:
    """Pull standing goals/preferences from a development-style directive."""
    text = re.sub(r"\s+", " ", (text or "").strip())
    if not text:
        return []
    bits: list[tuple[str, str]] = []
    # Split on sentence punctuation but keep short purpose statements together.
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", text) if p.strip()]
    if len(parts) <= 1 and len(text) > 80:
        parts = [text]
    for part in parts:
        low = part.lower()
        if any(h in low for h in DIRECTIVE_HINTS) or low.startswith("i want") or "purpose" in low or "proceed" in low:
            kind = "goal"
        elif any(w in low for w in ("prefer", "don't want", "do not want", "personality is")):
            kind = "preference"
        else:
            if not is_development_directive(text):
                continue
            kind = "goal"
        bits.append((kind, part[:320]))
    if not bits and is_development_directive(text):
        bits.append(("goal", text[:320]))
    saved = []
    goals = load_goals(store)
    now = time.time()
    for kind, sentence in bits:
        digest = _hash_text(sentence)
        existing = next((g for g in goals if g.get("hash") == digest or _norm(g.get("text") or "") == _norm(sentence)), None)
        if existing:
            existing["updated_at"] = now
            existing["status"] = existing.get("status") or "active"
            saved.append(existing)
            continue
        row = {
            "id": digest,
            "hash": digest,
            "text": sentence,
            "kind": kind,
            "status": "active",
            "created_at": now,
            "updated_at": now,
        }
        goals.append(row)
        saved.append(row)
        upsert_fact(sentence, kind=kind, confidence=0.8, source="directive", store=store)
    if len(goals) > GOAL_CAP:
        goals = [g for g in goals if g.get("status") == "active"][-GOAL_CAP:]
    save_goals(goals, store)
    return saved


def extract_facts_heuristic(user_text: str, assistant_text: str = "") -> list[dict[str, Any]]:
    """Offline fact/preference/task extractor. Conservative: only clear first-person claims."""
    found: list[dict[str, Any]] = []
    text = (user_text or "").strip()
    if not text:
        return found
    sentences = [p.strip() for p in re.split(r"(?<=[.!?])\s+|\n+", text) if p.strip()]
    if len(text) > 40 and text not in sentences:
        sentences.append(text)
    for sent in sentences:
        low = sent.lower().strip()
        if len(low) < 8 or len(low) > 400:
            continue
        # Skip questions and pure commands that aren't claims.
        if low.endswith("?") and not FACT_LINE.search(sent):
            continue
        kind = None
        conf = 0.55
        if re.search(r"(?i)\b(i (?:prefer|like|love|hate|don't like|do not like)|my favourite|my favorite)\b", sent):
            kind, conf = "preference", 0.7
        elif re.search(r"(?i)\b(please remember|remember that|don't forget)\b", sent):
            kind, conf = "fact", 0.7
        elif re.search(r"(?i)\b(remind me|need to|have to|task:|todo:)\b", sent):
            kind, conf = "task", 0.6
        elif re.search(r"(?i)\b(i (?:usually|always|never|work|live|drink|wake|sleep|eat)|i'm |i am |my \w+ is )\b", sent):
            kind, conf = "fact", 0.62
        elif is_development_directive(sent):
            kind, conf = "goal", 0.8
        if kind:
            found.append({"text": sent[:320], "kind": kind, "confidence": conf, "source": "heuristic"})
    # Dedup inside this pass.
    uniq: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in found:
        h = _hash_text(item["text"])
        if h in seen:
            continue
        seen.add(h)
        uniq.append(item)
    return uniq[:8]


def extract_and_store(user_text: str, assistant_text: str = "",
                      store: Any | None = None, source: str = "heuristic") -> int:
    items = extract_facts_heuristic(user_text, assistant_text)
    saved = 0
    if is_development_directive(user_text):
        store_goals_from_text(user_text, store)
        saved += 1
    for item in items:
        if upsert_fact(item["text"], kind=item["kind"], confidence=item["confidence"],
                       source=item.get("source") or source, store=store):
            saved += 1
    return saved


def ingest_brain_facts(facts: list[dict[str, Any]], store: Any | None = None) -> int:
    saved = 0
    for fact in facts[:8]:
        if not isinstance(fact, dict):
            continue
        text = str(fact.get("text") or fact.get("summary") or "").strip()
        if not text:
            continue
        lowered = text.lower()
        if any(w in lowered for w in ("api key", "password", "secret", "token ", "private key")):
            continue
        kind = str(fact.get("kind") or "fact").lower()
        conf = fact.get("confidence")
        try:
            conf_f = float(conf) if conf is not None else 0.75
        except (TypeError, ValueError):
            conf_f = 0.75
        if upsert_fact(text, kind=kind, confidence=conf_f, source="groq",
                       topic=str(fact.get("topic") or fact.get("label") or ""), store=store):
            saved += 1
    return saved


def know_about(query: str, store: Any | None = None) -> list[dict[str, Any]]:
    q = (query or "").strip()
    facts = load_facts(store)
    # Also pull note-like memories from the encrypted table.
    extra: list[dict[str, Any]] = []
    try:
        st = _store(store)
        for row in st.list_memories(limit=200):
            text = (row.get("text") or row.get("summary") or "").strip()
            if not text:
                continue
            extra.append({
                "id": f"mem-{row.get('id')}",
                "text": text,
                "kind": row.get("kind") or "note",
                "confidence": float(row.get("salience") or 0.5),
                "usage": int(row.get("mentions") or 1),
                "updated_at": float(row.get("updated_at") or row.get("created_at") or 0),
                "source": "memory",
            })
    except Exception:
        pass
    corpus = facts + extra
    if not corpus:
        return []
    if not q:
        return sorted(facts, key=lambda r: fact_score(r), reverse=True)[:8]
    hits = retrieve(q, corpus, k=6)
    now = time.time()
    # Bump usage on stored facts that were used.
    fact_ids = {f.get("id") for f in facts}
    changed = False
    for hit in hits:
        if hit.get("id") in fact_ids:
            for f in facts:
                if f.get("id") == hit.get("id"):
                    f["usage"] = int(f.get("usage") or 1) + 1
                    f["updated_at"] = now
                    changed = True
    if changed:
        save_facts(facts, store)
    return hits


def forget_about(query: str, store: Any | None = None) -> list[dict[str, Any]]:
    q = (query or "").strip()
    if not q:
        return []
    gone: list[dict[str, Any]] = []
    facts = load_facts(store)
    if q.lower() in {"last", "that", "it"}:
        if facts:
            facts.sort(key=lambda r: float(r.get("updated_at") or 0))
            gone.append(facts.pop())
            save_facts(facts, store)
        return gone
    keep = []
    qn = _norm(q)
    qtok = set(tokenize(q))
    for row in facts:
        text = _norm(row.get("text") or "")
        topic = _norm(row.get("topic") or "")
        toks = set(tokenize(row.get("text") or ""))
        overlap = len(qtok & toks) / max(1, len(qtok)) if qtok else 0.0
        if qn and (qn in text or qn == topic or overlap >= 0.6):
            gone.append(row)
        else:
            keep.append(row)
    if gone:
        save_facts(keep, store)
    goals = load_goals(store)
    gkeep = []
    gchanged = False
    for g in goals:
        text = _norm(g.get("text") or "")
        if qn and qn in text:
            gone.append(g)
            gchanged = True
        else:
            gkeep.append(g)
    if gchanged:
        save_goals(gkeep, store)
    return gone


# ---------------------------------------------------------------------------
# Context pack + rolling summary
# ---------------------------------------------------------------------------

def update_summary(user_text: str, assistant_text: str = "", store: Any | None = None) -> str:
    prev = load_summary(store)
    user = re.sub(r"\s+", " ", (user_text or "").strip())[:280]
    asst = re.sub(r"\s+", " ", (assistant_text or "").strip())[:180]
    stamp = datetime.now().astimezone().strftime("%b %d %H:%M")
    bit = f"[{stamp}] You: {user}"
    if asst:
        bit += f" / Vex: {asst}"
    if prev:
        text = (prev.rstrip() + " " + bit).strip()
    else:
        text = bit
    if len(text) > SUMMARY_CHARS:
        text = "…" + text[-(SUMMARY_CHARS - 1):]
    save_summary(text, store)
    return text


def gather_documents(store: Any | None = None, mind: Any | None = None) -> list[dict[str, Any]]:
    docs = list(load_facts(store))
    for g in load_goals(store):
        if g.get("status") != "active":
            continue
        docs.append({
            "id": "goal-" + str(g.get("id") or g.get("hash") or ""),
            "text": g.get("text") or "",
            "kind": "goal",
            "confidence": 0.85,
        })
    try:
        st = _store(store)
        for row in st.list_memories(limit=200):
            text = (row.get("text") or row.get("summary") or "").strip()
            if text:
                docs.append({"id": f"mem-{row.get('id')}", "text": text, "kind": row.get("kind") or "note"})
    except Exception:
        pass
    if mind is not None:
        try:
            for mem in list((mind.data or {}).get("memories") or []):
                text = (mem.get("summary") or mem.get("label") or "").strip()
                if text:
                    docs.append({"id": f"mind-{mem.get('id')}", "text": f"{mem.get('label')}: {text}", "kind": "mind"})
        except Exception:
            pass
    return docs


def context_pack(state: dict[str, Any] | None, mind: Any | None, user_text: str,
                 history: list[dict[str, str]] | None = None,
                 health: dict[str, Any] | None = None,
                 store: Any | None = None) -> str:
    """Compact context for one brain call: summary, last N, top-k memories, stats, goals.

    Clipboard history is never included. Clipboard questions are local commands.
    """
    now = datetime.now().astimezone()
    state = state or {}
    lines = [
        f"TIME: {now.strftime('%A %Y-%m-%d %H:%M')} ({now.tzname() or now.strftime('%z')})",
        (
            f"STATS: hunger={int(float(state.get('hunger') or 0))} "
            f"energy={int(float(state.get('energy') or 0))} "
            f"mood={int(float(state.get('mood') or 0))} "
            f"bond={int(float(state.get('bond') or 0))} "
            f"stage={state.get('stage') or 'kit'} "
            f"sleeping={bool(state.get('sleeping'))}"
        ),
    ]
    if health:
        try:
            import vex_governor
            flat = vex_governor.flatten_health(health)
            bits = []
            for key in ("cpu", "ram", "disk", "battery"):
                val = flat.get(key)
                if val is not None:
                    bits.append(f"{key}={val}")
            if bits:
                lines.append("HEALTH: " + ", ".join(bits))
        except Exception:
            pass
    goals = [g for g in load_goals(store) if g.get("status") == "active"]
    if goals:
        gtxt = " | ".join((g.get("text") or "")[:140] for g in goals[-6:])
        lines.append("ACTIVE GOALS: " + gtxt)
    summary = load_summary(store)
    if summary:
        lines.append("ROLLING SUMMARY: " + summary[:SUMMARY_CHARS])
    try:
        import vex_factstore
        facts = vex_factstore.open_store(store).context_line(user_text or "")
        if facts:
            lines.append(facts)
    except Exception:
        pass
    docs = gather_documents(store, mind)
    hits = retrieve(user_text or "recent", docs, k=TOP_K) if docs else []
    if hits:
        bits = []
        for h in hits:
            bits.append(f"- {(h.get('text') or '')[:160]}")
        lines.append("RELEVANT MEMORY:\n" + "\n".join(bits))
    recent = []
    for m in (history or [])[-RECENT_TURNS:]:
        role = "You" if m.get("role") == "user" else "Vex"
        content = re.sub(r"\s+", " ", str(m.get("content") or "")).strip()[:240]
        if content:
            recent.append(f"{role}: {content}")
    if recent:
        lines.append("RECENT TURNS:\n" + "\n".join(recent))
    try:
        import vex_proposals
        fail = vex_proposals.recent_apply_failure()
        if fail and fail.get("summary"):
            pid = fail.get("id") or ""
            tag = f"#{pid} " if pid else ""
            lines.append(
                "LAST APPLY FAILURE: "
                f"{tag}{fail['summary']}. "
                "You already have this error; do not ask the operator to paste it."
            )
        awaiting = []
        for it in vex_proposals.list_proposals(store, status="approved", include_failed=False):
            if not vex_proposals.is_idea(it):
                continue
            if it.get("implementation_id"):
                continue
            awaiting.append(it)
        if awaiting:
            bits = []
            for it in awaiting[-6:]:
                bits.append(
                    f"- #{it.get('id')}: {(it.get('title') or '')[:80]}. "
                    f"Rationale: {(it.get('rationale') or '')[:200]}."
                    + (f" Note: {(it.get('note') or '')[:120]}." if it.get("note") else "")
                )
            queued = False
            try:
                import vex_budget
                queued = bool(vex_budget.queued_drafts())
            except Exception:
                queued = False
            extra = (
                " Drafting is rate-limited and queued; say you will retry automatically."
                if queued or any("rate-limit" in str(it.get("note") or "").lower()
                                 or "429" in str(it.get("note") or "")
                                 for it in awaiting)
                else ""
            )
            lines.append(
                "APPROVED IDEAS AWAITING IMPLEMENTATION (you already have the title "
                "and rationale; do not ask the operator to describe the feature again."
                + extra + "):\n" + "\n".join(bits)
            )
    except Exception:
        pass
    return "\n".join(lines)


def offline_chat_reply(text: str, state: dict[str, Any] | None = None,
                       store: Any | None = None) -> str:
    """Substantive offline reply. Never uses the 'storage unit' / full-care canned lines."""
    text = (text or "").strip()
    if is_development_directive(text):
        store_goals_from_text(text, store)
        return (
            "Understood. Personality stays my voice — memory is continuity, and getting "
            "actually better at context, patterns and decisions is the work. I've filed "
            "that as a standing goal, not a slogan, and I'll keep consolidating rather than crying full."
        )
    if len(text) > 80:
        extract_and_store(text, store=store)
        hits = know_about(text, store)
        if hits:
            snippet = (hits[0].get("text") or "")[:140]
            return (
                f"Filed. I actually kept the useful parts instead of pretending to — "
                f"closest thread I already had: {snippet}"
            )
        return (
            "Noted, and I'm keeping it. Long brief, short promise: I'll use it as context, "
            "not as decoration, and I won't duck the work because I feel compact."
        )
    hits = know_about(text, store) if text else []
    if hits and float(hits[0].get("_score") or hits[0].get("confidence") or 0) > 0.3:
        return f"I have a trace of that: {(hits[0].get('text') or '')[:180]}"
    import brain
    # Short utterances may use the local voice, but never the 'full' feed bucket
    # for non-care chat (word-boundary checked in brain.local_reply).
    return brain.local_reply(text, state or {})


# ---------------------------------------------------------------------------
# Patterns
# ---------------------------------------------------------------------------

def _iter_events(limit: int = 800) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        import state as st
        path: Path = st.save_dir() / "events.jsonl"
        if not path.exists():
            return rows
        lines = path.read_text(encoding="utf-8").splitlines()[-limit:]
        for line in lines:
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                rows.append(obj)
    except Exception:
        return rows
    return rows


def detect_patterns(store: Any | None = None,
                    events: list[dict[str, Any]] | None = None,
                    now: datetime | None = None) -> dict[str, Any]:
    """Time-of-day activity, feed/sleep/reminder habits, frequent topics."""
    now = now or datetime.now().astimezone()
    events = list(events if events is not None else _iter_events())
    hour_counts: dict[int, int] = defaultdict(int)
    by_kind_hour: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    kind_counts: Counter[str] = Counter()
    topics: Counter[str] = Counter()

    def bump(kind: str, ts: float) -> None:
        try:
            hour = datetime.fromtimestamp(float(ts)).hour
        except (TypeError, ValueError, OSError):
            return
        hour_counts[hour] += 1
        by_kind_hour[kind][hour] += 1
        kind_counts[kind] += 1

    for ev in events:
        kind = str(ev.get("type") or ev.get("kind") or ev.get("action") or ev.get("label") or "event").lower()
        ts = ev.get("at") or ev.get("ts") or ev.get("created_at") or ev.get("t")
        if ts is None:
            continue
        try:
            ts_f = float(ts)
        except (TypeError, ValueError):
            continue
        bump(kind, ts_f)
        blob = " ".join(str(ev.get(k) or "") for k in ("text", "summary", "label", "note", "action"))
        for tok in tokenize(blob):
            if len(tok) >= 4:
                topics[tok] += 1

    # Favourite care times from the encrypted store.
    try:
        st = _store(store)
        for fav in st.list_favourite_times() or []:
            label = str(fav.get("label") or fav.get("note") or "favourite")
            when = str(fav.get("time") or fav.get("hhmm") or "")
            m = re.match(r"(\d{1,2})", when)
            if m:
                bump("favourite:" + label, datetime.now().replace(hour=int(m.group(1)), minute=0).timestamp())
    except Exception:
        pass

    # Facts / goals contribute topics and, if they mention hours, habits.
    for row in load_facts(store) + [{"text": g.get("text")} for g in load_goals(store)]:
        text = str(row.get("text") or "")
        for tok in tokenize(text):
            if len(tok) >= 4:
                topics[tok] += 1

    def peak_hours(counter: dict[int, int], n: int = 3) -> list[int]:
        return [h for h, _ in sorted(counter.items(), key=lambda p: p[1], reverse=True)[:n]]

    def hour_label(h: int) -> str:
        return f"{h:02d}:00"

    insights: list[str] = []
    if hour_counts:
        peaks = peak_hours(hour_counts, 2)
        insights.append("Most activity clusters around " + " and ".join(hour_label(h) for h in peaks) + ".")
    for kind, nice in (("feed", "feeds"), ("sleep", "sleeps"), ("whisper", "chats"),
                       ("chat", "chats"), ("pet", "pets"), ("play", "play sessions"),
                       ("reminder", "reminders")):
        hours = by_kind_hour.get(kind) or {}
        if sum(hours.values()) >= 3:
            top = peak_hours(hours, 1)
            if top:
                insights.append(f"Usually {nice} near {hour_label(top[0])}.")
    top_topics = [w for w, c in topics.most_common(8) if c >= 2][:5]
    if top_topics:
        insights.append("Recurring topics: " + ", ".join(top_topics) + ".")
    current_hour = now.hour
    typical = peak_hours(hour_counts, 3)
    payload = {
        "updated_at": time.time(),
        "hour_counts": {str(k): int(v) for k, v in hour_counts.items()},
        "kind_counts": dict(kind_counts),
        "peak_hours": typical,
        "topics": top_topics,
        "insights": insights,
        "current_hour_is_typical": current_hour in typical if typical else False,
    }
    _save_doc("patterns", payload, store)
    return payload


def pattern_report(store: Any | None = None, refresh: bool = True) -> str:
    data = detect_patterns(store) if refresh else (_doc("patterns", {}, store) or {})
    insights = data.get("insights") if isinstance(data, dict) else None
    if not insights:
        return "Not enough of a trail yet to call anything a pattern. Keep living; I'll keep count."
    return "Patterns I've actually measured, not vibes: " + " ".join(insights)


# ---------------------------------------------------------------------------
# Suggestions / expected value
# ---------------------------------------------------------------------------

def _outcomes(store: Any | None = None) -> list[dict[str, Any]]:
    raw = _doc("suggestions", {"items": []}, store)
    items = raw.get("items") if isinstance(raw, dict) else raw
    return [i for i in (items or []) if isinstance(i, dict)]


def _save_outcomes(items: list[dict[str, Any]], store: Any | None = None) -> None:
    _save_doc("suggestions", {"items": items[-80:], "updated_at": time.time()}, store)


def past_acceptance(kind: str = "", store: Any | None = None) -> float:
    items = _outcomes(store)
    if kind:
        items = [i for i in items if (i.get("kind") or "") == kind] or items
    if not items:
        return 0.45
    score = 0.0
    weight = 0.0
    for i, item in enumerate(items):
        w = 1.0 + 0.05 * i  # recency via list order (older first)
        out = (item.get("outcome") or "proposed")
        if out == "accepted":
            val = 1.0
        elif out == "dismissed":
            val = 0.0
        elif out == "ignored":
            val = 0.2
        else:
            val = 0.4
        score += w * val
        weight += w
    return score / max(weight, 1.0)


def score_suggestion(relevance: float, timing: float, past_acc: float,
                     governor: Any | None = None) -> float:
    """Expected value in ~[0, 1]. Governor aggressiveness scales willingness to surface it."""
    ev = 0.45 * _clip(relevance) + 0.30 * _clip(timing) + 0.25 * _clip(past_acc)
    if governor is not None:
        try:
            agg = float(governor.params().get("aggressiveness") or 0.45)
            ev *= 0.70 + 0.30 * _clip(agg)
        except Exception:
            pass
    return round(_clip(ev), 4)


def _clip(v: float) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return 0.0
    return 0.0 if x < 0 else 1.0 if x > 1 else x


def propose_suggestion(state: dict[str, Any] | None, governor: Any | None,
                       store: Any | None = None,
                       now: datetime | None = None) -> dict[str, Any] | None:
    """Build a candidate, score it, and record it if it clears the EV bar."""
    now = now or datetime.now().astimezone()
    state = state or {}
    patterns = _doc("patterns", {}, store) or {}
    if not patterns.get("insights"):
        patterns = detect_patterns(store, now=now)
    hour = now.hour
    typical = list(patterns.get("peak_hours") or [])
    timing_typical = 1.0 if hour in typical else (0.55 if typical else 0.5)
    hunger = float(state.get("hunger") or 50)
    energy = float(state.get("energy") or 50)
    mood = float(state.get("mood") or 50)

    candidates: list[dict[str, Any]] = []
    if hunger < 45:
        candidates.append({
            "kind": "feed",
            "text": "You're running light on fuel. A snack would keep the tentacles honest.",
            "relevance": min(1.0, (45.0 - hunger) / 45.0 + 0.2),
            "timing": timing_typical if hunger < 30 else 0.6 * timing_typical,
        })
    if energy < 35 and not state.get("sleeping"):
        candidates.append({
            "kind": "sleep",
            "text": "Energy's a rumour. A short sleep would do more than another lap of the taskbar.",
            "relevance": min(1.0, (35.0 - energy) / 35.0 + 0.15),
            "timing": 0.7 if 22 <= hour or hour < 7 else 0.45,
        })
    insights = list(patterns.get("insights") or [])
    if insights:
        candidates.append({
            "kind": "pattern",
            "text": "Pattern nag, softly: " + insights[0],
            "relevance": 0.55 if patterns.get("current_hour_is_typical") else 0.35,
            "timing": 0.8 if patterns.get("current_hour_is_typical") else 0.4,
        })
    if mood < 40:
        candidates.append({
            "kind": "pet",
            "text": "Mood's a bit dented. A scratch behind the visor is a statistically sound decision.",
            "relevance": min(1.0, (40.0 - mood) / 40.0 + 0.2),
            "timing": 0.55,
        })
    if not candidates:
        return None

    best = None
    best_ev = -1.0
    for cand in candidates:
        acc = past_acceptance(cand["kind"], store)
        ev = score_suggestion(cand["relevance"], cand["timing"], acc, governor)
        cand["past_acceptance"] = acc
        cand["ev"] = ev
        if ev > best_ev:
            best, best_ev = cand, ev

    threshold = 0.42
    if governor is not None:
        try:
            if not governor.should_suggest(now=time.time()):
                return None
        except Exception:
            pass
    if best is None or best_ev < threshold:
        return None
    item = dict(best)
    item["id"] = _hash_text(f"{best['kind']}:{best['text']}:{int(time.time())}")
    item["outcome"] = "proposed"
    item["created_at"] = time.time()
    item["reason"] = (
        f"EV {best_ev:.2f} from relevance {best['relevance']:.2f}, "
        f"timing {best['timing']:.2f}, past acceptance {best['past_acceptance']:.2f}"
        + (f" on '{best['kind']}' suggestions" if best.get("kind") else "")
        + "."
    )
    items = _outcomes(store)
    items.append(item)
    _save_outcomes(items, store)
    _save_doc("last_suggestion", item, store)
    if governor is not None:
        try:
            governor.observe("suggest")
        except Exception:
            pass
    return item


def record_outcome(outcome: str, kind: str | None = None,
                   suggestion_id: str | None = None,
                   store: Any | None = None,
                   governor: Any | None = None) -> dict[str, Any] | None:
    outcome = (outcome or "").lower().strip()
    if outcome not in ("accepted", "ignored", "dismissed"):
        return None
    items = _outcomes(store)
    target = None
    if suggestion_id:
        for it in reversed(items):
            if it.get("id") == suggestion_id:
                target = it
                break
    if target is None:
        for it in reversed(items):
            if (it.get("outcome") or "proposed") in {"proposed", "ignored"}:
                if kind and it.get("kind") != kind:
                    continue
                target = it
                break
    if target is None:
        return None
    target["outcome"] = outcome
    target["resolved_at"] = time.time()
    _save_outcomes(items, store)
    last = _doc("last_suggestion", {}, store)
    if isinstance(last, dict) and last.get("id") == target.get("id"):
        last["outcome"] = outcome
        _save_doc("last_suggestion", last, store)
    if governor is not None:
        try:
            if outcome == "accepted":
                governor.observe("reply")
            elif outcome == "ignored":
                governor.observe("ignore")
            elif outcome == "dismissed":
                governor.observe("ignore")
        except Exception:
            pass
    return target


def note_action(action: str, ok: bool = True, store: Any | None = None,
                governor: Any | None = None) -> None:
    """If a pending suggestion matches this care action, mark it accepted."""
    if not ok:
        return
    action = (action or "").lower().strip()
    last = _doc("last_suggestion", {}, store)
    if isinstance(last, dict) and (last.get("outcome") or "proposed") == "proposed":
        if last.get("kind") == action or (action in {"feed", "sleep", "pet", "play"} and last.get("kind") == action):
            record_outcome("accepted", kind=action, suggestion_id=last.get("id"),
                           store=store, governor=governor)
            return
    # Stale proposed suggestions of this kind.
    record_outcome("accepted", kind=action, store=store, governor=governor)


def last_suggestion_reason(store: Any | None = None) -> str:
    last = _doc("last_suggestion", {}, store)
    if not isinstance(last, dict) or not last.get("text"):
        return "I haven't floated a suggestion yet, so there's no verdict to defend."
    reason = last.get("reason") or "I scored it on relevance, timing and how you've treated similar nudges."
    outcome = last.get("outcome") or "proposed"
    return (
        f"Last nudge ({outcome}): {last.get('text')} "
        f"— {reason} Personality didn't make the call; the numbers did."
    )


def maybe_mark_ignored(store: Any | None = None, governor: Any | None = None,
                       stale_after: float = 900.0) -> None:
    last = _doc("last_suggestion", {}, store)
    if not isinstance(last, dict):
        return
    if (last.get("outcome") or "proposed") != "proposed":
        return
    created = float(last.get("created_at") or 0)
    if created and time.time() - created >= stale_after:
        record_outcome("ignored", suggestion_id=last.get("id"), store=store, governor=governor)


# ---------------------------------------------------------------------------
# Post-chat + dream-cycle hooks
# ---------------------------------------------------------------------------

def after_chat(user_text: str, assistant_text: str = "",
               store: Any | None = None, extracted_from_brain: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    pending_prompt = None
    try:
        import vex_feedback
        if vex_feedback.classify(user_text):
            vex_feedback.note(user_text, store=store, source="chat")
    except Exception:
        pass
    try:
        import vex_hybrid_memory as hm
        obs = hm.observe(user_text, kind="chat", source="chat", ephemeral=True, store=store)
        if obs.get("pending") and obs.get("prompt"):
            pending_prompt = obs.get("prompt")
        hm.purge_expired(store)
    except Exception:
        pending_prompt = None
    if is_development_directive(user_text):
        store_goals_from_text(user_text, store)
    n = extract_and_store(user_text, assistant_text, store=store)
    if extracted_from_brain:
        n += ingest_brain_facts(extracted_from_brain, store)
    summary = update_summary(user_text, assistant_text, store)
    try:
        import vex_dreamfuel
        vex_dreamfuel.append("chat", "ok", content=user_text, extra={"assistant_hash": vex_dreamfuel.content_hash(assistant_text or "")})
    except Exception:
        pass
    out = {"facts": n, "summary_len": len(summary)}
    if pending_prompt:
        out["pending_prompt"] = pending_prompt
    return out


def on_dream(store: Any | None = None) -> dict[str, Any]:
    facts = consolidate_facts(store=store)
    patterns = detect_patterns(store)
    return {"facts": len(facts), "insights": len(patterns.get("insights") or [])}
