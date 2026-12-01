"""Dream-fuel log: structured JSON-lines, DPAPI-protected per line.

Records intent labels, outcomes, timestamps, system conditions, resource
levels and behaviour state. Never stores keystrokes, credentials, or private
message content — only intent labels and content hashes.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

INTENT_LABELS = {
    "chat", "command", "feed", "play", "pet", "sleep", "wake", "dream",
    "export", "suggest", "hunt", "observe", "health", "idle", "pounce",
    "trigger", "feedback", "proposal", "forage", "diagnose",
}


def _save_dir() -> Path:
    try:
        import state as st
        return st.save_dir()
    except Exception:
        import vex_config
        return vex_config._save_dir()


def log_path() -> Path:
    return _save_dir() / "dreamfuel.jsonl.dpapi"


def _entropy() -> bytes:
    try:
        import vex_memory
        return vex_memory.get_store()._entropy
    except Exception:
        import vex_memory
        return vex_memory.APP_ENTROPY


def _protect_line(obj: dict[str, Any]) -> str:
    import vex_memory
    raw = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    blob = vex_memory.protect_bytes(raw, _entropy())
    return base64.b64encode(blob).decode("ascii")


def _unprotect_line(line: str) -> dict[str, Any] | None:
    import vex_memory
    try:
        blob = base64.b64decode(line.strip().encode("ascii"))
        raw = vex_memory.unprotect_bytes(blob, _entropy())
        obj = json.loads(raw.decode("utf-8"))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def content_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


def classify_intent(kind: str, text: str = "") -> str:
    k = (kind or "observe").lower().strip()
    if k in INTENT_LABELS:
        return k
    low = (text or "").lower()
    for label in INTENT_LABELS:
        if label in low:
            return label
    return "observe"


def append(intent: str, outcome: str = "ok", *,
           health: dict[str, Any] | None = None,
           state: dict[str, Any] | None = None,
           behaviour: str = "",
           content: str = "",
           extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Append one redacted, encrypted dream-fuel record."""
    state = state or {}
    health = health or {}
    rec = {
        "ts": time.time(),
        "intent": classify_intent(intent, content),
        "outcome": (outcome or "ok")[:40],
        "content_hash": content_hash(content) if content else "",
        "resources": {
            "hunger": _num(state.get("hunger")),
            "energy": _num(state.get("energy")),
            "mood": _num(state.get("mood")),
            "cpu": _num(health.get("cpu") if not isinstance(health.get("cpu"), dict) else None),
            "ram": _num((health.get("ram") or {}).get("used_percent") if isinstance(health.get("ram"), dict) else health.get("ram")),
            "battery": _num((health.get("battery") or {}).get("percent") if isinstance(health.get("battery"), dict) else health.get("battery")),
        },
        "behaviour": (behaviour or state.get("pose") or "")[:40],
        "sleeping": bool(state.get("sleeping")),
    }
    if extra:
        # Drop any accidental text/secret fields.
        safe = {k: v for k, v in extra.items()
                if k not in {"text", "content", "token", "password", "secret", "key", "message"}
                and not isinstance(v, (bytes, bytearray))}
        rec["extra"] = safe
    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="ascii") as handle:
        handle.write(_protect_line(rec) + "\n")
    return rec


def read_recent(limit: int = 50) -> list[dict[str, Any]]:
    path = log_path()
    if not path.exists():
        return []
    lines = path.read_text(encoding="ascii", errors="ignore").splitlines()[-int(limit) * 2 :]
    out: list[dict[str, Any]] = []
    for line in lines:
        if not line.strip():
            continue
        rec = _unprotect_line(line)
        if rec:
            out.append(rec)
    return out[-int(limit):]


def _num(v: Any) -> float | None:
    try:
        return None if v is None else round(float(v), 2)
    except (TypeError, ValueError):
        return None
