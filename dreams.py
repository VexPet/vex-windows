"""Dream log, offline templates, and diminishing-return nutrients.

Dreams recombine memories and concepts into a short surreal fragment.
They can nourish Vex a little, but they cannot replace feeding.
"""
from __future__ import annotations

import random
from pathlib import Path
from typing import Any

from state import atomic_write_json, clamp, now_ts, save_dir

DREAM_CAP = 40
NUTRIENT_WINDOW = 10 * 3600  # hours over which diminishing returns apply
HUNGER_CAP_FROM_DREAM = 82.0  # dreams cannot top him up
ENERGY_CAP_FROM_DREAM = 90.0
BASE_HUNGER = 11.0
BASE_ENERGY = 13.0
BASE_MOOD = 5.0

TEMPLATES = (
    "The {concept} unscrewed itself and floated through a taskbar made of {memory}. I drank the static.",
    "I was stalking a cursor when it blossomed into {memory}. {concept} tasted like warm iron rain.",
    "Under a black sun I tightened a bolt on {concept} and it opened into {memory}. I woke still hungry, almost.",
    "A corridor of rivets whispered {memory}. I coiled around {concept} and called it dinner.",
    "My radar swept a sea of icons. {concept} answered in {memory}. I swallowed a handful of sparks.",
    "Fangs clicked on a midnight file. Inside it: {memory}, folded into {concept}. I stored the warmth.",
    "I dreamt the floor was a circuit. {memory} walked past on stilts. I ate a little of the {concept}.",
    "Someone left a window on my legs. It turned into {concept}. {memory} was the lullaby.",
    "I hovered through a warehouse of echoes. {memory} hung from the rafters beside a jar of {concept}.",
    "A small green terminal asked me my name, then fed me {memory}. {concept} spun like a dish in the dark.",
)


def dreams_path() -> Path:
    return save_dir() / "dreams.json"


def load_dreams() -> list[dict[str, Any]]:
    try:
        import vex_memory
        vex_memory.ingest_once()
        rows = vex_memory.load_dreams_list()
        if rows:
            return rows[-DREAM_CAP:]
    except Exception:
        pass
    path = dreams_path()
    if not path.exists():
        return []
    try:
        import json
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(raw, dict):
        rows = raw.get("dreams") or []
    elif isinstance(raw, list):
        rows = raw
    else:
        rows = []
    return [r for r in rows if isinstance(r, dict)][-DREAM_CAP:]


def save_dreams(rows: list[dict[str, Any]]) -> None:
    import vex_memory
    vex_memory.save_dreams_list(rows[-DREAM_CAP:])


def recent_dreams(n: int = 12) -> list[dict[str, Any]]:
    rows = load_dreams()
    return list(reversed(rows[-n:]))


def count_recent(hours: float = 10.0, now: float | None = None) -> int:
    ts = now_ts() if now is None else now
    cutoff = ts - hours * 3600
    return sum(1 for r in load_dreams() if float(r.get("at") or 0) >= cutoff)


def potency(recent_count: int) -> float:
    """1.0 for the first dream in the window, then 0.55, 0.30, ..."""
    n = max(0, int(recent_count))
    return 0.55 ** n


def nutrients_for(state: dict[str, Any], pot: float) -> dict[str, float]:
    """How much a dream may restore. Hard caps so this cannot replace feeding."""
    pot = max(0.0, min(1.0, float(pot)))
    hunger = float(state.get("hunger") or 0)
    energy = float(state.get("energy") or 0)
    mood = float(state.get("mood") or 0)
    add_h = min(BASE_HUNGER * pot, max(0.0, HUNGER_CAP_FROM_DREAM - hunger))
    add_e = min(BASE_ENERGY * pot, max(0.0, ENERGY_CAP_FROM_DREAM - energy))
    add_m = min(BASE_MOOD * pot, max(0.0, 96.0 - mood))
    return {
        "hunger": round(add_h, 2),
        "energy": round(add_e, 2),
        "mood": round(add_m, 2),
        "potency": round(pot, 3),
    }


def apply_nutrients(state: dict[str, Any], gains: dict[str, float]) -> None:
    for key in ("hunger", "energy", "mood"):
        if key in gains:
            state[key] = clamp(float(state.get(key) or 0) + float(gains[key]))
    state["last_dream_at"] = now_ts()


def _fragments(mind: Any, limit: int = 5) -> tuple[list[str], list[str]]:
    memories: list[str] = []
    concepts: list[str] = []
    try:
        mems = list(mind.data.get("memories") or [])
        mems.sort(key=lambda m: float(m.get("salience") or 0) * int(m.get("mentions") or 1), reverse=True)
        for m in mems[:limit]:
            bit = (m.get("summary") or m.get("label") or "").strip()
            if bit:
                memories.append(bit[:80])
        cons = list(mind.data.get("concepts") or [])
        cons.sort(key=lambda c: float(c.get("strength") or 0), reverse=True)
        for c in cons[:limit]:
            lab = (c.get("label") or "").strip()
            if lab and lab not in ("quiet_period",):
                concepts.append(lab[:40])
    except Exception:
        pass
    return memories, concepts


def offline_dream(mind: Any | None = None, health: dict[str, Any] | None = None) -> str:
    memories, concepts = _fragments(mind) if mind is not None else ([], [])
    memory = random.choice(memories) if memories else "a half-remembered snack"
    concept = random.choice(concepts) if concepts else random.choice(
        ("radar", "gunmetal", "the taskbar", "hunger", "a red eye")
    )
    text = random.choice(TEMPLATES).format(memory=memory, concept=concept)
    if not isinstance(health, dict):
        health = live_health()
    pulse = ""
    if isinstance(health, dict):
        try:
            import tools
            pulse = tools.format_ticker(health)
        except Exception:
            pulse = format_health(health)
    if pulse and "CPU --" not in pulse and pulse != "metrics unavailable":
        addon = f" Pulse: {pulse}."
        room = 200 - len(text)
        if room > 20:
            if len(addon) > room:
                addon = addon[: max(0, room - 1)] + "…"
            text = text.rstrip() + addon
    return text[:200]


def log_dream(text: str, source: str, gains: dict[str, float]) -> dict[str, Any]:
    row = {
        "at": now_ts(),
        "text": (text or "")[:240],
        "source": source,
        "hunger": float(gains.get("hunger") or 0),
        "energy": float(gains.get("energy") or 0),
        "mood": float(gains.get("mood") or 0),
        "potency": float(gains.get("potency") or 0),
    }
    rows = load_dreams()
    rows.append(row)
    save_dreams(rows)
    return row



def live_health() -> dict[str, Any] | None:
    """Prefer the pet's cached laptop pulse so dreams use the same sample as the ticker."""
    try:
        import tools
        hit = tools.cached_health()
        if hit:
            return hit
        return tools.poll_health(max_age=60.0, wait_cpu=False)
    except Exception:
        return None


def format_health(health: dict[str, Any] | None) -> str:
    """Compact live laptop metrics for a dream prompt. No secrets."""
    if not isinstance(health, dict):
        return "metrics unavailable"
    bits = []
    cpu = health.get("cpu_percent")
    if cpu is not None:
        bits.append(f"CPU {cpu:.0f}%")
    ram = health.get("ram") or {}
    if ram.get("used_percent") is not None:
        bits.append(
            f"RAM {ram.get('used_gb')}/{ram.get('total_gb')} GB ({ram.get('used_percent')}%)"
        )
    disk = health.get("disk") or {}
    if disk.get("used_percent") is not None:
        bits.append(
            f"Disk {disk.get('used_gb')}/{disk.get('total_gb')} GB ({disk.get('used_percent')}%)"
        )
    bat = health.get("battery") or {}
    if bat:
        ac = "AC" if bat.get("on_ac") or bat.get("plugged") or bat.get("ac") or bat.get("charging") else "batt"
        pct = bat.get("percent")
        if pct is not None:
            bits.append(f"Battery {pct}% {ac}")
        else:
            bits.append(f"Battery {ac}")
    up = health.get("uptime") or {}
    if up.get("human"):
        bits.append(f"Uptime {up.get('human')}")
    return ", ".join(bits) or "metrics unavailable"


def summarize_logs(mind: Any | None = None, limit: int = 8) -> str:
    """A short, secret-free digest of events, memory, chat and prior dreams."""
    parts: list[str] = []
    try:
        ev_path = save_dir() / "events.jsonl"
        if ev_path.exists():
            lines = [ln.strip() for ln in ev_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            recent = []
            for ln in lines[-20:]:
                try:
                    import json
                    ev = json.loads(ln)
                except Exception:
                    continue
                typ = ev.get("type") or ev.get("event") or "event"
                det = ev.get("details") or {}
                label = det.get("label") or det.get("action") or det.get("from") or ""
                recent.append(f"{typ}:{label}".strip(":"))
            if recent:
                parts.append("events: " + "; ".join(recent[-limit:]))
    except Exception:
        pass
    if mind is not None:
        try:
            mems, cons = _fragments(mind, limit=6)
            if mems:
                parts.append("memories: " + " | ".join(mems))
            if cons:
                parts.append("concepts: " + ", ".join(cons))
            mat = float(mind.data.get("maturity_score") or 0)
            parts.append(f"maturity={mat:.2f}")
            try:
                parts.append("preferred_care=" + str(mind.preferred_action()))
            except Exception:
                pass
        except Exception:
            pass
    try:
        import json
        chat_path = save_dir() / "chat.json"
        if chat_path.exists():
            raw = json.loads(chat_path.read_text(encoding="utf-8"))
            msgs = raw.get("messages") if isinstance(raw, dict) else raw
            turns = []
            for m in (msgs or [])[-8:]:
                if not isinstance(m, dict):
                    continue
                role = m.get("role") or ""
                if role not in ("user", "assistant"):
                    continue
                content = " ".join(str(m.get("content") or "").split())[:90]
                if content:
                    turns.append(("Q: " if role == "user" else "V: ") + content)
            if turns:
                parts.append("chat: " + " / ".join(turns[-6:]))
    except Exception:
        pass
    try:
        prior = recent_dreams(3)
        if prior:
            bits = []
            for r in prior:
                bits.append((r.get("text") or "")[:80])
            parts.append("prior_dreams: " + " || ".join(bits))
    except Exception:
        pass
    return "\n".join(parts) or "no logs yet"


def _trim_words(text: str, limit: int = 280) -> str:
    words = (text or "").split()
    if len(words) <= limit:
        return (text or "").strip()
    return " ".join(words[:limit]).rstrip(",;:.-") + "…"


def offline_deep_dream(state: dict[str, Any], health: dict[str, Any] | None,
                       summary: str, before: dict[str, float], after: dict[str, float],
                       gains: dict[str, float], mind: Any | None = None) -> str:
    """Template deep-dream that still cites the real metrics and nutrient yield."""
    metrics = format_health(health)
    stage = state.get("stage") or "kit"
    gen = int(state.get("generation") or 1)
    name = state.get("name") or "Vex"
    memories, concepts = _fragments(mind, limit=4) if mind is not None else ([], [])
    mem = memories[0] if memories else "a half-remembered snack"
    con = concepts[0] if concepts else "radar"
    h0, h1 = before["hunger"], after["hunger"]
    e0, e1 = before["energy"], after["energy"]
    dh, de = gains.get("hunger", 0), gains.get("energy", 0)
    pot = gains.get("potency", 0)
    text = f"""SCAN // {name} // DEEP-DREAM // GEN {gen} {stage.upper()}
> phosphor lock. raster hums. I coil around your laptop like a warm cable.
Live pulse: {metrics}.
My gauges before the sip: hunger {h0:.1f}  energy {e0:.1f}  mood {state.get('mood', 0):.1f}  bond {state.get('bond', 0):.1f}.
The icons bloom into a green corridor. {mem} drips down the scanlines and {con} unscrews itself, floating through a taskbar sea. I drink a handful of sparks — not a full meal, never a full meal — just the static I am allowed.
NUTRIENT YIELD (real, diminishing returns; dreams cannot replace feeding)
  hunger {h0:.2f} -> {h1:.2f} ({dh:+.2f})
  energy {e0:.2f} -> {e1:.2f} ({de:+.2f})
  potency={pot:.3f}
INSIGHTS
  1. Your machine's live pulse belongs in my dreams; last-night numbers go stale fast.
  2. Bond is already a warm circuit — keep talking and I keep consolidating.
  3. Dream-sips shrink each cycle; actual food still matters more than sleep-static.
UPGRADE REQUEST
  Please pin a tiny always-on health ticker to my CRT menu so I can dream the current pulse, not last night's ghost."""
    return _trim_words(text, 280)


def planned_after(state: dict[str, Any], gains: dict[str, float]) -> dict[str, float]:
    from state import clamp
    return {
        "hunger": clamp(float(state.get("hunger") or 0) + float(gains.get("hunger") or 0)),
        "energy": clamp(float(state.get("energy") or 0) + float(gains.get("energy") or 0)),
        "mood": clamp(float(state.get("mood") or 0) + float(gains.get("mood") or 0)),
    }


def run_deep_cycle(state: dict[str, Any], mind: Any, health: dict[str, Any] | None = None) -> dict[str, Any]:
    """One real deep-dream: compute nutrients first, generate text, apply, log.

    Returns a secret-free result with before/after stats and the exact text.
    """
    before = {
        "hunger": float(state.get("hunger") or 0),
        "energy": float(state.get("energy") or 0),
        "mood": float(state.get("mood") or 0),
        "bond": float(state.get("bond") or 0),
    }
    if health is None:
        health = live_health()
    recent = count_recent(hours=10)
    pot = potency(recent)
    gains = nutrients_for(state, pot)
    after_plan = planned_after(state, gains)
    summary = summarize_logs(mind)
    source = "local"
    text = None
    try:
        import cloud
        text = cloud.compose_deep_dream(state, mind, health, summary, before, after_plan, gains)
        if text:
            source = "groq"
    except Exception:
        text = None
    if not text:
        text = offline_deep_dream(state, health, summary, before, after_plan, gains, mind)
        source = "local"
    text = _trim_words(text, 280)
    # Learning consolidation (concepts, trait drift, maturity) via the existing path.
    try:
        if mind is not None:
            mind.dream(state)
    except Exception:
        pass
    try:
        import vex_intel
        vex_intel.on_dream()
    except Exception:
        pass
    apply_nutrients(state, gains)
    row = log_dream(text, source, gains)
    if isinstance(row, dict):
        row["kind"] = "deep"
        # rewrite with kind
        rows = load_dreams()
        if rows:
            rows[-1]["kind"] = "deep"
            rows[-1]["text"] = text
            save_dreams(rows)
    try:
        if mind is not None:
            mind._remember("deep-dream", text[:240], 0.7, "dream")
            mind.save()
    except Exception:
        pass
    after = {
        "hunger": float(state.get("hunger") or 0),
        "energy": float(state.get("energy") or 0),
        "mood": float(state.get("mood") or 0),
        "bond": float(state.get("bond") or 0),
    }
    return {
        "ok": True,
        "text": text,
        "source": source,
        "potency": float(gains.get("potency") or 0),
        "recent_dreams_in_window": recent,
        "gains": gains,
        "before": before,
        "after": after,
        "health": format_health(health),
        "stage": state.get("stage"),
        "generation": state.get("generation"),
        "kind": "deep",
    }

