"""Searchable local notes inbox for quick capture.

Open notes can be listed, searched, and marked done. Stored in the
existing DPAPI-backed kv. Not sent to the cloud brain.
"""
from __future__ import annotations

import time
from typing import Any

KV = "quick_inbox"
MAX_NOTE = 500
MAX_ITEMS = 200

_cache: list[dict[str, Any]] | None = None


def _kv(store: Any | None, default: Any = None) -> Any:
    if store is None:
        return default
    try:
        val = store.get_kv(KV, default)
        return default if val is None else val
    except Exception:
        return default


def _save(store: Any | None, items: list[dict[str, Any]]) -> None:
    global _cache
    _cache = list(items[-MAX_ITEMS:])
    if store is None:
        return
    try:
        store.set_kv(KV, {"items": _cache, "updated_at": time.time()})
    except Exception:
        pass


def _load(store: Any | None) -> list[dict[str, Any]]:
    global _cache
    if _cache is not None:
        return _cache
    raw = _kv(store, {"items": []}) or {}
    rows = raw.get("items") if isinstance(raw, dict) else raw
    out = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        text = (row.get("text") or "").strip()
        if not text:
            continue
        try:
            nid = int(row.get("n") or row.get("id") or 0)
        except (TypeError, ValueError):
            nid = 0
        out.append({
            "n": nid,
            "text": text[:MAX_NOTE],
            "at": row.get("at") or 0,
            "status": "done" if row.get("status") == "done" else "open",
        })
    _cache = out
    return _cache


def _next_n(items: list[dict[str, Any]]) -> int:
    nums = [int(i.get("n") or 0) for i in items]
    return (max(nums) + 1) if nums else 1


def add(store: Any | None, text: str, *, now: float | None = None) -> dict[str, Any]:
    raw = " ".join((text or "").split())[:MAX_NOTE]
    if not raw:
        return {"ok": False, "reason": "empty", "message": "Give me a line after “note:” and I'll file it in the inbox."}
    try:
        import vex_clipboard
        flagged, reason = vex_clipboard.looks_like_secret(raw)
    except Exception:
        flagged, reason = False, ""
    if not flagged:
        try:
            import vex_hybrid_memory as hm
            flagged, reason = hm.is_sensitive(raw)
        except Exception:
            flagged, reason = False, ""
    if flagged:
        return {
            "ok": False,
            "reason": reason or "secret",
            "message": "That looks like a secret, so I have not filed it in the inbox.",
        }
    items = _load(store)
    n = _next_n(items)
    item = {"n": n, "text": raw, "at": time.time() if now is None else float(now), "status": "open"}
    items.append(item)
    _save(store, items)
    return {"ok": True, "item": item, "message": f"Filed note {n}: “{raw[:80]}”."}


def all_items(store: Any | None = None) -> list[dict[str, Any]]:
    return list(_load(store))


def list_open(store: Any | None = None) -> list[dict[str, Any]]:
    return [row for row in _load(store) if row.get("status") != "done"]


def find(store: Any | None, query: str, *, include_done: bool = True) -> list[dict[str, Any]]:
    q = " ".join((query or "").split()).lower()
    rows = all_items(store) if include_done else list_open(store)
    if not q:
        return [r for r in rows if r.get("status") != "done"][-20:]
    hits = []
    for row in rows:
        if q in (row.get("text") or "").lower():
            hits.append(row)
    return hits


def done(store: Any | None, n: int) -> dict[str, Any]:
    try:
        target = int(n)
    except (TypeError, ValueError):
        return {"ok": False, "reason": "bad_n", "message": "Tell me the note number to mark done."}
    items = _load(store)
    found = None
    for row in items:
        if int(row.get("n") or 0) == target:
            found = row
            break
    if not found:
        return {"ok": False, "reason": "missing", "message": f"I don't have a note {target}."}
    if found.get("status") == "done":
        return {"ok": True, "item": found, "message": f"Note {target} was already done."}
    found["status"] = "done"
    _save(store, items)
    return {"ok": True, "item": found, "message": f"Done. Note {target} is closed: “{(found.get('text') or '')[:80]}”."}


def format_list(rows: list[dict[str, Any]], *, empty: str = "No open notes.") -> str:
    if not rows:
        return empty
    lines = []
    for row in rows:
        mark = "" if row.get("status") != "done" else " (done)"
        lines.append(f"{row.get('n')}. {(row.get('text') or '').strip()[:120]}{mark}")
    return "Notes:\n" + "\n".join(lines)


def card_line(store: Any | None = None) -> str:
    rows = list_open(store)
    if not rows:
        return ""
    snippets = []
    for row in rows[:3]:
        snippets.append(f"#{row.get('n')} " + (row.get("text") or "").strip()[:50])
    more = f" (+{len(rows) - 3} more)" if len(rows) > 3 else ""
    noun = "note" if len(rows) == 1 else "notes"
    return f"{len(rows)} open {noun}: " + "; ".join(snippets) + more


def payload(store: Any | None, *, nonce: str = "") -> dict[str, Any]:
    open_rows = list_open(store)
    return {
        "ok": True,
        "inbox": open_rows,
        "notes": open_rows,
        "open_count": len(open_rows),
        "line": card_line(store),
        "nonce": nonce,
    }


def reset_for_tests() -> None:
    global _cache
    _cache = None
