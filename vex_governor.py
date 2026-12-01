"""Lightweight MOEA/D + AWA-inspired runtime tuner for Vex.

A handful of weight vectors, PBI scalarisation (theta=5.0), neighbourhood
updates, and a small adaptive-weight (AWA-style) adjustment. Tunes snark
(clamped 0.55–0.65), suggestion aggressiveness, health-poll interval and
nag cadence from observed feedback and system health. Affection is fixed
at 1.0 and is never a decision variable.

No heavy solvers. State persists in the encrypted MemoryStore.
"""
from __future__ import annotations

import math
import random
import time
from typing import Any

SNARK_MIN = 0.55
SNARK_MAX = 0.65
AFFECTION = 1.0
THETA = 5.0
N_WEIGHTS = 7
NEIGHBORHOOD = 3
AWA_PERIOD = 8

# Decision vector x in [0,1]^3 maps to the four runtime knobs
# (poll + nag both derive from x[2], scaled by aggressiveness).
POLL_MIN, POLL_MAX = 40.0, 160.0
NAG_MIN, NAG_MAX = 120.0, 900.0


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else hi if v > hi else v


def _simplex_weights(n: int = N_WEIGHTS) -> list[tuple[float, float, float]]:
    # Uniform-ish coverage of a 3-objective simplex.
    pts = [
        (1.0, 0.0, 0.0),
        (0.0, 1.0, 0.0),
        (0.0, 0.0, 1.0),
        (0.5, 0.5, 0.0),
        (0.5, 0.0, 0.5),
        (0.0, 0.5, 0.5),
        (1 / 3, 1 / 3, 1 / 3),
    ]
    return [tuple(w) for w in pts[:n]]  # type: ignore[misc]


def decode(x: list[float]) -> dict[str, float]:
    x0, x1, x2 = (_clamp(float(v), 0.0, 1.0) for v in x)
    snark = SNARK_MIN + (SNARK_MAX - SNARK_MIN) * x0
    agg = x1
    poll = POLL_MIN + (POLL_MAX - POLL_MIN) * x2
    # Lower aggressiveness stretches nag cadence.
    nag = NAG_MIN + (NAG_MAX - NAG_MIN) * (0.55 * x2 + 0.45 * (1.0 - agg))
    return {
        "snark": round(snark, 4),
        "affection": AFFECTION,
        "aggressiveness": round(agg, 4),
        "poll_interval": round(poll, 1),
        "nag_cadence": round(nag, 1),
    }


def encode_from_params(params: dict[str, float]) -> list[float]:
    snark = _clamp(float(params.get("snark") or 0.6), SNARK_MIN, SNARK_MAX)
    x0 = (snark - SNARK_MIN) / (SNARK_MAX - SNARK_MIN)
    x1 = _clamp(float(params.get("aggressiveness") or 0.45), 0.0, 1.0)
    poll = _clamp(float(params.get("poll_interval") or 80.0), POLL_MIN, POLL_MAX)
    x2 = (poll - POLL_MIN) / (POLL_MAX - POLL_MIN)
    return [x0, x1, x2]


def pbi(f: list[float], w: tuple[float, float, float], z: list[float], theta: float = THETA) -> float:
    """Penalty-based boundary intersection. Lower is better."""
    dim = min(len(f), len(w), len(z))
    fn = [float(f[i]) - float(z[i]) for i in range(dim)]
    wn = [max(1e-9, float(w[i])) for i in range(dim)]
    norm = math.sqrt(sum(wi * wi for wi in wn)) or 1.0
    unit = [wi / norm for wi in wn]
    d1 = abs(sum(fn[i] * unit[i] for i in range(dim)))
    residual = [fn[i] - d1 * unit[i] for i in range(dim)]
    d2 = math.sqrt(sum(r * r for r in residual))
    return d1 + theta * d2


class Governor:
    def __init__(self, store: Any | None = None) -> None:
        self.store = store
        self.weights = _simplex_weights()
        self.neighbors = self._build_neighbors()
        self.population = [[0.5, 0.45, 0.4] for _ in self.weights]
        self.ideal = [0.0, 0.0, 0.0]
        self.step_count = 0
        self.active = 6  # the central weight
        self.stats = {
            "replies": 0,
            "ignores": 0,
            "quits": 0,
            "feed_ok": 0,
            "feed_fail": 0,
            "health_stress": 0.0,
            "suggestions": 0,
            "proposal_ok": 0,
            "proposal_fail": 0,
        }
        self._last_suggest_at = 0.0
        self._pending_suggestion = False
        self._last_event_at = time.time()
        self._load()

    def _build_neighbors(self) -> list[list[int]]:
        out: list[list[int]] = []
        for i, wi in enumerate(self.weights):
            dist = []
            for j, wj in enumerate(self.weights):
                d = sum((a - b) ** 2 for a, b in zip(wi, wj))
                dist.append((d, j))
            dist.sort()
            out.append([j for _, j in dist[:NEIGHBORHOOD]])
        return out

    def params(self) -> dict[str, float]:
        return decode(self.population[self.active])

    def apply_to_mind(self, mind: Any) -> None:
        if mind is None:
            return
        try:
            tone = mind.data.setdefault("tone", {})
            p = self.params()
            try:
                import vex_triggers
                tone["snark"] = vex_triggers.adapt_snark(p["snark"], feedback_delta=float(self.stats.get("snark_feedback") or 0.0))
            except Exception:
                tone["snark"] = p["snark"]
            tone["affection"] = AFFECTION
        except Exception:
            pass

    def observe(self, event: str, **info: Any) -> None:
        ev = (event or "").lower().strip()
        if ev in ("reply", "whisper", "chat"):
            self.stats["replies"] = int(self.stats["replies"]) + 1
            self._pending_suggestion = False
        elif ev in ("ignore", "ignored"):
            self.stats["ignores"] = int(self.stats["ignores"]) + 1
        elif ev in ("quit", "quit_pet"):
            self.stats["quits"] = int(self.stats["quits"]) + 1
        elif ev in ("feed", "feed_ok", "feed_success"):
            self.stats["feed_ok"] = int(self.stats["feed_ok"]) + 1
        elif ev in ("feed_fail", "full", "failed_feed"):
            self.stats["feed_fail"] = int(self.stats["feed_fail"]) + 1
        elif ev == "suggest":
            self.stats["suggestions"] = int(self.stats["suggestions"]) + 1
            self._pending_suggestion = True
            self._last_suggest_at = time.time()
        elif ev in ("proposal_ok", "proposal_applied"):
            self.stats["proposal_ok"] = int(self.stats.get("proposal_ok") or 0) + 1
        elif ev in ("proposal_fail", "proposal_failed"):
            self.stats["proposal_fail"] = int(self.stats.get("proposal_fail") or 0) + 1
        health = info.get("health")
        if isinstance(health, dict):
            self.stats["health_stress"] = _health_stress(health)
        self._last_event_at = time.time()
        self._maybe_note_ignore()

    def _maybe_note_ignore(self) -> None:
        if not self._pending_suggestion:
            return
        cadence = self.params()["nag_cadence"]
        if time.time() - self._last_suggest_at >= cadence:
            self.stats["ignores"] = int(self.stats["ignores"]) + 1
            self._pending_suggestion = False

    def live_objectives(self) -> list[float]:
        """[disengagement, annoyance, load] in about [0,1], minimise."""
        r = int(self.stats["replies"])
        ig = int(self.stats["ignores"])
        q = int(self.stats["quits"])
        ok = int(self.stats["feed_ok"])
        fail = int(self.stats["feed_fail"])
        sugg = int(self.stats["suggestions"])
        denom = max(1, r + ig + q)
        diseng = _clamp((ig + 1.5 * q) / denom, 0.0, 1.0)
        # Failed feeds and ignored nags count as friction.
        annoy = _clamp((ig + 0.6 * fail) / max(1, sugg + fail + r), 0.0, 1.0)
        # Slight credit for successful feeding (care is working).
        if ok and not fail:
            annoy *= 0.9
        load = _clamp(float(self.stats.get("health_stress") or 0.0), 0.0, 1.0)
        # Failed code applies are a quiet objective signal, not a nag.
        try:
            import vex_proposals
            st = vex_proposals.proposal_stats()
            pok, pfail = int(st.get("ok") or 0), int(st.get("fail") or 0)
        except Exception:
            pok = int(self.stats.get("proposal_ok") or 0)
            pfail = int(self.stats.get("proposal_fail") or 0)
        if pfail + pok:
            annoy = _clamp(annoy + 0.20 * (pfail / (pfail + pok)), 0.0, 1.0)
        return [diseng, annoy, load]

    def should_suggest(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        p = self.params()
        if now - self._last_suggest_at < p["nag_cadence"]:
            return False
        # Aggressiveness raises the chance; high load lowers it.
        load = float(self.stats.get("health_stress") or 0.0)
        chance = 0.20 + 0.55 * p["aggressiveness"] - 0.35 * load
        return random.random() < _clamp(chance, 0.08, 0.85)

    def poll_interval(self) -> float:
        return self.params()["poll_interval"]

    def nag_cadence(self) -> float:
        return self.params()["nag_cadence"]

    def step(self, objectives: list[float] | None = None, mutate: bool = True) -> dict[str, float]:
        """One MOEA/D update. `objectives` overrides the live estimate (used by tests)."""
        self._maybe_note_ignore()
        f = list(objectives) if objectives is not None else self.live_objectives()
        if len(f) < 3:
            f = (f + [0.0, 0.0, 0.0])[:3]
        for i in range(3):
            self.ideal[i] = min(self.ideal[i], f[i])
        i = self.active if not mutate else random.randrange(len(self.population))
        parent = list(self.population[i])
        child = list(parent)
        if mutate:
            k = random.randrange(3)
            child[k] = _clamp(child[k] + random.uniform(-0.12, 0.12), 0.0, 1.0)
            # light crossover with a neighbour
            j = random.choice(self.neighbors[i])
            if j != i and random.random() < 0.5:
                k2 = random.randrange(3)
                child[k2] = 0.5 * child[k2] + 0.5 * self.population[j][k2]
        child_pbi = pbi(f, self.weights[i], self.ideal)
        # Attribute the current observation to the child if it is no worse
        # than the incumbent under each neighbour's weight.
        for j in self.neighbors[i]:
            inc = pbi(f, self.weights[j], self.ideal)
            # Prefer the child when PBI ties, so the population actually moves
            # during offline / test steps.
            if child_pbi <= inc + 1e-9:
                self.population[j] = list(child)
        self.step_count += 1
        if self.step_count % AWA_PERIOD == 0:
            self._adjust_weights(f)
        self._persist()
        return self.params()

    def _adjust_weights(self, f: list[float]) -> None:
        """AWA-style: boost the lagging objective a little, renormalise."""
        mean = sum(f) / 3.0
        lag = [max(0.0, fi - mean) for fi in f]
        if sum(lag) <= 1e-9:
            return
        bump = [0.15 * (l / sum(lag)) for l in lag]
        new_w = []
        for w in self.weights:
            adj = [max(1e-3, w[k] + bump[k]) for k in range(3)]
            s = sum(adj) or 1.0
            new_w.append((adj[0] / s, adj[1] / s, adj[2] / s))
        self.weights = new_w
        self.neighbors = self._build_neighbors()

    def status_text(self) -> str:
        p = self.params()
        text = (
            f"snark={p['snark']:.2f} (clamped {SNARK_MIN:.2f}-{SNARK_MAX:.2f}), "
            f"affection={AFFECTION:.1f} fixed, "
            f"aggressiveness={p['aggressiveness']:.2f}, "
            f"poll={p['poll_interval']:.0f}s, nag={p['nag_cadence']:.0f}s, "
            f"steps={self.step_count}"
        )
        try:
            import vex_proposals
            st = vex_proposals.proposal_stats()
            pok, pfail = int(st.get("ok") or 0), int(st.get("fail") or 0)
            if pok or pfail:
                text += f", proposals={pok}/{pok + pfail} applied"
        except Exception:
            pass
        return text

    def snapshot(self) -> dict[str, Any]:
        return {
            "params": self.params(),
            "stats": dict(self.stats),
            "steps": self.step_count,
            "objectives": self.live_objectives(),
        }

    def _persist(self) -> None:
        if self.store is None:
            return
        try:
            self.store.set_kv("governor", {
                "population": self.population,
                "weights": [list(w) for w in self.weights],
                "ideal": self.ideal,
                "step_count": self.step_count,
                "active": self.active,
                "stats": self.stats,
                "last_suggest_at": self._last_suggest_at,
            })
        except Exception:
            pass

    def _load(self) -> None:
        if self.store is None:
            return
        try:
            raw = self.store.get_kv("governor")
        except Exception:
            raw = None
        if not isinstance(raw, dict):
            return
        pop = raw.get("population")
        if isinstance(pop, list) and len(pop) == len(self.population):
            self.population = [[_clamp(float(v), 0, 1) for v in row[:3]] for row in pop]
        w = raw.get("weights")
        if isinstance(w, list) and len(w) == len(self.weights):
            self.weights = [tuple(float(x) for x in row[:3]) for row in w]  # type: ignore[misc]
            self.neighbors = self._build_neighbors()
        if isinstance(raw.get("ideal"), list) and len(raw["ideal"]) == 3:
            self.ideal = [float(v) for v in raw["ideal"]]
        self.step_count = int(raw.get("step_count") or 0)
        self.active = int(raw.get("active") or self.active)
        if isinstance(raw.get("stats"), dict):
            self.stats.update(raw["stats"])
        self._last_suggest_at = float(raw.get("last_suggest_at") or 0.0)


def flatten_health(health: dict[str, Any] | None) -> dict[str, Any]:
    """Normalise tools.cached_health() nested snapshots into flat percentages."""
    if not isinstance(health, dict):
        return {}
    ram = health.get("ram") if isinstance(health.get("ram"), dict) else {}
    disk = health.get("disk") if isinstance(health.get("disk"), dict) else {}
    bat = health.get("battery") if isinstance(health.get("battery"), dict) else {}
    up = health.get("uptime") if isinstance(health.get("uptime"), dict) else {}
    cpu = health.get("cpu")
    if cpu is None:
        cpu = health.get("cpu_percent")
    rp = health.get("ram") if not isinstance(health.get("ram"), dict) else ram.get("used_percent")
    if isinstance(health.get("ram"), dict):
        rp = ram.get("used_percent")
    dp = disk.get("used_percent") if disk else health.get("disk")
    return {
        "cpu": cpu,
        "ram": rp,
        "disk": dp,
        "battery": bat.get("percent") if bat else health.get("battery"),
        "charging": bool(bat.get("on_ac") or bat.get("charging") or health.get("charging")),
        "uptime": up.get("human") if up else health.get("uptime"),
    }


def _health_stress(health: dict[str, Any]) -> float:
    flat = flatten_health(health)
    cpu = _safe_float(flat.get("cpu"), 0.0) / 100.0
    ram = _safe_float(flat.get("ram"), 0.0) / 100.0
    disk = _safe_float(flat.get("disk"), 0.0) / 100.0
    batt = flat.get("battery")
    charging = bool(flat.get("charging"))
    batt_s = 0.0
    if batt is not None and not charging:
        try:
            batt_s = max(0.0, (25.0 - float(batt)) / 25.0)
        except (TypeError, ValueError):
            batt_s = 0.0
    return _clamp(0.45 * cpu + 0.25 * ram + 0.15 * disk + 0.15 * batt_s, 0.0, 1.0)


def _safe_float(v: Any, default: float) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default
