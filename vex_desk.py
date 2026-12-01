"""Fast desk notes and a two-line resume brief.

Notes are stored in the DPAPI-encrypted SQLite memory store. Sensitive
credential-shaped text is never silently filed; it waits for keep/drop.
The resume brief is a quiet two-line recap — no pop-ups.
"""
from __future__ import annotations

import time
from typing import Any

NOTE_KIND = "desk_note"
IDLE_GAP = 20 * 60
MAX_NOTE = 500
KV_ACTIVITY = "desk_last_activity"
KV_BRIEF = "desk_resume_brief"

_last_activity = 0.0


def touch_activity(store: Any | None = None, now: float | None = None) -> float:
    """Mark an operator interaction so the resume card can detect an idle return."""
    global _last_activity
    ts = time.time() if now is None else float(now)
    _last_activity = ts
    if store is not None:
        try:
            store.set_kv(KV_ACTIVITY, ts)
        except Exception:
            pass
    return ts


def last_activity(store: Any | None = None) -> float:
    if _last_activity:
        return float(_last_activity)
    if store is not None:
        try:
            val = store.get_kv(KV_ACTIVITY, 0.0)
            return float(val or 0.0)
        except Exception:
            return 0.0
    return 0.0


def _is_sensitive(text: str) -> tuple[bool, str]:
    try:
        import vex_hybrid_memory as hm
        return hm.is_sensitive(text)
    except Exception:
        return False, ""


def add_note(store: Any, text: str, *, source: str = "command") -> dict[str, Any]:
    """File a short desk note. Sensitive items stay pending until keep/drop."""
    raw = " ".join((text or "").split())[:MAX_NOTE]
    if not raw:
        return {"ok": False, "reason": "empty", "message": "Give me a line to file and I will pin it to the desk."}
    flagged, reason = _is_sensitive(raw)
    if flagged:
        try:
            import vex_hybrid_memory as hm
            result = hm.observe(raw, kind=NOTE_KIND, source=source, store=store)
        except Exception as exc:
            return {"ok": False, "reason": "sensitive",
                    "message": "That looks like a secret. I will not file it silently."}
        return {
            "ok": True,
            "pending": True,
            "sensitive": True,
            "sensitive_reason": reason,
            "message": (
                "That looks like a secret, so I have not filed it as a desk note. "
                "Say “keep it” if you really want it stored, or “drop it” to let it go."
            ),
            "result": result,
        }
    item = store.remember(raw, kind=NOTE_KIND, source=source)
    touch_activity(store)
    return {
        "ok": True,
        "pending": False,
        "sensitive": False,
        "item": item,
        "message": f"Pinned to the desk: “{(item.get('text') or raw)[:80]}”.",
    }


def list_notes(store: Any, limit: int = 8) -> list[dict[str, Any]]:
    if store is None:
        return []
    try:
        rows = store.list_memories(limit=int(limit), kind=NOTE_KIND)
    except Exception:
        return []
    out = []
    for row in rows:
        if row.get("sensitive") or row.get("pending"):
            continue
        text = (row.get("text") or "").strip()
        if not text:
            continue
        out.append({"id": row.get("id"), "text": text[:MAX_NOTE], "at": row.get("at") or row.get("created_at")})
    return out


def _context_line(store: Any | None, app: Any | None) -> str:
    bits: list[str] = []
    try:
        import vex_proposals
        pending = [p for p in vex_proposals.list_proposals(include_failed=False)
                   if (p.get("status") or "") == "pending"]
        if pending:
            bits.append(f"{len(pending)} pending proposal" + ("s" if len(pending) != 1 else ""))
    except Exception:
        pass
    try:
        if store is not None:
            import vex_forage
            meals = list(vex_forage._load_meals(store) or [])
            if meals:
                last = meals[-1]
                topic = (last.get("topic") or "a hunt").strip()[:40]
                bits.append(f"last forage was “{topic}”")
    except Exception:
        pass
    try:
        import vex_digest
        topics = vex_digest.list_topics(store)
        if topics:
            bits.append("digest pinned: " + ", ".join(topics[:3]))
    except Exception:
        pass
    state = getattr(app, "state", None) or {}
    if state:
        mood = state.get("mood")
        if mood is not None:
            bits.append(f"mood {int(float(mood))}")
    if not bits:
        return "Desk is otherwise quiet — no open local threads."
    return "Desk: " + "; ".join(bits[:3]) + "."


def _notes_line(notes: list[dict[str, Any]]) -> str:
    if not notes:
        return "No desk notes yet. Say “Vex, note …” when you want a pin in the cabinet."
    snippets = []
    for row in notes[:2]:
        snippets.append((row.get("text") or "").strip()[:90])
    snippets = [s for s in snippets if s]
    if len(snippets) == 1:
        return "Notes: " + snippets[0]
    return "Notes: " + snippets[0] + " · " + snippets[1]


def _idle_enough(store: Any | None, now: float | None = None, gap: float = IDLE_GAP) -> bool:
    last = last_activity(store)
    if not last:
        return False
    ts = time.time() if now is None else float(now)
    return (ts - last) >= float(gap)


def build_brief(store: Any | None, app: Any | None = None, *,
                include_focus: bool | None = None, now: float | None = None) -> dict[str, Any]:
    notes = list_notes(store, limit=4) if store is not None else []
    line1 = _notes_line(notes)
    line2 = _context_line(store, app)
    if include_focus is None:
        include_focus = _idle_enough(store, now)
    if include_focus:
        try:
            import vex_focus
            focus = vex_focus.resume_line(store)
            if focus:
                line2 = focus
        except Exception:
            pass
    brief = {"ok": True, "line1": line1, "line2": line2, "text": line1 + "\n" + line2,
             "notes": notes[:4], "include_focus": bool(include_focus)}
    if store is not None:
        try:
            store.set_kv(KV_BRIEF, {"line1": line1, "line2": line2, "at": time.time()})
        except Exception:
            pass
    return brief


def maybe_refresh_on_return(store: Any | None, app: Any | None = None,
                            now: float | None = None, gap: float = IDLE_GAP) -> dict[str, Any] | None:
    """Rebuild the quiet resume card after an idle gap. Never pops a bubble."""
    ts = time.time() if now is None else float(now)
    last = last_activity(store)
    if not last or (ts - last) < float(gap):
        return None
    return build_brief(store, app, include_focus=True, now=ts)


def payload_notes(store: Any | None, *, nonce: str = "") -> dict[str, Any]:
    notes = list_notes(store) if store is not None else []
    return {"ok": True, "notes": notes, "nonce": nonce}


def payload_resume(store: Any | None, app: Any | None = None, *, nonce: str = "") -> dict[str, Any]:
    brief = build_brief(store, app)
    brief["nonce"] = nonce
    return brief
