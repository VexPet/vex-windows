"""Natural-language feedback and versioned personality profiles.

Learns from corrections ('too much', 'stop that', 'more of that', 'shut up',
and 'Vex, feedback <x>') without ever asking for ratings. A single angry
burst is transient frustration and decays; repeated notes across sessions
become enduring preferences. Profiles are versioned and reversible.
"""
from __future__ import annotations

import re
import time
from typing import Any

TRANSIENT_TTL = 6 * 3600
ENDURING_MIN = 3  # repeats across distinct sessions/days

CORRECTIONS = {
    "too_much": ("too much", "too loud", "less of that", "ease off", "tone it down", "shut up", "be quiet", "stop that", "enough", "chill"),
    "more": ("more of that", "do that more", "funnier", "more snark", "keep going", "love that"),
    "softer": ("be nicer", "softer", "too mean", "kinder", " gentler", "too sharp"),
    "stop_nudge": ("stop nagging", "stop suggesting", "no more nags", "leave me alone"),
}


def _store(store: Any | None) -> Any:
    if store is not None:
        return store
    import vex_memory
    return vex_memory.get_store()


def _load(store: Any | None) -> dict[str, Any]:
    raw = _store(store).get_kv("feedback") or {}
    if not isinstance(raw, dict):
        raw = {}
    raw.setdefault("events", [])
    raw.setdefault("preferences", [])
    raw.setdefault("frustration", 0.0)
    raw.setdefault("frustration_at", 0.0)
    return raw


def _save(data: dict[str, Any], store: Any | None) -> None:
    _store(store).set_kv("feedback", data)


def classify(text: str) -> str | None:
    low = (text or "").strip().lower()
    if not low:
        return None
    for label, phrases in CORRECTIONS.items():
        if any(p in low for p in phrases):
            return label
    return None


def note(text: str, store: Any | None = None, source: str = "chat") -> dict[str, Any]:
    label = classify(text) or "freeform"
    now = time.time()
    data = _load(store)
    data["events"].append({
        "ts": now,
        "day": time.strftime("%Y-%m-%d", time.localtime(now)),
        "label": label,
        "source": source,
        "hash": __import__("hashlib").sha1((text or "").encode()).hexdigest()[:12],
    })
    data["events"] = data["events"][-200:]
    # Frustration: a burst raises a decaying score; repeated same-day bursts
    # stay transient, repeats on different days become enduring.
    if label in {"too_much", "softer", "stop_nudge"}:
        age = now - float(data.get("frustration_at") or 0)
        current = float(data.get("frustration") or 0) * (0.5 if age > TRANSIENT_TTL else 1.0)
        data["frustration"] = min(1.0, current + 0.35)
        data["frustration_at"] = now
    elif label == "more":
        data["frustration"] = max(0.0, float(data.get("frustration") or 0) - 0.2)
    days = {e["day"] for e in data["events"] if e.get("label") == label}
    if len(days) >= ENDURING_MIN and label != "freeform":
        pref = next((p for p in data["preferences"] if p.get("label") == label), None)
        if pref:
            pref["count"] = int(pref.get("count") or 0) + 1
            pref["updated_at"] = now
            pref["enduring"] = True
        else:
            data["preferences"].append({"label": label, "count": len(days), "enduring": True,
                                        "created_at": now, "updated_at": now})
    _save(data, store)
    # Nudge governor snark slightly (still clamped later).
    try:
        import vex_memory
        gov = _store(store).get_kv("governor") or {}
        if isinstance(gov, dict):
            stats = gov.setdefault("stats", {})
            delta = float(stats.get("snark_feedback") or 0.0)
            if label in {"too_much", "softer", "stop_nudge"}:
                delta -= 0.02
            elif label == "more":
                delta += 0.015
            stats["snark_feedback"] = max(-0.08, min(0.08, delta))
            _store(store).set_kv("governor", gov)
    except Exception:
        pass
    return {"label": label, "frustration": data["frustration"],
            "enduring": any(p.get("label") == label and p.get("enduring") for p in data["preferences"])}


def frustration_level(store: Any | None = None, now: float | None = None) -> float:
    data = _load(store)
    now = time.time() if now is None else now
    age = now - float(data.get("frustration_at") or 0)
    if age > TRANSIENT_TTL:
        return 0.0
    # linear decay
    return max(0.0, float(data.get("frustration") or 0) * (1.0 - age / TRANSIENT_TTL))


def enduring_preferences(store: Any | None = None) -> list[dict[str, Any]]:
    return [p for p in _load(store).get("preferences") or [] if p.get("enduring")]


# --- personality profiles ---------------------------------------------------

def _profiles(store: Any | None) -> list[dict[str, Any]]:
    raw = _store(store).get_kv("personality_profiles") or {}
    rows = raw.get("profiles") if isinstance(raw, dict) else raw
    return list(rows or [])


def snapshot_personality(mind: Any, store: Any | None = None, note: str = "") -> dict[str, Any]:
    tone = {}
    traits = {}
    try:
        tone = dict((mind.data or {}).get("tone") or {})
        traits = dict((mind.data or {}).get("traits") or {})
    except Exception:
        pass
    rows = _profiles(store)
    row = {
        "n": len(rows) + 1,
        "ts": time.time(),
        "note": (note or "")[:80],
        "tone": tone,
        "traits": traits,
    }
    rows.append(row)
    _store(store).set_kv("personality_profiles", {"profiles": rows[-30:], "updated_at": time.time()})
    return row


def history(store: Any | None = None) -> list[dict[str, Any]]:
    return _profiles(store)


def revert(n: int, mind: Any, store: Any | None = None) -> dict[str, Any] | None:
    rows = _profiles(store)
    row = next((r for r in rows if int(r.get("n") or 0) == int(n)), None)
    if not row or mind is None:
        return None
    try:
        if row.get("tone"):
            mind.data.setdefault("tone", {}).update(row["tone"])
            # affection and snark rails still apply
            import vex_governor
            mind.data["tone"]["affection"] = vex_governor.AFFECTION
            sn = float(mind.data["tone"].get("snark") or 0.6)
            mind.data["tone"]["snark"] = max(vex_governor.SNARK_MIN, min(vex_governor.SNARK_MAX, sn))
        if row.get("traits"):
            mind.data.setdefault("traits", {}).update(row["traits"])
        if hasattr(mind, "save"):
            mind.save()
    except Exception:
        return None
    snapshot_personality(mind, store, note=f"reverted to {n}")
    return row
