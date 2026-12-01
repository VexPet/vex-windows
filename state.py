"""Persistent organism state for the Vex desktop pet.

Decay is computed from real timestamps so stats continue to change while
the app is closed. Evolution is sticky. A corrupt save self-heals.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

APP_NAME = "Vex"
IDENTITY = "Vex"

STAGES = (
    "kit",
    "symbiote",
    "hive",
    "alpha",
)
STAGE_LABELS = {
    "kit": "Imp Kit",
    "symbiote": "Shade Symbiote",
    "hive": "Hive Demon",
    "alpha": "Necrotic Alpha",
}

# Per real hour, while awake. Sleeping uses the sleep_* rates.
DECAY_AWAKE = {
    "hunger": 12.0,
    "energy": 8.0,
    "mood": 6.0,
    "bond": 1.4,
}
DECAY_SLEEP = {
    "hunger": 4.0,
    "energy": -16.0,  # recovers
    "mood": 1.5,
    "bond": 0.4,
}
MAX_CATCHUP_HOURS = 24 * 7

# Evolution is age + care. Once reached, the form is kept.
EVOLVE = {
    "symbiote": {"age_hours": 12.0, "bond": 32.0, "care": 6},
    "hive": {"age_hours": 72.0, "bond": 55.0, "care": 22},
    "alpha": {"age_hours": 168.0, "bond": 75.0, "care": 55},
}

ACTIONS = {
    "feed": {"hunger": 36, "energy": 6, "mood": 10, "bond": 3, "care": 1},
    "play": {"hunger": -8, "energy": -18, "mood": 26, "bond": 6, "care": 1},
    "pet": {"hunger": 0, "energy": 3, "mood": 16, "bond": 7, "care": 1},
    "sleep": {},
}


def save_dir() -> Path:
    if os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    path = root / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def save_path() -> Path:
    return save_dir() / "save.json"


def lock_path() -> Path:
    return save_dir() / "pet.lock"


def now_ts() -> float:
    return time.time()


def clamp(value: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, value))


def atomic_write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, indent=2, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def default_state() -> dict[str, Any]:
    ts = now_ts()
    return {
        "identity": IDENTITY,
        "version": 1,
        "born_at": ts,
        "last_update": ts,
        "last_care_at": ts,
        "hunger": 80.0,
        "energy": 75.0,
        "mood": 70.0,
        "bond": 18.0,
        "care_points": 0,
        "generation": 1,
        "stage": "kit",
        "sleeping": False,
        "last_woken_at": 0.0,
        "last_dream_at": 0.0,
        "tick_count": 0,
        "pos_x": None,
        "pos_y": None,
        "expanded": True,
        "scale": 1.0,
        "name": "Vex",
        "memories": [],
        "last_line": "Boo. I live here now. Try not to park a window on my legs.",
        "withers": 0,
    }


def heal_state(raw: Any) -> tuple[dict[str, Any], list[str]]:
    """Repair missing or corrupt mutable fields. Returns (state, repaired)."""
    base = default_state()
    repaired: list[str] = []
    if not isinstance(raw, dict):
        return base, ["reset"]
    state = dict(base)
    numeric = ("hunger", "energy", "mood", "bond", "born_at", "last_update",
               "last_woken_at", "last_dream_at",
               "last_care_at", "care_points", "generation", "tick_count",
               "scale", "withers")
    for key in base:
        if key not in raw:
            repaired.append(key)
            continue
        value = raw[key]
        if key in numeric:
            try:
                state[key] = float(value) if key != "generation" and key != "tick_count" and key != "care_points" and key != "withers" else int(float(value))
            except (TypeError, ValueError):
                repaired.append(key)
        elif key == "stage":
            state[key] = value if value in STAGES else "kit"
            if value not in STAGES:
                repaired.append("stage")
        elif key == "sleeping":
            state[key] = bool(value)
        elif key == "expanded":
            state[key] = bool(value)
        elif key in ("pos_x", "pos_y"):
            state[key] = value if value is None or isinstance(value, (int, float)) else None
        elif key == "memories":
            state[key] = value if isinstance(value, list) else []
        elif key in ("identity", "name", "last_line"):
            state[key] = str(value) if value else base[key]
        else:
            state[key] = value
    for stat in ("hunger", "energy", "mood", "bond"):
        state[stat] = clamp(float(state[stat]))
    if state["scale"] not in (1.0, 1.25, 0.85):
        state["scale"] = 1.0
    if state["stage"] not in STAGES:
        state["stage"] = "kit"
        repaired.append("stage")
    return state, repaired


def apply_elapsed(state: dict[str, Any], ts: float | None = None) -> dict[str, Any]:
    ts = now_ts() if ts is None else ts
    last = float(state.get("last_update") or ts)
    hours = max(0.0, (ts - last) / 3600.0)
    hours = min(hours, MAX_CATCHUP_HOURS)
    if hours <= 0:
        state["last_update"] = ts
        return state
    rates = DECAY_SLEEP if state.get("sleeping") else DECAY_AWAKE
    # Extra mood drain if neglected.
    hunger = float(state["hunger"])
    energy = float(state["energy"])
    mood_extra = 0.0
    if hunger < 25:
        mood_extra += 4.0
    if energy < 20:
        mood_extra += 3.0
    for stat, rate in rates.items():
        state[stat] = clamp(float(state[stat]) - rate * hours)
    if mood_extra:
        state["mood"] = clamp(float(state["mood"]) - mood_extra * hours)
    # If they slept long enough to fill energy, they stay asleep until woken.
    if state.get("sleeping") and float(state["energy"]) >= 99.0:
        state["energy"] = 100.0
    # Wither if both hunger and energy have been empty.
    if float(state["hunger"]) <= 2 and float(state["energy"]) <= 8 and float(state["bond"]) < 25:
        state["withers"] = int(state.get("withers") or 0) + 1
    state["last_update"] = ts
    state["tick_count"] = int(state.get("tick_count") or 0) + 1
    return state


def age_hours(state: dict[str, Any], ts: float | None = None) -> float:
    ts = now_ts() if ts is None else ts
    return max(0.0, (ts - float(state["born_at"])) / 3600.0)


def is_withered(state: dict[str, Any]) -> bool:
    return float(state["hunger"]) < 12 and float(state["energy"]) < 18 and float(state["mood"]) < 22


def next_stage(state: dict[str, Any], ts: float | None = None) -> str | None:
    """Return the next stage if thresholds are met, else None."""
    current = state.get("stage") or "kit"
    order = list(STAGES)
    idx = order.index(current) if current in order else 0
    hours = age_hours(state, ts)
    bond = float(state["bond"])
    care = int(state.get("care_points") or 0)
    nxt = None
    for stage in order[idx + 1 :]:
        need = EVOLVE[stage]
        if hours >= need["age_hours"] and bond >= need["bond"] and care >= need["care"]:
            nxt = stage
        else:
            break
    return nxt


def maybe_evolve(state: dict[str, Any], ts: float | None = None) -> str | None:
    nxt = next_stage(state, ts)
    if nxt:
        state["stage"] = nxt
        state["generation"] = int(state.get("generation") or 1) + 1
        state["mood"] = clamp(float(state["mood"]) + 12)
        state["energy"] = clamp(float(state["energy"]) + 8)
    return nxt


def apply_action(state: dict[str, Any], action: str) -> tuple[bool, str]:
    """Apply a care action. Returns (ok, reason)."""
    ts = now_ts()
    apply_elapsed(state, ts)
    if action == "sleep":
        state["sleeping"] = not bool(state.get("sleeping"))
        state["last_care_at"] = ts
        maybe_evolve(state, ts)
        return True, "awake" if not state["sleeping"] else "asleep"
    if state.get("sleeping") and action == "play":
        # Playing wakes them.
        state["sleeping"] = False
    deltas = ACTIONS.get(action)
    if not deltas:
        return False, "unknown"
    if action == "play" and float(state["energy"]) < 12:
        return False, "too_tired"
    if action == "feed" and float(state["hunger"]) >= 98:
        return False, "full"
    for stat, delta in deltas.items():
        if stat == "care":
            state["care_points"] = int(state.get("care_points") or 0) + int(delta)
        else:
            state[stat] = clamp(float(state[stat]) + float(delta))
    state["last_care_at"] = ts
    maybe_evolve(state, ts)
    return True, action


def remember(state: dict[str, Any], label: str, summary: str, limit: int = 40) -> None:
    notes = list(state.get("memories") or [])
    notes.append({"label": label, "summary": summary[:240], "at": now_ts()})
    state["memories"] = notes[-limit:]


def _store():
    import vex_memory
    return vex_memory.get_store()


def load_state() -> tuple[dict[str, Any], list[str]]:
    raw = None
    try:
        import vex_memory
        vex_memory.ingest_once()
        raw = vex_memory.load_document("save")
    except Exception:
        raw = None
    if not isinstance(raw, dict):
        path = save_path()
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                raw = None
    if not isinstance(raw, dict):
        state = default_state()
        persist(state)
        return state, ["birth"]
    state, repaired = heal_state(raw)
    apply_elapsed(state)
    maybe_evolve(state)
    return state, repaired


def persist(state: dict[str, Any]) -> None:
    apply_elapsed(state)
    import vex_memory
    vex_memory.persist_document("save", state)
