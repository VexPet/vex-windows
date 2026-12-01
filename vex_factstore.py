"""Batch 36: Android-style long-term fact store for laptop Vex.

A local store of facts ("remember that…") and short extractive chat
summaries. Retrieval is TF-IDF cosine — no network and no embeddings.
The on-disk file is DPAPI-wrapped JSON (dev fallback off Windows) and
lives in the normal save folder, so existing encrypted backups include
it automatically. Memory text is never written to logs.
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterable

MAX_ITEMS = 400
TEXT_MAX = 400
MIN_TURNS_FOR_SUMMARY = 8
FILENAME = "longterm_memory.dpapi"
RELEVANT_FLOOR = 0.12

_STOP = {
    "the", "a", "an", "and", "or", "to", "of", "in", "on", "for", "that", "this",
    "it", "is", "are", "was", "be", "my", "i", "me", "you", "we", "us", "your",
    "our", "at", "as", "with", "from", "by", "if", "so", "but", "not", "do",
    "did", "does", "have", "has", "had", "just", "about", "into", "than",
    "then", "too", "very", "can", "will", "im", "ive", "dont", "its",
}
_SPLIT = re.compile(r"[^a-z0-9]+")
_COMMANDISH = re.compile(
    r"^(note|remember|forget|remind|todo|timer|feed|pet|play|sleep|wake|"
    r"help|quiz|routine|prompt|open|call|text|backup|restore|core)\b",
    re.I,
)
_THAT = re.compile(r"^(?:that|this)\s+(?:i\s+)?", re.I)
_lock = threading.RLock()
_default: "FactStore | None" = None


def tokens(s: str) -> list[str]:
    return [t for t in _SPLIT.split((s or "").lower()) if len(t) >= 2 and t not in _STOP]


def idf(docs: Iterable[list[str]]) -> dict[str, float]:
    rows = list(docs)
    n = max(1.0, float(len(rows)))
    df: dict[str, int] = {}
    for d in rows:
        for t in set(d):
            df[t] = df.get(t, 0) + 1
    import math
    return {t: math.log(n / c) + 1.0 for t, c in df.items()}


def cosine(query: list[str], doc: list[str], weights: dict[str, float]) -> float:
    if not query or not doc:
        return 0.0
    import math

    def vec(toks: list[str]) -> dict[str, float]:
        tf: dict[str, int] = {}
        for t in toks:
            tf[t] = tf.get(t, 0) + 1
        return {t: c * weights.get(t, 0.0) for t, c in tf.items()}

    q, d = vec(query), vec(doc)
    dot = nq = nd = 0.0
    for t, v in q.items():
        nq += v * v
        dot += v * d.get(t, 0.0)
    for v in d.values():
        nd += v * v
    den = math.sqrt(nq) * math.sqrt(nd)
    return 0.0 if den == 0.0 else dot / den


_REMEMBER = re.compile(r"^(?:please\s+)?(?:remember(?:\s+that)?|remember:|remember\s*-)\s+", re.I)

def clean(raw: str) -> str | None:
    text = (raw or "").strip()
    text = _REMEMBER.sub("", text).strip()
    text = _THAT.sub("", text).strip()
    text = text.strip().strip(".! ").strip()
    if len(text) < 4 or len(text) > TEXT_MAX:
        return None
    # Refuse things that look like links or secrets — never keep them.
    low = text.lower()
    if "http://" in low or "https://" in low or "www." in low:
        return None
    if re.search(r"(sk_live_|sk_test_|api[_-]?key|password\s*[:=]|token\s*[:=])", low):
        return None
    return text


def looks_like_command(s: str) -> bool:
    return bool(_COMMANDISH.search((s or "").strip()))


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


@dataclass
class Memory:
    id: str
    text: str
    kind: str  # "fact" or "summary"
    at: float
    tokens: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.tokens:
            self.tokens = tokens(self.text)

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "text": self.text, "kind": self.kind, "at": self.at}


class FactStore:
    """JSON-shaped fact store with TF-IDF retrieval. Thread-safe."""

    def __init__(self, path: str | Path, *, clock: Callable[[], float] | None = None,
                 entropy: bytes | None = None) -> None:
        self.path = Path(path)
        self.clock = clock or time.time
        self._entropy = entropy
        self.items: list[Memory] = []
        self.summarized_up_to = 0
        self.load()

    def _entropy_bytes(self) -> bytes:
        if self._entropy is not None:
            return self._entropy
        import vex_memory
        return vex_memory.APP_ENTROPY

    def load(self) -> None:
        with _lock:
            self.items = []
            self.summarized_up_to = 0
            if not self.path.exists():
                return
            try:
                blob = self.path.read_bytes()
            except OSError:
                return
            data = self._decode(blob)
            if not isinstance(data, dict):
                return
            self.summarized_up_to = int(data.get("summarizedUpTo") or 0)
            for row in data.get("items") or []:
                mem = self._from_row(row)
                if mem is not None:
                    self.items.append(mem)
            self._trim()

    def save(self) -> None:
        with _lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = self.to_backup()
            blob = self._encode(payload)
            tmp = self.path.with_name("." + self.path.name + ".tmp")
            tmp.write_bytes(blob)
            tmp.replace(self.path)

    def _encode(self, obj: Any) -> bytes:
        import vex_memory
        return vex_memory.protect_json(obj, self._entropy_bytes())

    def _decode(self, blob: bytes) -> Any:
        import vex_memory
        try:
            return vex_memory.unprotect_json(blob, self._entropy_bytes())
        except Exception:
            # Older/plain JSON (tests) — accept only a dict with "items".
            try:
                data = json.loads(blob.decode("utf-8"))
            except Exception:
                return None
            return data if isinstance(data, dict) else None

    def _from_row(self, row: Any) -> Memory | None:
        if not isinstance(row, dict):
            return None
        text = str(row.get("text") or "").strip()
        if not text:
            return None
        kind = str(row.get("kind") or "fact") or "fact"
        if kind not in ("fact", "summary"):
            kind = "fact"
        mid = str(row.get("id") or "").strip() or _new_id()
        try:
            at = float(row.get("at") or 0)
        except (TypeError, ValueError):
            at = 0.0
        return Memory(mid, text[:TEXT_MAX], kind, at)

    @property
    def size(self) -> int:
        with _lock:
            return len(self.items)

    def all(self) -> list[Memory]:
        with _lock:
            return list(self.items)

    def add_fact(self, raw: str) -> Memory | None:
        text = clean(raw)
        if not text:
            return None
        with _lock:
            for item in self.items:
                if item.text.lower() == text.lower():
                    return item
            mem = Memory(_new_id(), text, "fact", float(self.clock()))
            self.items.append(mem)
            self._trim()
            self.save()
            return mem

    def edit(self, mid: str, raw: str) -> Memory | None:
        text = clean(raw)
        if not text:
            return None
        with _lock:
            for i, item in enumerate(self.items):
                if item.id == mid:
                    self.items[i] = replace(item, text=text, tokens=tokens(text), at=float(self.clock()))
                    self.save()
                    return self.items[i]
        return None

    def remove(self, mid: str) -> Memory | None:
        with _lock:
            for i, item in enumerate(self.items):
                if item.id == mid:
                    gone = self.items.pop(i)
                    self.save()
                    return gone
        return None

    def remove_matching(self, needle: str) -> list[Memory]:
        q = (needle or "").strip()
        if not q:
            return []
        with _lock:
            gone = [m for m in self.items if q.lower() in m.text.lower()]
            if not gone:
                return []
            ids = {m.id for m in gone}
            self.items = [m for m in self.items if m.id not in ids]
            self.save()
            return gone

    def relevant(self, query: str, limit: int = 8) -> list[Memory]:
        with _lock:
            if not self.items or not (query or "").strip():
                return []
            qtok = tokens(query)
            if not qtok:
                return []
            weights = idf([m.tokens for m in self.items] + [qtok])
            scored = []
            for m in self.items:
                score = cosine(qtok, m.tokens, weights)
                if m.kind == "fact":
                    score *= 1.15
                if score >= RELEVANT_FLOOR:
                    scored.append((score, m))
            scored.sort(key=lambda p: p[0], reverse=True)
            return [m for _, m in scored[:limit]]

    def maybe_summarize(self, chat: list[dict[str, Any]] | list[Any]) -> Memory | None:
        """After a stretch of chat, keep one short extractive note. Offline, no LLM."""
        turns = list(chat or [])
        with _lock:
            if len(turns) - self.summarized_up_to < MIN_TURNS_FOR_SUMMARY:
                return None
            fresh = turns[self.summarized_up_to:]
            self.summarized_up_to = len(turns)
            lines: list[str] = []
            for t in fresh:
                who, text = _turn(t)
                if who not in ("user", "me", "you"):
                    continue
                text = (text or "").strip()
                if not (16 <= len(text) <= 240):
                    continue
                if looks_like_command(text) or text.endswith("?"):
                    continue
                lines.append(text)
            if not lines:
                self.save()
                return None
            weights = idf([tokens(s) for s in lines])
            picked = sorted(lines, key=lambda s: sum(weights.get(t, 0.0) for t in tokens(s)), reverse=True)[:2]
            text = picked[0].rstrip(".") if len(picked) == 1 else "; ".join(s.rstrip(".") for s in picked)
            text = text[:TEXT_MAX]
            if any(m.text.lower() == text.lower() for m in self.items):
                self.save()
                return None
            mem = Memory(_new_id(), text, "summary", float(self.clock()))
            self.items.append(mem)
            self._trim()
            self.save()
            return mem

    def to_backup(self) -> dict[str, Any]:
        with _lock:
            return {
                "summarizedUpTo": self.summarized_up_to,
                "items": [m.as_dict() for m in self.items],
            }

    def import_backup(self, obj: dict[str, Any] | None) -> int:
        with _lock:
            self.items = []
            self.summarized_up_to = 0
            if not isinstance(obj, dict):
                self.save()
                return 0
            self.summarized_up_to = int(obj.get("summarizedUpTo") or 0)
            for row in obj.get("items") or []:
                mem = self._from_row(row)
                if mem is not None:
                    self.items.append(mem)
            self._trim()
            self.save()
            return len(self.items)

    def context_line(self, query: str, limit: int = 6) -> str:
        hits = self.relevant(query, limit=limit)
        if not hits:
            facts = [m for m in self.all() if m.kind == "fact"][-4:]
            hits = facts
        if not hits:
            return ""
        bits = [f"- {m.text[:160]}" for m in hits]
        return "REMEMBERED FACTS:\n" + "\n".join(bits)

    def _trim(self) -> None:
        while len(self.items) > MAX_ITEMS:
            self.items.pop(0)


def _turn(t: Any) -> tuple[str, str]:
    if isinstance(t, dict):
        who = str(t.get("role") or t.get("who") or "")
        text = str(t.get("content") or t.get("text") or "")
        return who, text
    who = str(getattr(t, "who", None) or getattr(t, "role", "") or "")
    text = str(getattr(t, "text", None) or getattr(t, "content", "") or "")
    return who, text


def default_path(store: Any | None = None) -> Path:
    override = __import__("os").environ.get("VEX_FACTSTORE")
    if override:
        return Path(override)
    base = getattr(store, "path", None) if store is not None else None
    if base:
        return Path(base).with_name(FILENAME)
    import vex_memory
    return vex_memory._save_dir() / FILENAME


def open_store(store: Any | None = None, path: str | Path | None = None) -> FactStore:
    global _default
    p = Path(path) if path is not None else default_path(store)
    with _lock:
        if _default is not None and _default.path == p:
            return _default
        _default = FactStore(p)
        return _default


def reset_for_tests() -> None:
    global _default
    with _lock:
        _default = None
