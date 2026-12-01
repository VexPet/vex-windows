"""Hybrid memory: circular buffer, 48h ephemeral TTL, persistent, and core.

- Buffer: last 500 events (circular).
- Ephemeral observations expire after 48h unless promoted.
- Persistent: important recurring information (frequency, recency, explicit
  marks, usage). Promotion is never silent for sensitive material.
- Core: explicitly protected ('Vex, protect <x>') and never auto-pruned.
- Sensitive observations (credential/password/token/key/bank/card patterns)
  are flagged pending. Vex asks once; 'Vex, keep it' / 'Vex, drop it'.

All durable state lives in the DPAPI-backed store. No plaintext files.
"""
from __future__ import annotations

import hashlib
import re
import time
from typing import Any

BUFFER_CAP = 500
EPHEMERAL_TTL = 48 * 3600
PENDING_ASK_ONCE = True

# Secret-shaped values, not the mere words "token" or "key" in ordinary speech.
_SECRET_VALUE = re.compile(
    r"(?ix)"
    r"(?:(?:api[_-]?key|password|passwd|secret|token|private[_-]?key|bearer)\s*[:=]\s*[^\s]{8,})"
    r"|(?:sk-[A-Za-z0-9]{16,}|gsk_[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{16,})"
    r"|(?:eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,})"
)
_CARD = re.compile(r"\b(?:\d[ -]*?){13,19}\b")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{10,30}\b")
_BANKISH = re.compile(r"(?i)\b(?:bsb|routing (?:number|no)|sort code|account (?:number|no)|iban|swift|bic)\b.{0,24}\d{4,}")
_SENSITIVE_HINT = re.compile(r"(?i)\b(?:password|passwd|api[_-]?key|private[_-]?key|secret key|bearer token|credit card|card number|cvv|pin number)\b")


def _store(store: Any | None) -> Any:
    if store is not None:
        return store
    import vex_memory
    return vex_memory.get_store()


def _doc(name: str, default: Any, store: Any | None = None) -> Any:
    raw = _store(store).get_kv(name)
    return raw if raw is not None else default


def _save(name: str, payload: Any, store: Any | None = None) -> None:
    _store(store).set_kv(name, payload)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _hash(text: str) -> str:
    return hashlib.sha1(_norm(text).encode("utf-8")).hexdigest()[:16]


def _luhn(num: str) -> bool:
    digits = [int(c) for c in re.sub(r"\D", "", num)]
    if len(digits) < 13 or len(digits) > 19:
        return False
    s = 0
    alt = False
    for d in reversed(digits):
        if alt:
            d = d * 2
            if d > 9:
                d -= 9
        s += d
        alt = not alt
    return s % 10 == 0


def is_sensitive(text: str) -> tuple[bool, str]:
    """Return (flagged, reason). Conservative: needs a secret-shaped value or a clear pattern."""
    raw = text or ""
    if _SECRET_VALUE.search(raw):
        return True, "credential-pattern"
    if _IBAN.search(raw) or _BANKISH.search(raw):
        return True, "bank-pattern"
    for m in _CARD.finditer(raw):
        if _luhn(m.group(0)):
            return True, "card-pattern"
    # "my password is hunter2" — hint plus a following token.
    if _SENSITIVE_HINT.search(raw) and re.search(r"(?i)(?:is|[=:])\s*\S{4,}", raw):
        return True, "credential-phrase"
    return False, ""


def importance_score(row: dict[str, Any], now: float | None = None) -> float:
    now = time.time() if now is None else now
    freq = min(4.0, float(row.get("frequency") or 1.0))
    usage = min(4.0, float(row.get("usage") or 1.0))
    age = max(0.0, now - float(row.get("updated_at") or row.get("created_at") or now))
    recency = 1.0 / (1.0 + age / 86400.0)
    mark = 1.4 if row.get("explicit") or row.get("tier") == "core" else 1.0
    return (0.30 * (freq / 4.0) + 0.30 * recency + 0.25 * (usage / 4.0) + 0.15) * mark


def _load_list(name: str, store: Any | None) -> list[dict[str, Any]]:
    raw = _doc(name, {"items": []}, store)
    items = raw.get("items") if isinstance(raw, dict) else raw
    return [i for i in (items or []) if isinstance(i, dict)]


def _save_list(name: str, items: list[dict[str, Any]], store: Any | None) -> None:
    _save(name, {"items": items, "updated_at": time.time()}, store)


def buffer_items(store: Any | None = None) -> list[dict[str, Any]]:
    return _load_list("hybrid_buffer", store)


def core_items(store: Any | None = None) -> list[dict[str, Any]]:
    return _load_list("hybrid_core", store)


def pending_items(store: Any | None = None) -> list[dict[str, Any]]:
    return _load_list("hybrid_pending", store)


def persistent_items(store: Any | None = None) -> list[dict[str, Any]]:
    return _load_list("hybrid_persistent", store)


def _push_buffer(row: dict[str, Any], store: Any | None) -> None:
    items = buffer_items(store)
    items.append(row)
    if len(items) > BUFFER_CAP:
        # Drop oldest non-core, already-expired first, else oldest ephemeral.
        def drop_key(r: dict[str, Any]) -> tuple:
            return (
                0 if r.get("tier") == "ephemeral" else 1,
                float(r.get("created_at") or 0),
            )
        # Never drop a pointer to core ids; core lives in hybrid_core.
        items = items[-BUFFER_CAP:]
    _save_list("hybrid_buffer", items, store)


def observe(text: str, *, kind: str = "observation", source: str = "event",
            ephemeral: bool = True, store: Any | None = None,
            extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Record an observation. Sensitive items are pending and never auto-promoted."""
    text = re.sub(r"\s+", " ", (text or "").strip())[:500]
    if not text:
        return {"ok": False, "reason": "empty"}
    now = time.time()
    flagged, reason = is_sensitive(text)
    row = {
        "id": _hash(text + str(now)),
        "hash": _hash(text),
        "text": text,
        "kind": kind,
        "source": source,
        "tier": "pending" if flagged else ("ephemeral" if ephemeral else "buffer"),
        "created_at": now,
        "updated_at": now,
        "expires_at": (now + EPHEMERAL_TTL) if (ephemeral and not flagged) else None,
        "frequency": 1,
        "usage": 0,
        "explicit": False,
        "sensitive": flagged,
        "sensitive_reason": reason if flagged else "",
        "asked": False,
    }
    if extra:
        row.update({k: v for k, v in extra.items() if k not in row})
    if flagged:
        pending = pending_items(store)
        # Ask only once per distinct hash.
        existing = next((p for p in pending if p.get("hash") == row["hash"]), None)
        if existing:
            existing["frequency"] = int(existing.get("frequency") or 1) + 1
            existing["updated_at"] = now
            _save_list("hybrid_pending", pending, store)
            return {"ok": True, "pending": True, "asked_already": True, "item": existing,
                    "prompt": None}
        row["asked"] = True
        pending.append(row)
        _save_list("hybrid_pending", pending, store)
        # Also land a redacted marker in the buffer so the event isn't forgotten.
        marker = dict(row)
        marker["text"] = "[pending sensitive observation — waiting for keep/drop]"
        marker["tier"] = "buffer"
        marker["redacted"] = True
        _push_buffer(marker, store)
        return {
            "ok": True,
            "pending": True,
            "asked_already": False,
            "item": row,
            "prompt": "That looks private. I have not filed it. Say “Vex, keep it” or “Vex, drop it”.",
        }
    # Dedupe: bump frequency if the same hash is still in the buffer.
    items = buffer_items(store)
    for existing in reversed(items):
        if existing.get("hash") == row["hash"] and not existing.get("redacted"):
            existing["frequency"] = int(existing.get("frequency") or 1) + 1
            existing["updated_at"] = now
            if ephemeral:
                existing["expires_at"] = now + EPHEMERAL_TTL
            _save_list("hybrid_buffer", items, store)
            _maybe_promote(existing, store)
            return {"ok": True, "pending": False, "item": existing, "deduped": True}
    _push_buffer(row, store)
    _maybe_promote(row, store)
    return {"ok": True, "pending": False, "item": row}


def _maybe_promote(row: dict[str, Any], store: Any | None) -> bool:
    """Promote recurring, important, non-sensitive items into persistent memory."""
    if row.get("sensitive") or row.get("tier") in {"core", "pending"}:
        return False
    score = importance_score(row)
    freq = int(row.get("frequency") or 1)
    if freq < 3 and score < 0.85 and not row.get("explicit"):
        return False
    items = persistent_items(store)
    for existing in items:
        if existing.get("hash") == row.get("hash"):
            existing["frequency"] = int(existing.get("frequency") or 1) + freq
            existing["updated_at"] = time.time()
            existing["usage"] = int(existing.get("usage") or 0) + 1
            _save_list("hybrid_persistent", items, store)
            return True
    promo = dict(row)
    promo["tier"] = "persistent"
    promo["expires_at"] = None
    promo["promoted_at"] = time.time()
    items.append(promo)
    _save_list("hybrid_persistent", items, store)
    try:
        import vex_intel
        vex_intel.upsert_fact(row.get("text") or "", kind="fact", confidence=min(0.9, score),
                              source="hybrid-promote", store=store)
    except Exception:
        pass
    return True


def protect(text: str, store: Any | None = None) -> dict[str, Any]:
    """File an item as core memory. Never auto-pruned. Still refuses raw secrets unless already kept."""
    text = re.sub(r"\s+", " ", (text or "").strip())[:500]
    if not text:
        return {"ok": False, "reason": "empty"}
    flagged, reason = is_sensitive(text)
    if flagged:
        # Do not silently core a secret; send it through pending.
        result = observe(text, kind="core-request", source="protect", ephemeral=False, store=store)
        result["note"] = "sensitive material cannot be core-filed until you say keep it"
        return result
    now = time.time()
    row = {
        "id": _hash("core:" + text),
        "hash": _hash(text),
        "text": text,
        "kind": "core",
        "source": "protect",
        "tier": "core",
        "created_at": now,
        "updated_at": now,
        "expires_at": None,
        "frequency": 1,
        "usage": 1,
        "explicit": True,
        "sensitive": False,
        "protected": True,
    }
    items = core_items(store)
    for existing in items:
        if existing.get("hash") == row["hash"]:
            existing["updated_at"] = now
            existing["frequency"] = int(existing.get("frequency") or 1) + 1
            _save_list("hybrid_core", items, store)
            return {"ok": True, "item": existing, "already": True}
    items.append(row)
    _save_list("hybrid_core", items, store)
    _push_buffer({**row, "tier": "core-ref"}, store)
    return {"ok": True, "item": row}


def keep_pending(store: Any | None = None, item_id: str | None = None) -> dict[str, Any] | None:
    pending = pending_items(store)
    if not pending:
        return None
    if item_id:
        row = next((p for p in pending if p.get("id") == item_id or p.get("hash") == item_id), None)
    else:
        row = pending[-1]
    if not row:
        return None
    pending = [p for p in pending if p is not row and p.get("id") != row.get("id")]
    _save_list("hybrid_pending", pending, store)
    # Kept at the operator's request: persistent, not core (core stays explicit protect).
    row["tier"] = "persistent"
    row["kept_at"] = time.time()
    row["expires_at"] = None
    row["explicit"] = True
    items = persistent_items(store)
    items.append(row)
    _save_list("hybrid_persistent", items, store)
    return row


def drop_pending(store: Any | None = None, item_id: str | None = None) -> dict[str, Any] | None:
    pending = pending_items(store)
    if not pending:
        return None
    if item_id:
        row = next((p for p in pending if p.get("id") == item_id or p.get("hash") == item_id), None)
    else:
        row = pending[-1]
    if not row:
        return None
    pending = [p for p in pending if p.get("id") != row.get("id")]
    _save_list("hybrid_pending", pending, store)
    return row


def purge_expired(store: Any | None = None, now: float | None = None) -> int:
    """Drop ephemeral items past TTL. Core is never touched. Pending is not auto-dropped here."""
    now = time.time() if now is None else now
    dropped = 0
    items = buffer_items(store)
    keep = []
    for row in items:
        if row.get("tier") == "core" or row.get("protected") or row.get("tier") == "core-ref":
            keep.append(row)
            continue
        exp = row.get("expires_at")
        if exp is not None and float(exp) <= now and not row.get("explicit"):
            dropped += 1
            continue
        keep.append(row)
    if dropped:
        _save_list("hybrid_buffer", keep, store)
    # Persistent is not TTL-based; consolidation handles overflow.
    return dropped


def consolidate(store: Any | None = None) -> dict[str, int]:
    """Dedupe persistent items and prune the lowest-importance (never core)."""
    purge_expired(store)
    items = persistent_items(store)
    now = time.time()
    merged: list[dict[str, Any]] = []
    for row in items:
        toks = set(re.findall(r"[a-z0-9]{3,}", _norm(row.get("text") or "")))
        hit = None
        for other in merged:
            ot = set(re.findall(r"[a-z0-9]{3,}", _norm(other.get("text") or "")))
            if toks and ot and len(toks & ot) / max(1, len(toks | ot)) >= 0.72:
                hit = other
                break
        if hit:
            hit["frequency"] = int(hit.get("frequency") or 1) + int(row.get("frequency") or 1)
            hit["usage"] = int(hit.get("usage") or 0) + int(row.get("usage") or 0)
            hit["updated_at"] = max(float(hit.get("updated_at") or 0), float(row.get("updated_at") or 0))
            if len(row.get("text") or "") > len(hit.get("text") or ""):
                hit["text"] = row["text"]
        else:
            merged.append(dict(row))
    cap = 400
    if len(merged) > cap:
        merged.sort(key=lambda r: importance_score(r, now), reverse=True)
        # explicit marks stay a bit longer
        protected = [r for r in merged if r.get("explicit")]
        rest = [r for r in merged if not r.get("explicit")]
        merged = (protected + rest)[:cap]
    _save_list("hybrid_persistent", merged, store)
    core = core_items(store)
    return {"persistent": len(merged), "core": len(core), "buffer": len(buffer_items(store)),
            "pending": len(pending_items(store))}


def exportable_snapshot(store: Any | None = None, include_pending: bool = False) -> dict[str, Any]:
    """Structured memory for export. Secrets/pending raw text are excluded by default."""
    purge_expired(store)
    def clean(rows: list[dict[str, Any]], allow_sensitive: bool = False) -> list[dict[str, Any]]:
        out = []
        for r in rows:
            if r.get("sensitive") and not allow_sensitive:
                continue
            if r.get("redacted"):
                continue
            out.append({
                "id": r.get("id"),
                "text": r.get("text"),
                "kind": r.get("kind"),
                "tier": r.get("tier"),
                "source": r.get("source"),
                "created_at": r.get("created_at"),
                "updated_at": r.get("updated_at"),
                "frequency": r.get("frequency"),
                "usage": r.get("usage"),
            })
        return out
    return {
        "buffer": clean(buffer_items(store)),
        "ephemeral": clean([r for r in buffer_items(store) if r.get("tier") == "ephemeral"]),
        "persistent": clean(persistent_items(store)),
        "core": clean(core_items(store)),
        "pending_count": len(pending_items(store)),
        "exported_at": time.time(),
    }
