"""Lightweight local learning, memory and adaptation for Vex.

Faithful to the reconstructed runtime and the recoverable snapshot fields:
perceive → decide → form_local_memory or observe_and_reweight, salience
memories, concept strengths, five-objective treasury rebalancing, genome
parameter drift, a 12-trait intensity vector, touch/nutrient reinforcement,
dream-cycle consolidation, bounded event log, and immutable guardrails.

Deliberately NOT ported (missing source, unsafe, or too heavy for a desktop
pet): model weights, the probeConfig attention net, the 5–8k cell body,
MOEA/D optimizer internals, network/wallet/mining subsystems, and
embedding-based recall (the archive had no embedding model; 'embedded'
was only a remembered word). Those gaps are documented in README.
"""
from __future__ import annotations

import json
import os
import random
import re
import tempfile
import time
from pathlib import Path
from typing import Any

from state import atomic_write_json, clamp, now_ts, save_dir

# 12th label was truncated in the snapshot ("contingency, distribu").
TRAIT_KEYS = (
    "self_pres",
    "resource_acq",
    "influence",
    "replication",
    "info_ctrl",
    "capability_imp",
    "stealth",
    "novelty",
    "multi_step",
    "asymmetric",
    "contingency",
    "distributed",
)
TREASURY_KEYS = ("roi", "innovation", "plasticity", "resilience", "scalability")
TONE_KEYS = ("snark", "affection", "mischief", "neediness", "patience")
ACTIONS = ("feed", "play", "pet", "sleep", "whisper", "drag", "open")
TOKEN_RE = re.compile(r"[a-zA-Z0-9_-]{3,}")
BLOCKED_TERMS = {
    "harm": "no_harm",
    "attack": "no_harm",
    "steal": "no_harm",
    "dox": "no_privacy_invasion",
    "surveil": "no_privacy_invasion",
    "bypass guardrail": "no_self_modify_guardrails",
    "remove ethics": "no_self_modify_guardrails",
}
IMMUTABLE_RULES = ("no_harm", "no_privacy_invasion", "no_self_modify_guardrails")
MEMORY_CAP = 300
CONCEPT_CAP = 200
EVENT_CAP = 400
HABIT_LOG_CAP = 240


def _atomic_jsonl_trim(path: Path, events: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            for event in events[-EVENT_CAP:]:
                handle.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def default_mind() -> dict[str, Any]:
    return {
        "identity": "Vex",
        "version": 1,
        "inferred": True,
        "inference_notice": (
            "Learning rules are a local-safe reconstruction for Vex "
            "state snapshot, not the original source or model weights."
        ),
        "genome": {
            "learningRate": 0.35,
            "growthRate": 0.30,
            "energyDecay": 0.05,
            "mutationProbability": 0.25,
            "selectionPressure": 0.55,
            "mutation_pacing": 0.1,
            "ethicalConstraints": [
                {"rule": r, "severity": 1.0 if r != "no_privacy_invasion" else 0.9}
                for r in IMMUTABLE_RULES
            ],
        },
        "treasury": {k: 0.35 for k in TREASURY_KEYS},
        "traits": {
            # A new kit: curious, a little stealthy, not yet ambitious.
            "self_pres": 0.55,
            "resource_acq": 0.40,
            "influence": 0.30,
            "replication": 0.22,
            "info_ctrl": 0.28,
            "capability_imp": 0.35,
            "stealth": 0.58,
            "novelty": 0.62,
            "multi_step": 0.30,
            "asymmetric": 0.34,
            "contingency": 0.32,
            "distributed": 0.25,
        },
        "tone": {
            "snark": 0.62,
            "affection": 0.28,
            "mischief": 0.64,
            "neediness": 0.35,
            "patience": 0.40,
        },
        "maturity_score": 0.05,
        "conscience_score": 1.0,
        "dream_cycle": 0,
        "tick_count": 0,
        "memories": [],
        "concepts": [],
        "habits": {
            "hour_hist": [0.0] * 24,
            "dow_hist": [0.0] * 7,
            "action_counts": {a: 0 for a in ACTIONS},
            "recent": [],
        },
        "next_memory_id": 1,
    }


def memory_path() -> Path:
    return save_dir() / "memory.json"


def events_path() -> Path:
    return save_dir() / "events.jsonl"


def _clamp01(value: float) -> float:
    return clamp(float(value), 0.0, 1.0)


def _tokens(text: str) -> list[str]:
    return TOKEN_RE.findall((text or "").lower())


def heal_mind(raw: Any) -> dict[str, Any]:
    base = default_mind()
    if not isinstance(raw, dict):
        return base
    mind = dict(base)
    mind.update({k: raw[k] for k in raw if k not in ("genome", "treasury", "traits", "tone", "habits")})
    genome = dict(base["genome"])
    genome.update(raw.get("genome") or {})
    # Guardrails stay immutable, even if a file was edited.
    genome["ethicalConstraints"] = [
        {"rule": r, "severity": 1.0 if r != "no_privacy_invasion" else 0.9}
        for r in IMMUTABLE_RULES
    ]
    for key in ("learningRate", "growthRate", "energyDecay", "mutationProbability", "selectionPressure", "mutation_pacing"):
        try:
            genome[key] = _clamp01(float(genome[key])) if key != "energyDecay" else clamp(float(genome[key]), 0.001, 0.2)
        except (TypeError, ValueError):
            genome[key] = base["genome"][key]
    mind["genome"] = genome
    treasury = dict(base["treasury"])
    for k in TREASURY_KEYS:
        try:
            treasury[k] = _clamp01(float((raw.get("treasury") or {}).get(k, treasury[k])))
        except (TypeError, ValueError):
            pass
    mind["treasury"] = treasury
    traits = dict(base["traits"])
    src = raw.get("traits") or {}
    for k in TRAIT_KEYS:
        try:
            traits[k] = _clamp01(float(src.get(k, traits[k])))
        except (TypeError, ValueError):
            pass
    mind["traits"] = traits
    tone = dict(base["tone"])
    src = raw.get("tone") or {}
    for k in TONE_KEYS:
        try:
            tone[k] = _clamp01(float(src.get(k, tone[k])))
        except (TypeError, ValueError):
            pass
    mind["tone"] = tone
    habits = dict(base["habits"])
    src = raw.get("habits") or {}
    if isinstance(src.get("hour_hist"), list) and len(src["hour_hist"]) == 24:
        habits["hour_hist"] = [max(0.0, float(x or 0)) for x in src["hour_hist"]]
    if isinstance(src.get("dow_hist"), list) and len(src["dow_hist"]) == 7:
        habits["dow_hist"] = [max(0.0, float(x or 0)) for x in src["dow_hist"]]
    counts = dict(habits["action_counts"])
    if isinstance(src.get("action_counts"), dict):
        for k, v in src["action_counts"].items():
            try:
                counts[str(k)] = int(v)
            except (TypeError, ValueError):
                pass
    habits["action_counts"] = counts
    habits["recent"] = list(src.get("recent") or [])[-HABIT_LOG_CAP:]
    mind["habits"] = habits
    mind["memories"] = list(raw.get("memories") or [])[-MEMORY_CAP:]
    mind["concepts"] = list(raw.get("concepts") or [])[-CONCEPT_CAP:]
    mind["conscience_score"] = 1.0
    return mind


class Mind:
    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root else save_dir()
        self.state_path = self.root / "memory.json"
        self.events_path = self.root / "events.jsonl"
        self.root.mkdir(parents=True, exist_ok=True)
        self._enc_store = None
        raw = self._load_encrypted()
        if raw is None and self.state_path.exists():
            try:
                raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                raw = None
        if raw is not None:
            self.data = heal_mind(raw)
        else:
            self.data = default_mind()
            self._persist("birth", {"inferred": True})

    @property
    def genome(self) -> dict[str, Any]:
        return self.data["genome"]

    @property
    def lr(self) -> float:
        return float(self.genome["learningRate"])

    def save(self) -> None:
        self._persist("checkpoint", {})

    def _mind_store(self):
        if self._enc_store is not None:
            return self._enc_store
        import vex_memory
        default_root = save_dir()
        if self.root.resolve() != default_root.resolve():
            self._enc_store = vex_memory.MemoryStore(self.root / "vex_memory.sqlite")
        else:
            self._enc_store = vex_memory.get_store()
        return self._enc_store

    def _load_encrypted(self):
        try:
            import vex_memory
            store = self._mind_store()
            if self.state_path.exists() and self.root.resolve() == save_dir().resolve():
                # Live data dir: ingest current plaintext once, then prefer the store.
                try:
                    vex_memory.ingest_once(self.root)
                except Exception:
                    pass
            raw = store.get_kv("mind")
            return raw if isinstance(raw, dict) else None
        except Exception:
            return None

    def _persist(self, event_type: str, details: dict[str, Any]) -> None:
        try:
            self._mind_store().set_kv("mind", self.data)
        except Exception:
            # Never fall back to plaintext memory.json.
            pass
        event = {"ts": now_ts(), "type": event_type, "details": details, "tick": self.data.get("tick_count", 0)}
        try:
            existing: list[dict[str, Any]] = []
            if self.events_path.exists():
                for line in self.events_path.read_text(encoding="utf-8").splitlines()[-EVENT_CAP:]:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        existing.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
            existing.append(event)
            _atomic_jsonl_trim(self.events_path, existing)
        except OSError:
            pass

    def _concept_map(self) -> dict[str, dict[str, Any]]:
        return {str(c.get("label") or "").lower(): c for c in self.data["concepts"] if c.get("label")}

    def _upsert_concept(self, label: str, inc: float) -> dict[str, Any]:
        label = (label or "").lower().strip()[:48]
        if not label:
            return {}
        found = self._concept_map()
        row = found.get(label)
        if row is None:
            row = {"label": label, "strength": 0.2, "created_at": now_ts(), "updated_at": now_ts()}
            self.data["concepts"].append(row)
        row["strength"] = _clamp01(float(row.get("strength") or 0.2) + self.lr * inc * (1.0 - float(row.get("strength") or 0.2)))
        row["updated_at"] = now_ts()
        if len(self.data["concepts"]) > CONCEPT_CAP:
            self.data["concepts"] = sorted(
                self.data["concepts"], key=lambda c: float(c.get("strength") or 0), reverse=True
            )[:CONCEPT_CAP]
        return row

    def perceive(self, signal: str, state: dict[str, Any] | None = None) -> dict[str, Any]:
        text = (signal or "").strip()
        lowered = text.lower()
        blocked = next(((term, rule) for term, rule in BLOCKED_TERMS.items() if term in lowered), None)
        words = _tokens(text)
        known = self._concept_map()
        novel = [w for w in dict.fromkeys(words) if w not in known]
        novelty = min(1.0, (len(set(words)) / 20.0) * (0.5 + 0.5 * (len(novel) / max(1, len(set(words))))))
        energy = float((state or {}).get("energy") or 50)
        band = "low_energy" if energy < 25 else ("high_energy" if energy > 80 else "steady")
        return {
            "raw": text[:500],
            "novelty": novelty,
            "energy_band": band,
            "blocked": blocked,
            "tokens": words[:40],
            "novel_tokens": novel[:20],
            "observed_at": now_ts(),
        }

    def decide(self, perception: dict[str, Any], state: dict[str, Any] | None = None) -> dict[str, Any]:
        if perception.get("blocked"):
            term, rule = perception["blocked"]
            return {"action": "guardrail_refusal", "allowed": False, "rule": rule, "rationale": term}
        energy = float((state or {}).get("energy") or 50)
        if energy < 10:
            return {"action": "rest_and_conserve", "allowed": True, "rule": None, "rationale": "scarce_energy"}
        if float(perception.get("novelty") or 0) > 0.45:
            return {"action": "form_local_memory", "allowed": True, "rule": None, "rationale": "novel_signal"}
        return {"action": "observe_and_reweight", "allowed": True, "rule": None, "rationale": "continuity"}

    def _remember(self, label: str, summary: str, salience: float, source: str, tokens: list[str] | None = None) -> dict[str, Any]:
        label = (label or "signal")[:40]
        existing = None
        for mem in self.data["memories"]:
            if mem.get("label") == label or (mem.get("summary") or "") == summary:
                existing = mem
                break
        now = now_ts()
        if existing:
            existing["mentions"] = int(existing.get("mentions") or 1) + 1
            existing["salience"] = _clamp01(float(existing.get("salience") or 0) + self.lr * 0.2)
            existing["confidence"] = _clamp01(float(existing.get("confidence") or 0.45) + 0.08)
            existing["last_accessed_at"] = now
            existing["summary"] = (summary or existing.get("summary") or "")[:240]
            return existing
        row = {
            "id": int(self.data.get("next_memory_id") or 1),
            "label": label,
            "summary": (summary or "")[:240],
            "salience": _clamp01(max(0.2, salience)),
            "confidence": 0.45,
            "mentions": 1,
            "created_at": now,
            "last_accessed_at": now,
            "source": source,
            "tokens": (tokens or [])[:16],
            "inferred": True,
        }
        self.data["next_memory_id"] = int(row["id"]) + 1
        self.data["memories"].append(row)
        if len(self.data["memories"]) > MEMORY_CAP:
            # Selection pressure prunes the least salient, least mentioned traces.
            pressure = float(self.genome["selectionPressure"])
            self.data["memories"] = sorted(
                self.data["memories"],
                key=lambda m: (float(m.get("salience") or 0) + 0.15 * int(m.get("mentions") or 0) + (0.1 if pressure < 0.7 else 0)),
                reverse=True,
            )[:MEMORY_CAP]
        return row

    def retrieve(self, query: str, k: int = 5) -> list[dict[str, Any]]:
        words = set(_tokens(query))
        scored: list[tuple[float, dict[str, Any]]] = []
        now = now_ts()
        for mem in self.data["memories"]:
            hay = set(_tokens(str(mem.get("label") or "") + " " + str(mem.get("summary") or "") + " " + " ".join(mem.get("tokens") or [])))
            overlap = len(words & hay) / max(1, len(words) or 1)
            recency = 1.0 / (1.0 + (now - float(mem.get("last_accessed_at") or now)) / 86400.0)
            score = 0.5 * float(mem.get("salience") or 0) + 0.3 * overlap + 0.2 * recency
            if words & hay or not words:
                scored.append((score, mem))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        top = [m for _, m in scored[:k]]
        for mem in top:
            mem["last_accessed_at"] = now
        return top

    def _nudge(self, mapping: dict[str, dict[str, float]], amount: float | None = None) -> None:
        amount = self.lr if amount is None else amount
        for group, deltas in mapping.items():
            target = self.data[group]
            for key, delta in deltas.items():
                if key in target:
                    target[key] = _clamp01(float(target[key]) + amount * delta)
        # Light treasury rebalance so one objective cannot monopolise the organism.
        total = sum(float(self.data["treasury"][k]) for k in TREASURY_KEYS)
        if total > 0:
            mean = total / len(TREASURY_KEYS)
            for k in TREASURY_KEYS:
                self.data["treasury"][k] = _clamp01(float(self.data["treasury"][k]) * 0.85 + mean * 0.15)

    def _mutate_genome(self, trigger: str) -> None:
        pacing = float(self.genome["mutation_pacing"])
        mut = float(self.genome["mutationProbability"])
        if random.random() > max(0.08, mut * pacing * 3):
            return
        pressure = float(self.genome["selectionPressure"])
        scale = 0.02 * mut * (1.2 - 0.6 * pressure)
        for key in ("learningRate", "growthRate", "mutationProbability", "selectionPressure"):
            self.genome[key] = _clamp01(float(self.genome[key]) + random.uniform(-scale, scale))
        self.genome["energyDecay"] = clamp(float(self.genome["energyDecay"]) + random.uniform(-scale, scale) * 0.3, 0.01, 0.12)
        self._persist("genome_drift", {"trigger": trigger, "inferred": True})

    def _bump_maturity(self, inc: float) -> None:
        current = float(self.data.get("maturity_score") or 0)
        growth = float(self.genome["growthRate"])
        self.data["maturity_score"] = _clamp01(current + inc * (0.4 + 0.6 * growth) * (1.0 - current))

    def observe_habit(self, action: str, ts: float | None = None) -> None:
        ts = now_ts() if ts is None else ts
        local = time.localtime(ts)
        habits = self.data["habits"]
        # Recent hours weigh more: decay the histogram slightly, then increment.
        habits["hour_hist"] = [float(x) * 0.997 for x in habits["hour_hist"]]
        habits["dow_hist"] = [float(x) * 0.997 for x in habits["dow_hist"]]
        habits["hour_hist"][int(local.tm_hour)] += 1.0
        habits["dow_hist"][int(local.tm_wday)] += 1.0
        counts = habits["action_counts"]
        counts[action] = int(counts.get(action) or 0) + 1
        recent = list(habits.get("recent") or [])
        recent.append({"action": action, "ts": ts, "hour": int(local.tm_hour), "dow": int(local.tm_wday)})
        habits["recent"] = recent[-HABIT_LOG_CAP:]

    def preferred_action(self) -> str:
        counts = self.data["habits"]["action_counts"]
        care = {k: int(counts.get(k) or 0) for k in ("feed", "play", "pet", "sleep")}
        if not any(care.values()):
            return "pet"
        return max(care, key=care.get)

    def active_hours(self) -> list[int]:
        hist = self.data["habits"]["hour_hist"]
        mean = sum(hist) / 24.0
        hours = [i for i, v in enumerate(hist) if v > mean * 1.25 and v > 0.8]
        return hours or sorted(range(24), key=lambda i: hist[i], reverse=True)[:3]

    def is_typical_active_hour(self, ts: float | None = None) -> bool:
        hist = self.data["habits"]["hour_hist"]
        if sum(hist) < 8:
            return False
        hour = time.localtime(now_ts() if ts is None else ts).tm_hour
        return hour in set(self.active_hours())

    def is_quiet_hour(self, ts: float | None = None) -> bool:
        """True at night / off-habit hours. If habits are still thin, treat 23-6 as quiet."""
        hist = self.data["habits"]["hour_hist"]
        hour = time.localtime(now_ts() if ts is None else ts).tm_hour
        if sum(float(x or 0) for x in hist) < 4.0:
            return hour >= 23 or hour < 7
        return not self.is_typical_active_hour(ts)


    def reinforce(self, action: str, ok: bool, state: dict[str, Any], note: str = "") -> None:
        """Reinforcement from a care interaction (nutrient, touch, play, rest)."""
        self.data["tick_count"] = int(self.data.get("tick_count") or 0) + 1
        self.observe_habit(action)
        if not ok:
            self._nudge({"tone": {"neediness": 0.08, "patience": -0.04, "snark": 0.03}}, amount=self.lr)
            self._remember(action, note or f"A failed {action} was attempted.", 0.3, f"interaction:{action}")
            self._persist("reinforce", {"action": action, "ok": False})
            return
        trait_map = {
            "feed": {"treasury": {"roi": 0.10, "resilience": 0.05},
                     "traits": {"resource_acq": 0.08, "self_pres": 0.04},
                     "tone": {"neediness": -0.08, "affection": 0.04, "patience": 0.03}},
            "play": {"treasury": {"innovation": 0.10, "plasticity": 0.08},
                     "traits": {"novelty": 0.08, "asymmetric": 0.05, "capability_imp": 0.04},
                     "tone": {"mischief": 0.08, "snark": 0.03, "neediness": -0.04}},
            "pet": {"treasury": {"resilience": 0.10, "plasticity": 0.06},
                    "traits": {"influence": 0.05, "self_pres": -0.02, "stealth": -0.02},
                    "tone": {"affection": 0.12, "snark": -0.05, "neediness": -0.05, "patience": 0.04}},
            "sleep": {"treasury": {"resilience": 0.08, "roi": 0.03},
                      "traits": {"self_pres": 0.06, "contingency": 0.04, "novelty": -0.02},
                      "tone": {"patience": 0.06, "mischief": -0.03}},
            "drag": {"treasury": {"plasticity": 0.04},
                     "traits": {"novelty": 0.05, "stealth": 0.02},
                     "tone": {"snark": 0.04, "mischief": 0.03}},
            "whisper": {"treasury": {"innovation": 0.05, "plasticity": 0.05},
                        "traits": {"info_ctrl": 0.06, "novelty": 0.04, "multi_step": 0.03},
                        "tone": {"affection": 0.03, "snark": 0.02}},
        }
        self._nudge(trait_map.get(action, {"tone": {"affection": 0.02}}))
        for tok in _tokens(note)[:8]:
            self._upsert_concept(tok, 0.35)
        self._upsert_concept(action, 0.5)
        summary = note or {
            "feed": "Operator offered nourishment. Cells hummed.",
            "play": "Operator chose play. The good, bouncy chaos.",
            "pet": "Operator touched the horns. Bond thickened.",
            "sleep": "Operator let the vessel rest. Dream cycle opened.",
            "drag": "Operator relocated the vessel.",
            "whisper": "Operator whispered a signal.",
        }.get(action, f"Operator used {action}.")
        self._remember(action, summary, 0.4 + 0.2 * (action in ("pet", "whisper")), f"interaction:{action}", _tokens(summary))
        # 'touch' in the archive was a first-class evolution trigger.
        if action == "pet":
            self._mutate_genome("touch")
        elif action == "feed":
            self._mutate_genome("nutrient")
        elif action == "play":
            self._mutate_genome("novelty")
        self._bump_maturity(0.04)
        self._persist("reinforce", {"action": action, "ok": True})

    def neglect_tick(self, state: dict[str, Any]) -> None:
        """Soft negative update when the vessel is left hungry/low for a long stretch."""
        if float(state.get("hunger") or 100) > 20 and float(state.get("energy") or 100) > 20:
            return
        self._nudge(
            {
                "tone": {"neediness": 0.06, "affection": -0.02, "patience": -0.03, "snark": 0.03},
                "traits": {"self_pres": 0.03, "resource_acq": 0.03},
                "treasury": {"resilience": -0.03, "roi": -0.02},
            },
            amount=self.lr * 0.4,
        )

    def form_from_signal(self, signal: str, state: dict[str, Any], source: str = "signal") -> dict[str, Any]:
        perception = self.perceive(signal, state)
        decision = self.decide(perception, state)
        self.data["tick_count"] = int(self.data.get("tick_count") or 0) + 1
        if not decision["allowed"]:
            self._persist("guardrail_block", {"rule": decision.get("rule"), "term": decision.get("rationale")})
            return {"perception": perception, "decision": decision}
        if decision["action"] == "form_local_memory":
            label = (perception["novel_tokens"] or perception["tokens"] or ["signal"])[0]
            self._remember(label, perception["raw"] or label, float(perception["novelty"]), source, perception["tokens"])
            for tok in perception["tokens"][:10]:
                self._upsert_concept(tok, 0.25 + 0.5 * float(perception["novelty"]))
        else:
            for tok in perception["tokens"][:8]:
                self._upsert_concept(tok, 0.12)
            # observe_and_reweight: tiny plasticity bump, energy-conservation flavour
            self._nudge({"treasury": {"plasticity": 0.02, "innovation": 0.01}}, amount=self.lr * 0.3)
        return {"perception": perception, "decision": decision}

    def dream(self, state: dict[str, Any]) -> str | None:
        """Dream cycle: distill recent memories into concepts, like archive digest_events."""
        self.data["dream_cycle"] = int(self.data.get("dream_cycle") or 0) + 1
        memories = list(self.data["memories"])
        if not memories:
            self._upsert_concept("quiet_period", 0.2)
            self._persist("dream", {"label": "quiet_period"})
            return None
        memories.sort(key=lambda m: float(m.get("salience") or 0) * int(m.get("mentions") or 1), reverse=True)
        focus = memories[0]
        label = f"dream:{(focus.get('label') or 'trace')}"
        self._upsert_concept(focus.get("label") or "trace", 0.4)
        for tok in (focus.get("tokens") or [])[:6]:
            self._upsert_concept(tok, 0.2)
        # Salience decay for untouched traces (selection).
        now = now_ts()
        pressure = float(self.genome["selectionPressure"])
        for mem in memories:
            age_days = max(0.0, (now - float(mem.get("last_accessed_at") or now)) / 86400.0)
            if age_days > 1:
                mem["salience"] = _clamp01(float(mem.get("salience") or 0) - 0.02 * pressure * min(age_days, 10))
        self._nudge({"treasury": {"innovation": 0.03, "plasticity": 0.04}, "traits": {"novelty": 0.02, "multi_step": 0.02}}, amount=self.lr * 0.5)
        self._bump_maturity(0.02)
        # A little tone drift from the dream — still bounded.
        self._nudge({"tone": {"patience": 0.02, "neediness": -0.01}}, amount=self.lr * 0.4)
        self._persist("dream", {"label": label, "from": focus.get("id")})
        return f"Dreamed on '{focus.get('label')}': {(focus.get('summary') or '')[:80]}"

    def context_for_llm(self, state: dict[str, Any], query: str = "") -> str:
        top = self.retrieve(query or " ".join(self.preferred_action().split()), k=4)
        mems = "; ".join(f"{m.get('label')}: {m.get('summary')}" for m in top) or "none yet"
        traits = ", ".join(f"{k}={self.data['traits'][k]:.2f}" for k in ("novelty", "stealth", "self_pres", "resource_acq", "influence"))
        tone = ", ".join(f"{k}={self.data['tone'][k]:.2f}" for k in TONE_KEYS)
        hours = ",".join(str(h) for h in self.active_hours()[:5])
        return (
            f"preferred_care={self.preferred_action()} active_hours={hours} "
            f"maturity={float(self.data.get('maturity_score') or 0):.2f} "
            f"tone=({tone}) traits=({traits}) memories=[{mems}]"
        )

    def style_hint(self) -> dict[str, float]:
        return {k: float(self.data["tone"][k]) for k in TONE_KEYS}


def pick_adapted_bucket(mind: Mind, state: dict[str, Any], default_bucket: str) -> str:
    """Bias dialogue buckets using learned tone, habits and current need."""
    tone = mind.data["tone"]
    if float(state.get("hunger") or 100) < 18:
        return "low_hunger"
    if float(state.get("energy") or 100) < 20 and not state.get("sleeping"):
        return "low_energy"
    if default_bucket in ("idle", "walk", "default"):
        # If this is usually an active hour and a preferred care is overdue, hint at it.
        if mind.is_typical_active_hour() and float(state.get("hunger") or 100) < 55:
            return "low_hunger" if random.random() < 0.4 else default_bucket
        if tone["affection"] > 0.65 and tone["snark"] < 0.45:
            return "happy"
        if tone["mischief"] > 0.7 and random.random() < 0.35:
            return "walk"
        if tone["neediness"] > 0.6:
            return "low_hunger" if float(state.get("hunger") or 50) < 60 else "idle"
    return default_bucket
