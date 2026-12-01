"""Weightless swimming locomotion with Portia-style stalking behaviour.

Default motion is inertial drift in the work area: very low damping,
gentle velocity easing (no sudden starts), a slow body bob/roll that
banks into turns, and tentacle stroke-cycle hooks for the renderer.
Cursor tracking still stalks, but by gliding. A pounce is a brief
tentacle-thrust burst followed by a glide-out. Pure arithmetic; the
pet window never captures clicks outside itself, and every position is
clamped to the work area.
"""
from __future__ import annotations

import json
import math
import random
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

# State durations in seconds (min, max).
DURATIONS = {
    "idle": (2.4, 6.5),
    "watch": (0.7, 2.0),
    "sway": (1.0, 2.4),
    "stalk_burst": (0.55, 1.15),   # accelerate / stroke toward prey
    "stalk_freeze": (0.8, 2.2),    # coast — still drifting, no new thrust
    "detour": (0.55, 1.15),
    "crouch": (0.28, 0.50),        # coil / gather for a thrust
    "leap": (0.32, 0.55),          # tentacle-thrust burst
    "land": (0.55, 1.05),          # glide-out
    "zero_g": (20.0, 40.0),        # weightless drift, incl. ease in/out
}

POSE_FOR = {
    "idle": "hover",
    "watch": "think",
    "sway": "hover",
    "stalk_burst": "walk",
    "stalk_freeze": "hover",
    "detour": "walk",
    "crouch": "crouch",
    "leap": "leap",
    "land": "land",
    "zero_g": "float",
}

POUNCE_MIN = 90.0
POUNCE_MAX = 280.0
CRUISE_SPEED = 92.0          # px/s, eased toward, never jumped to
THRUST_SPEED = 280.0
IDLE_DRIFT = 11.0
DAMPING = 0.14               # 1/s — very low; a coast lasts several seconds
EASE_TAU = 0.55              # seconds to approach desired cruise velocity
THRUST_TAU = 0.16
BOB_AMP = 2.4
BOB_FREQ = 0.85
ROLL_TAU = 0.40
MAX_ACCEL = 420.0            # px/s^2 soft cap so a tick cannot lurch


@dataclass
class Settings:
    """Live-tunable movement parameters. Module-level aliases stay in sync."""
    pounce_min: float = 90.0
    pounce_max: float = 280.0
    cruise_speed: float = 92.0
    thrust_speed: float = 280.0
    idle_drift: float = 11.0
    damping: float = 0.14
    ease_tau: float = 0.55
    thrust_tau: float = 0.16
    bob_amp: float = 2.4
    bob_freq: float = 0.85
    roll_tau: float = 0.40
    max_accel: float = 420.0
    trail_amp: float = 0.22
    trail_freq: float = 0.45
    mode: str = "smooth"
    zero_g_idle_s: float = 1800.0


MODE_SMOOTH = "smooth"
MODE_ERRATIC = "erratic"
MODES = (MODE_SMOOTH, MODE_ERRATIC)
EYE_TINT_ERRATIC = "#FF0000"
EYE_TINT_DEFAULT = ""
CPU_HIGH_PCT = 80.0
ERRATIC_SPEED_FACTOR = 1.55
ERRATIC_SPEED_FACTOR_GENTLE = 1.15
ERRATIC_JITTER_AMP = 85.0
ERRATIC_JITTER_GENTLE = 28.0
ERRATIC_BURST_CHANCE = 0.10
ZERO_G_SPEED = 22.0
ZERO_G_BOB_AMP = 6.0
ZERO_G_BOB_FREQ = 0.28
ZERO_G_BOUNCE = 0.88
ZERO_G_EASE_FRAC = 0.18
ZERO_G_IDLE_CHANCE = 0.28

SETTINGS = Settings()

_SETTING_ALIASES = {
    "POUNCE_MIN": "pounce_min",
    "POUNCE_MAX": "pounce_max",
    "CRUISE_SPEED": "cruise_speed",
    "THRUST_SPEED": "thrust_speed",
    "IDLE_DRIFT": "idle_drift",
    "DAMPING": "damping",
    "EASE_TAU": "ease_tau",
    "THRUST_TAU": "thrust_tau",
    "BOB_AMP": "bob_amp",
    "BOB_FREQ": "bob_freq",
    "ROLL_TAU": "roll_tau",
    "MAX_ACCEL": "max_accel",
    "TRAIL_AMP": "trail_amp",
    "TRAIL_FREQ": "trail_freq",
}


def _refresh_aliases() -> None:
    g = globals()
    for alias, attr in _SETTING_ALIASES.items():
        g[alias] = getattr(SETTINGS, attr)


_DEFAULT_VALUES = {
    "pounce_min": 90.0,
    "pounce_max": 280.0,
    "cruise_speed": 92.0,
    "thrust_speed": 280.0,
    "idle_drift": 11.0,
    "damping": 0.14,
    "ease_tau": 0.55,
    "thrust_tau": 0.16,
    "bob_amp": 2.4,
    "bob_freq": 0.85,
    "roll_tau": 0.40,
    "max_accel": 420.0,
    "trail_amp": 0.22,
    "trail_freq": 0.45,
    "zero_g_idle_s": 1800.0,
}

# Inclusive sane bounds. apply_settings never writes outside these.
BOUNDS: dict[str, tuple[float, float]] = {
    "pounce_min": (40.0, 200.0),
    "pounce_max": (80.0, 500.0),
    "cruise_speed": (40.0, 180.0),
    "thrust_speed": (120.0, 420.0),
    "idle_drift": (3.0, 30.0),
    "damping": (0.04, 0.40),
    "ease_tau": (0.20, 1.40),
    "thrust_tau": (0.06, 0.40),
    "bob_amp": (0.4, 6.0),
    "bob_freq": (0.30, 1.60),
    "roll_tau": (0.15, 1.00),
    "max_accel": (200.0, 700.0),
    "trail_amp": (0.08, 0.55),
    "trail_freq": (0.20, 0.90),
    "zero_g_idle_s": (0.0, 21600.0),
}

SPEED_STEP = 0.15
TRAIL_STEP = 0.20
_KV = "movement_settings"


def _clamp_value(attr: str, value: float) -> float:
    pair = BOUNDS.get(attr)
    v = float(value)
    if not pair:
        return v
    lo, hi = pair
    return min(float(hi), max(float(lo), v))


def _resolve_attr(name: str) -> str:
    key = str(name or "").strip()
    return _SETTING_ALIASES.get(key) or _SETTING_ALIASES.get(key.upper()) or key


def normalize_mode(value: Any) -> str:
    raw = str(value or "").strip().lower().replace("_", " ").replace("-", " ")
    if raw in {MODE_ERRATIC, "mesh monkeys", "mesh monkey", "dash", "erratic dash"}:
        return MODE_ERRATIC
    return MODE_SMOOTH


def current_mode() -> str:
    return normalize_mode(getattr(SETTINGS, "mode", MODE_SMOOTH))


def is_erratic() -> bool:
    return current_mode() == MODE_ERRATIC


def parse_mode_trigger(text: str) -> str | None:
    """Return smooth/erratic when the chat line names a mode, else None.

    Case-insensitive substring match. If both phrases appear, the later one wins.
    """
    low = str(text or "").lower()
    i_mesh = low.rfind("mesh monkeys")
    i_calm = low.rfind("calm core")
    if i_mesh < 0 and i_calm < 0:
        return None
    if i_mesh > i_calm:
        return MODE_ERRATIC
    return MODE_SMOOTH


def cpu_is_high(health: Any | None = None) -> bool:
    if health is None:
        try:
            import tools
            health = tools.cached_health()
        except Exception:
            return False
    if not isinstance(health, dict):
        return False
    cpu = health.get("cpu_percent")
    if cpu is None:
        cpu = health.get("cpu")
    try:
        return float(cpu) >= CPU_HIGH_PCT
    except (TypeError, ValueError):
        return False


def eye_tint(*, sleeping: bool = False) -> str:
    """Red lens tint while Mesh Monkeys is live and the pet is awake."""
    if sleeping or not is_erratic():
        return EYE_TINT_DEFAULT
    return EYE_TINT_ERRATIC


def schedule_visual_refresh(app: Any | None) -> None:
    """Apply eye/mode visuals on the Tk thread. No-op without a root."""
    if app is None:
        return
    root = getattr(app, "root", None)
    if root is None or not hasattr(root, "after"):
        return

    def _go() -> None:
        try:
            redraw = getattr(app, "redraw", None)
            if callable(redraw):
                redraw(force=True)
        except Exception:
            pass

    try:
        root.after(0, _go)
    except Exception:
        pass


def snapshot() -> dict[str, Any]:
    data = {name: float(getattr(SETTINGS, name)) for name in _DEFAULT_VALUES}
    data["mode"] = current_mode()
    return data


_PATH_OVERRIDE: Path | None = None


def _settings_path() -> Path:
    if _PATH_OVERRIDE is not None:
        return Path(_PATH_OVERRIDE)
    try:
        import state as st
        return Path(st.save_dir()) / "movement_settings.json"
    except Exception:
        return Path.home() / "movement_settings.json"


def save_settings(store: Any | None = None) -> None:
    data = snapshot()
    if store is not None:
        try:
            store.set_kv(_KV, data)
        except Exception:
            pass
    try:
        path = _settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


def load_persisted(store: Any | None = None) -> Settings:
    """Restore the operator's last saved settings. Never invents a new gait."""
    data: dict[str, Any] = {}
    if store is not None:
        try:
            raw = store.get_kv(_KV, {}) or {}
            if isinstance(raw, dict):
                data.update(raw)
        except Exception:
            pass
    if not data:
        try:
            path = _settings_path()
            if path.exists():
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    data.update(raw)
        except Exception:
            pass
    if data:
        apply_settings(data, persist=False, store=store)
    return SETTINGS


def apply_settings(updates: dict | None = None, *, persist: bool | None = None,
                   store: Any | None = None, **kwargs) -> Settings:
    """Update SETTINGS, clamp to sane bounds, and persist operator changes.

    Never invoked by the motion tick. Unknown keys are ignored. Pass
    persist=False to preview or to restore from disk without rewriting.
    A no-arg call only refreshes aliases and does not persist.
    """
    payload = {**(updates or {}), **kwargs}
    if not payload:
        _refresh_aliases()
        return SETTINGS
    for key, value in payload.items():
        attr = _resolve_attr(key)
        if attr == "mode":
            SETTINGS.mode = normalize_mode(value)
            continue
        if not hasattr(SETTINGS, attr) or attr == "mode":
            continue
        try:
            setattr(SETTINGS, attr, _clamp_value(attr, float(value)))
        except (TypeError, ValueError):
            continue
    _refresh_aliases()
    if persist is None:
        persist = True
    if persist:
        save_settings(store)
    return SETTINGS


def reset_settings(*, store: Any | None = None, persist: bool = True) -> Settings:
    """Restore factory motion parameters, including smooth glide."""
    payload = dict(_DEFAULT_VALUES)
    payload["mode"] = MODE_SMOOTH
    return apply_settings(payload, persist=persist, store=store)


def nudge(action: str, *, store: Any | None = None) -> dict[str, Any]:
    """Operator-only speed/trail tweak. Never called on a timer."""
    verb = (action or "").strip().lower().replace("_", " ")
    if verb in {"reset", "reset movement", "default", "defaults"}:
        reset_settings(store=store)
        return {
            "ok": True,
            "action": "reset",
            "settings": snapshot(),
            "message": (
                f"Movement reset to factory: cruise {SETTINGS.cruise_speed:.0f}, "
                f"trail {SETTINGS.trail_amp:.2f}."
            ),
        }
    if verb in {"faster", "speed up", "quicker"}:
        apply_settings({
            "cruise_speed": SETTINGS.cruise_speed * (1.0 + SPEED_STEP),
            "thrust_speed": SETTINGS.thrust_speed * (1.0 + SPEED_STEP),
        }, store=store)
        return {
            "ok": True,
            "action": "faster",
            "settings": snapshot(),
            "message": f"A bit quicker. Cruise is {SETTINGS.cruise_speed:.0f}.",
        }
    if verb in {"slower", "slow down", "slower please"}:
        apply_settings({
            "cruise_speed": SETTINGS.cruise_speed * (1.0 - SPEED_STEP),
            "thrust_speed": SETTINGS.thrust_speed * (1.0 - SPEED_STEP),
        }, store=store)
        return {
            "ok": True,
            "action": "slower",
            "settings": snapshot(),
            "message": f"Easing off. Cruise is {SETTINGS.cruise_speed:.0f}.",
        }
    if verb in {"trail longer", "longer trail", "trail long"}:
        apply_settings({"trail_amp": SETTINGS.trail_amp * (1.0 + TRAIL_STEP)}, store=store)
        return {
            "ok": True,
            "action": "trail_longer",
            "settings": snapshot(),
            "message": f"Trail a little longer. Amplitude is {SETTINGS.trail_amp:.2f}.",
        }
    if verb in {"trail shorter", "shorter trail", "trail short"}:
        apply_settings({"trail_amp": SETTINGS.trail_amp * (1.0 - TRAIL_STEP)}, store=store)
        return {
            "ok": True,
            "action": "trail_shorter",
            "settings": snapshot(),
            "message": f"Trail a little shorter. Amplitude is {SETTINGS.trail_amp:.2f}.",
        }
    if verb in {"mesh monkeys", "mesh monkey", "erratic", "erratic dash"}:
        apply_settings({"mode": MODE_ERRATIC}, store=store)
        return {
            "ok": True,
            "action": "mesh monkeys",
            "settings": snapshot(),
            "message": (
                "Mesh Monkeys mode. Eyes red, I am dashing erratic. "
                "Say calm core when you want the glide back."
            ),
        }
    if verb in {"calm core", "smooth", "smooth glide"}:
        apply_settings({"mode": MODE_SMOOTH}, store=store)
        return {
            "ok": True,
            "action": "calm core",
            "settings": snapshot(),
            "message": "Calm core. Green eyes, smooth glide.",
        }
    return {"ok": False, "reason": "unknown action",
            "message": "Try slower, faster, trail longer, trail shorter, mesh monkeys, calm core, or reset movement.",
            "settings": snapshot()}


def payload(*, nonce: str = "") -> dict[str, Any]:
    return {
        "ok": True,
        "settings": snapshot(),
        "bounds": {k: {"min": lo, "max": hi} for k, (lo, hi) in BOUNDS.items()},
        "nonce": nonce,
    }


_refresh_aliases()



def _smoothstep(t: float) -> float:
    x = max(0.0, min(1.0, float(t)))
    return x * x * (3.0 - 2.0 * x)


def zero_g_envelope(elapsed: float, total: float, *, forcing_out: bool = False,
                    out_t0: float = 0.0, out_s: float = 4.0, now: float = 0.0) -> float:
    """0..1 ease-in / hold / ease-out over a 20-40s sequence."""
    if forcing_out:
        s = max(0.8, float(out_s) or 4.0)
        return 1.0 - _smoothstep((now - out_t0) / s)
    total = max(1.0, float(total))
    t = max(0.0, min(1.0, float(elapsed) / total))
    frac = ZERO_G_EASE_FRAC
    if t < frac:
        return _smoothstep(t / frac)
    if t > 1.0 - frac:
        return 1.0 - _smoothstep((t - (1.0 - frac)) / frac)
    return 1.0


def is_zero_g(machine: Any | None) -> bool:
    return bool(machine is not None and getattr(machine, "state", "") == "zero_g")


def clamp_pos(x: float, y: float, bounds: tuple[int, int, int, int],
              win_w: int, win_h: int, ground: int) -> tuple[int, int]:
    left, top, right, _bottom = bounds
    x = min(max(left, int(round(x))), max(left, right - win_w))
    y = min(max(top, int(round(y))), ground)
    return int(x), int(y)


def _sign(v: float) -> int:
    if v > 0:
        return 1
    if v < 0:
        return -1
    return 0


def _ease(current: float, target: float, tau: float, dt: float) -> float:
    """Exponential approach; dt-stable, never overshoots wildly."""
    dt = max(0.0, min(0.12, float(dt)))
    tau = max(0.05, float(tau))
    k = 1.0 - math.exp(-dt / tau)
    return current + (target - current) * k


def stroke_cycle(i: int, u: float, t: float, *, mode: str = "coast",
                 pulse: float = 0.0) -> float:
    """Phase-offset sine undulation travelling root (u=0) to tip (u=1).

    Returns a signed offset in about -1..1. `pulse` (0..1) boosts amplitude
    during acceleration; `mode` is 'stroke' (propulsive), 'coast' (gentle
    ripple) or 'trail' (trailing wake).
    """
    u = max(0.0, min(1.0, float(u)))
    pulse = max(0.0, min(1.5, float(pulse)))
    phase_i = i * 0.85
    travel = 1.35 * u  # tip lags the root — the wave travels outward
    if mode == "stroke":
        freq, amp = 1.15, 1.0
    elif mode == "trail":
        freq, amp = TRAIL_FREQ, TRAIL_AMP
    else:
        freq, amp = 0.55, 0.35
    amp *= 1.0 + 0.85 * pulse
    return amp * math.sin(2 * math.pi * (t * freq - travel) + phase_i)


@dataclass
class Step:
    x: int
    y: int
    facing: int
    pose: str
    state: str
    head_yaw: float
    jitter: tuple[float, float] = (0.0, 0.0)
    roll: float = 0.0
    bob: float = 0.0
    vx: float = 0.0
    vy: float = 0.0
    accelerating: bool = False
    stroke_pulse: float = 0.0


@dataclass
class StalkMachine:
    """Weightless swim controller with Portia-like stalk / thrust behaviour."""

    rng: random.Random = field(default_factory=random.Random)
    state: str = "idle"
    state_t0: float = 0.0
    state_until: float = 0.0
    facing: int = 1
    head_yaw: float = 0.0
    waypoint: tuple[float, float] | None = None
    leap_origin: tuple[float, float] | None = None
    leap_target: tuple[float, float] | None = None
    leap_height: float = 60.0
    bursts_left: int = 0
    pivot_hold: float = 0.0
    last_cursor: tuple[float, float] = (0.0, 0.0)
    interest: float = 0.0
    vx: float = 0.0
    vy: float = 0.0
    roll: float = 0.0
    drift_until: float = 0.0
    drift_vx: float = 0.0
    drift_vy: float = 0.0
    pulse: float = 0.0
    erratic_burst_until: float = 0.0
    last_zero_g_at: float = 0.0
    zero_g_heading: float = 0.0
    zero_g_speed: float = 22.0
    zero_g_forcing_out: bool = False
    zero_g_out_t0: float = 0.0
    zero_g_out_s: float = 4.0
    _zero_g_idle_rolled: bool = False

    def seed(self, seed: int) -> None:
        self.rng = random.Random(seed)

    def begin_zero_g(self, now: float, intensity: float = 1.0,
                     duration: float | None = None) -> bool:
        """Start a 20-40s weightless drift. Returns False if already floating."""
        if self.state == "zero_g" and not self.zero_g_forcing_out:
            return False
        self._enter("zero_g", now, intensity)
        if duration is not None:
            dur = max(ZERO_G_EASE_FRAC * 2 * 8.0, float(duration))
        else:
            dur = self._duration("zero_g", intensity)
        dur = min(40.0, max(20.0, dur)) if duration is None else min(120.0, max(8.0, dur))
        self.state_until = now + dur
        self.last_zero_g_at = now
        # Keep residual velocity from the previous gait; ease will pick it up.
        return True

    def land_zero_g(self, now: float, intensity: float = 1.0) -> bool:
        """Begin the ease-out. Returns False if not currently in zero-g."""
        if self.state != "zero_g":
            return False
        if self.zero_g_forcing_out:
            return True
        remaining = max(0.0, self.state_until - now)
        total = max(1.0, self.state_until - self.state_t0)
        ease = min(6.0, max(3.0, total * ZERO_G_EASE_FRAC))
        # If already in the natural ease-out window, just let it finish.
        elapsed = now - self.state_t0
        if elapsed >= total * (1.0 - ZERO_G_EASE_FRAC) and remaining > 0:
            return True
        self.zero_g_forcing_out = True
        self.zero_g_out_t0 = now
        self.zero_g_out_s = ease
        self.state_until = now + ease
        return True

    def maybe_idle_zero_g(self, now: float, *, sleeping: bool, cpu_high: bool,
                          energy: float) -> bool:
        """Occasional idle start, at most once per configured interval."""
        interval = float(getattr(SETTINGS, "zero_g_idle_s", 1800.0) or 0.0)
        if interval <= 0 or sleeping or cpu_high or energy < 18:
            return False
        if self.state not in {"idle", "watch", "sway"}:
            return False
        if self._zero_g_idle_rolled:
            return False
        if now - self.state_t0 < 1.2:
            return False
        last = float(self.last_zero_g_at or 0.0)
        # First idle after launch only starts the cooldown clock (no immediate float).
        if last <= 0:
            self.last_zero_g_at = now
            self._zero_g_idle_rolled = True
            return False
        if (now - last) < interval:
            self._zero_g_idle_rolled = True
            return False
        self._zero_g_idle_rolled = True
        if self.rng.random() >= ZERO_G_IDLE_CHANCE:
            return False
        return self.begin_zero_g(now, 1.0)

    def _duration(self, state: str, intensity: float) -> float:
        lo, hi = DURATIONS[state]
        scale = max(1.0, float(intensity or 1.0))
        if state in {"stalk_burst", "leap", "detour", "crouch"}:
            return self.rng.uniform(lo, hi) * (0.9 + 0.2 * scale)
        return self.rng.uniform(lo, hi) * scale

    def _enter(self, state: str, now: float, intensity: float = 1.0) -> None:
        self.state = state
        self.state_t0 = now
        self.state_until = now + self._duration(state, intensity)
        if state == "idle":
            self.waypoint = None
            self.pivot_hold = now + self.rng.uniform(0.8, 1.8)
            self._zero_g_idle_rolled = False
            self.zero_g_forcing_out = False
        if state == "zero_g":
            self.waypoint = None
            self.zero_g_forcing_out = False
            self.zero_g_heading = self.rng.uniform(0.0, 2 * math.pi)
            self.zero_g_speed = self.rng.uniform(ZERO_G_SPEED * 0.75, ZERO_G_SPEED * 1.15)
            self.last_zero_g_at = now
            self.pulse = 0.2
        if state == "stalk_burst":
            self.bursts_left = max(0, self.bursts_left - 1)
            self.pulse = 1.0
        if state == "detour":
            self.pulse = 0.7
        if state == "crouch":
            self.bursts_left = 0
            self.pulse = 0.4
        if state == "leap":
            self.pulse = 1.0

    def pose(self) -> str:
        return POSE_FOR.get(self.state, "hover")

    def _track_head(self, x: float, cursor_x: float, dt: float) -> None:
        desired = 0.0
        dx = cursor_x - (x + 100)
        if abs(dx) > 6:
            desired = max(-1.0, min(1.0, dx / 240.0))
        k = min(1.0, 5.0 * max(dt, 0.016))
        self.head_yaw += (desired - self.head_yaw) * k

    def _slow_pivot(self, now: float, x: float, cursor_x: float) -> None:
        want = _sign(cursor_x - (x + 100))
        if want == 0 or want == self.facing:
            self.pivot_hold = now + 0.6
            return
        if now >= self.pivot_hold:
            self.facing = want
            self.pivot_hold = now + self.rng.uniform(1.2, 2.4)

    def _aim(self, x: float, y: float, cursor: tuple[float, float],
             bounds, win_w: int, win_h: int, ground: int) -> tuple[float, float]:
        if self.waypoint is not None:
            return self.waypoint
        # Glide toward the cursor but stand a little short so we don't sit on it.
        tx = cursor[0] - 48 * (self.facing or 1)
        ty = cursor[1] - 40
        left, top, right, _b = bounds
        tx = min(max(left, tx), right - win_w)
        ty = min(max(top, ty), ground)
        return tx, ty

    def _distance(self, x: float, y: float, tx: float, ty: float) -> float:
        return math.hypot(tx - x, ty - y)

    def _integrate(self, x: float, y: float, desired_vx: float, desired_vy: float,
                   dt: float, intensity: float, tau: float | None = None) -> None:
        dt = max(0.008, min(0.12, float(dt)))
        intensity = max(1.0, float(intensity or 1.0))
        tau = (tau if tau is not None else EASE_TAU) * intensity
        # Cap how hard desired speed may pull in one tick.
        ax = (desired_vx - self.vx) / max(tau, 1e-3)
        ay = (desired_vy - self.vy) / max(tau, 1e-3)
        acc = math.hypot(ax, ay)
        if acc > MAX_ACCEL / intensity:
            s = (MAX_ACCEL / intensity) / acc
            ax *= s
            ay *= s
        self.vx += ax * dt
        self.vy += ay * dt
        # Very light damping so a coast keeps drifting.
        damp = 1.0 - DAMPING * dt / intensity
        if damp < 0.0:
            damp = 0.0
        self.vx *= damp
        self.vy *= damp
        # Soft-cap residual speed (safety, not a hard brake).
        speed = math.hypot(self.vx, self.vy)
        vmax = (THRUST_SPEED + 40.0) / intensity
        if speed > vmax:
            self.vx *= vmax / speed
            self.vy *= vmax / speed
        self.pulse = max(0.0, self.pulse - 1.6 * dt)
        # Bank into the turn / acceleration.
        want_roll = max(-1.0, min(1.0, self.vx / 80.0 + ax / 260.0))
        self.roll = _ease(self.roll, want_roll, ROLL_TAU, dt)

    def _toward(self, x: float, y: float, tx: float, ty: float, speed: float) -> tuple[float, float]:
        dx, dy = tx - x, ty - y
        dist = math.hypot(dx, dy)
        if dist < 4.0:
            return 0.0, 0.0
        return speed * dx / dist, speed * dy / dist

    def step(
        self,
        *,
        now: float,
        x: float,
        y: float,
        ground: int,
        cursor: tuple[float, float],
        bounds: tuple[int, int, int, int],
        win_w: int = 200,
        win_h: int = 200,
        intensity: float = 1.0,
        dt: float = 0.08,
        sleeping: bool = False,
        dragging: bool = False,
        energy: float = 70.0,
        cpu_high: bool = False,
    ) -> Step:
        dt = max(0.008, min(0.12, float(dt)))
        if dragging:
            if self.state == "zero_g":
                self.last_zero_g_at = now
                self.state = "idle"
                self.zero_g_forcing_out = False
            return Step(int(x), int(y), self.facing, "fall", "idle", self.head_yaw,
                        vx=self.vx, vy=self.vy, roll=self.roll)

        cursor = (float(cursor[0]), float(cursor[1]))
        self.last_cursor = cursor
        self._track_head(x, cursor[0], dt)
        tired = energy < 18
        intensity = max(1.0, float(intensity or 1.0))
        bob = BOB_AMP * math.sin(now * 2 * math.pi * BOB_FREQ) / intensity

        if sleeping:
            # Slow hovering doze — do not snap to the floor.
            if self.state == "zero_g":
                self.last_zero_g_at = now
            self.state = "idle"
            self.zero_g_forcing_out = False
            self._integrate(x, y, 0.0, 4.0 / intensity, dt, intensity, tau=1.2)
            nx = x + self.vx * dt
            ny = y + self.vy * dt + bob * 0.35
            nx, ny = clamp_pos(nx, ny, bounds, win_w, win_h, ground)
            return Step(nx, ny, self.facing, "sleep", "idle", 0.0,
                        jitter=(0.0, bob * 0.35), bob=bob, roll=self.roll * 0.3,
                        vx=self.vx, vy=self.vy)

        if self.state_until <= 0:
            self._enter("idle", now, intensity)

        tx, ty = self._aim(x, y, cursor, bounds, win_w, win_h, ground)
        dist = self._distance(x, y, tx, ty)

        if now >= self.state_until:
            self._transition(now, x, y, dist, tired, intensity, bounds, win_w, win_h, cursor, ground)
            tx, ty = self._aim(x, y, cursor, bounds, win_w, win_h, ground)
            dist = self._distance(x, y, tx, ty)

        if self.state != "zero_g":
            self.maybe_idle_zero_g(now, sleeping=False, cpu_high=cpu_high, energy=energy)

        st = self.state
        cruise = CRUISE_SPEED / intensity
        desired_vx = desired_vy = 0.0
        tau = EASE_TAU
        accelerating = False

        if st == "idle":
            self._slow_pivot(now, x, cursor[0])
            if now >= self.drift_until:
                ang = self.rng.uniform(0, 2 * math.pi)
                spd = self.rng.uniform(IDLE_DRIFT * 0.4, IDLE_DRIFT) / intensity
                self.drift_vx = math.cos(ang) * spd
                self.drift_vy = math.sin(ang) * spd * 0.65
                self.drift_until = now + self.rng.uniform(1.6, 3.8)
            desired_vx, desired_vy = self.drift_vx, self.drift_vy
            tau = 0.9
        elif st == "watch":
            want = _sign(cursor[0] - (x + 100))
            if want:
                self.facing = want
            # Hover with a tiny residual drift, no chase yet.
            desired_vx, desired_vy = self.vx * 0.3, self.vy * 0.3
            tau = 0.8
        elif st == "sway":
            want = _sign(cursor[0] - (x + 100))
            if want:
                self.facing = want
            phase = (now - self.state_t0) * 1.6
            desired_vx = 6.0 * math.sin(phase) / intensity
            desired_vy = 5.0 * math.sin(phase * 1.3 + 0.4) / intensity
            tau = 0.7
        elif st in {"stalk_burst", "detour"}:
            accelerating = True
            desired_vx, desired_vy = self._toward(x, y, tx, ty, cruise)
            self.facing = _sign(desired_vx) or self.facing
            tau = EASE_TAU
            if dist < 8:
                self.waypoint = None
                self._enter("stalk_freeze", now, intensity)
        elif st == "stalk_freeze":
            # Coast: no new desired speed, just residual inertia.
            desired_vx, desired_vy = 0.0, 0.0
            tau = 1.8  # let damping, not easing, bleed the speed
        elif st == "crouch":
            # Gather: bleed a little speed, coil in place.
            desired_vx, desired_vy = -self.vx * 0.2, -self.vy * 0.2
            tau = 0.35
            want = _sign((self.leap_target or cursor)[0] - x)
            if want:
                self.facing = want
        elif st == "leap":
            accelerating = True
            target = self.leap_target or (tx, ty)
            desired_vx, desired_vy = self._toward(x, y, target[0], target[1],
                                                 THRUST_SPEED / intensity)
            self.facing = _sign(desired_vx) or self.facing
            tau = THRUST_TAU
            self.pulse = max(self.pulse, 0.85)
        elif st == "land":
            # Glide-out: ease toward a slow coast, no hard stop.
            desired_vx, desired_vy = self.vx * 0.15, self.vy * 0.15
            tau = 0.7
        elif st == "zero_g":
            elapsed = now - self.state_t0
            total = max(1.0, self.state_until - self.state_t0)
            if self.zero_g_forcing_out:
                total = max(total, elapsed + self.zero_g_out_s)
            ease = zero_g_envelope(
                elapsed, total, forcing_out=self.zero_g_forcing_out,
                out_t0=self.zero_g_out_t0, out_s=self.zero_g_out_s, now=now,
            )
            speed = self.zero_g_speed * ease / intensity
            desired_vx = math.cos(self.zero_g_heading) * speed
            desired_vy = math.sin(self.zero_g_heading) * speed
            tau = 0.85 if ease < 0.99 else 1.1
            want = _sign(self.vx) or _sign(desired_vx)
            if want and abs(self.vx) > 4:
                self.facing = want
            self.pulse = 0.15 + 0.2 * ease
        else:
            desired_vx, desired_vy = self.drift_vx, self.drift_vy

        if tired and st not in {"leap", "land"}:
            desired_vx *= 0.35
            desired_vy *= 0.35
            tau = max(tau, 0.9)

        if is_erratic() and st == "zero_g":
            # Jittery red drift — not the full Mesh Monkeys dash.
            amp = 14.0 if cpu_high else 28.0
            desired_vx += self.rng.uniform(-amp, amp) * max(0.25, ease)
            desired_vy += self.rng.uniform(-amp * 0.8, amp * 0.8) * max(0.25, ease)
            tau = min(tau, 0.40)
        elif is_erratic():
            factor = ERRATIC_SPEED_FACTOR_GENTLE if cpu_high else ERRATIC_SPEED_FACTOR
            desired_vx *= factor
            desired_vy *= factor
            amp = ERRATIC_JITTER_GENTLE if cpu_high else ERRATIC_JITTER_AMP
            desired_vx += self.rng.uniform(-amp, amp)
            desired_vy += self.rng.uniform(-amp * 0.85, amp * 0.85)
            cruise_cap = BOUNDS["cruise_speed"][1]
            if (not cpu_high) and now >= getattr(self, "erratic_burst_until", 0.0):
                if self.rng.random() < ERRATIC_BURST_CHANCE:
                    self.erratic_burst_until = now + self.rng.uniform(0.12, 0.28)
                    ang = self.rng.uniform(0.0, 2.0 * math.pi)
                    burst = min(cruise_cap * 1.15, THRUST_SPEED)
                    desired_vx += math.cos(ang) * burst
                    desired_vy += math.sin(ang) * burst * 0.85
                    accelerating = True
                    self.pulse = max(self.pulse, 0.9)
            elif (not cpu_high) and now < getattr(self, "erratic_burst_until", 0.0):
                accelerating = True
            cap = cruise_cap if (cpu_high or now >= getattr(self, "erratic_burst_until", 0.0)) else min(THRUST_SPEED, cruise_cap * 1.25)
            spd = math.hypot(desired_vx, desired_vy)
            if spd > cap > 0:
                scale = cap / spd
                desired_vx *= scale
                desired_vy *= scale
            tau = min(tau, 0.28 if not cpu_high else 0.45)

        self._integrate(x, y, desired_vx, desired_vy, dt, intensity, tau=tau)

        if st == "zero_g":
            bob = ZERO_G_BOB_AMP * math.sin(now * 2 * math.pi * ZERO_G_BOB_FREQ) / intensity
        nx = x + self.vx * dt
        ny = y + self.vy * dt + bob * (0.55 if st == "zero_g" else 0.15)
        # Soft edge steer: if we would hit a wall, bleed that component rather than stick.
        left, top, right, _b = bounds
        bounce = ZERO_G_BOUNCE if st == "zero_g" else 0.4
        if nx < left:
            nx = left
            self.vx = abs(self.vx) * bounce
            if st == "zero_g":
                self.zero_g_heading = math.atan2(self.vy, self.vx) if self.vx or self.vy else 0.0
        elif nx > right - win_w:
            nx = right - win_w
            self.vx = -abs(self.vx) * bounce
            if st == "zero_g":
                self.zero_g_heading = math.atan2(self.vy, self.vx) if self.vx or self.vy else math.pi
        if ny < top:
            ny = top
            self.vy = abs(self.vy) * bounce
            if st == "zero_g":
                self.zero_g_heading = math.atan2(self.vy, self.vx) if self.vx or self.vy else math.pi / 2
        elif ny > ground:
            ny = ground
            self.vy = -abs(self.vy) * (bounce if st == "zero_g" else 0.35)
            if st == "zero_g":
                self.zero_g_heading = math.atan2(self.vy, self.vx) if self.vx or self.vy else -math.pi / 2

        nx, ny = clamp_pos(nx, ny, bounds, win_w, win_h, ground)
        jitter = (self.roll * 1.2, bob)
        return Step(
            nx, ny, self.facing, self.pose(), self.state, round(self.head_yaw, 3),
            jitter=jitter, roll=round(self.roll, 3), bob=round(bob, 3),
            vx=self.vx, vy=self.vy, accelerating=accelerating,
            stroke_pulse=round(self.pulse, 3),
        )

    def _transition(self, now, x, y, dist, tired, intensity, bounds, win_w, win_h, cursor, ground) -> None:
        st = self.state
        if tired:
            self._enter("idle", now, intensity)
            return
        if st == "leap":
            self._enter("land", now, intensity)
            return
        if st == "land":
            self._enter("idle", now, intensity)
            return
        if st == "zero_g":
            self.last_zero_g_at = now
            self.zero_g_forcing_out = False
            self._enter("idle", now, intensity)
            return
        if st == "crouch":
            self._begin_thrust(now, x, y, cursor, bounds, win_w, win_h, ground, intensity)
            return
        if st in {"stalk_burst", "detour"}:
            self._enter("stalk_freeze", now, intensity)
            return
        if st == "stalk_freeze":
            if POUNCE_MIN <= dist <= POUNCE_MAX and self.rng.random() < 0.50:
                self._enter("crouch", now, intensity)
                return
            if self.bursts_left > 0:
                self._enter("stalk_burst", now, intensity)
                return
            if self.rng.random() < 0.22 and self.waypoint is None:
                self._pick_detour(x, y, cursor, bounds, win_w, win_h, ground)
                self.bursts_left = self.rng.randint(1, 3)
                self._enter("detour", now, intensity)
                return
            if dist > 36 and self.rng.random() < 0.65:
                self.bursts_left = self.rng.randint(1, 3)
                self._enter("stalk_burst", now, intensity)
                return
            self._enter("watch", now, intensity)
            return
        if st == "watch":
            if self.rng.random() < 0.55:
                self._enter("sway", now, intensity)
            elif dist > 48:
                self.bursts_left = self.rng.randint(2, 4)
                if self.rng.random() < 0.25:
                    self._pick_detour(x, y, cursor, bounds, win_w, win_h, ground)
                    self._enter("detour", now, intensity)
                else:
                    self._enter("stalk_burst", now, intensity)
            else:
                self._enter("idle", now, intensity)
            return
        if st == "sway":
            if POUNCE_MIN <= dist <= POUNCE_MAX and self.rng.random() < 0.32:
                self._enter("crouch", now, intensity)
            elif dist > 48 and self.rng.random() < 0.60:
                self.bursts_left = self.rng.randint(2, 4)
                self._enter("stalk_burst", now, intensity)
            else:
                self._enter("watch", now, intensity)
            return
        if self.rng.random() < 0.72:
            self._enter("watch", now, intensity)
        else:
            self._enter("idle", now, intensity)

    def _pick_detour(self, x, y, cursor, bounds, win_w, win_h, ground) -> None:
        left, top, right, _b = bounds
        lateral = self.rng.choice((-1, 1)) * self.rng.uniform(80, 170)
        vertical = self.rng.uniform(-70, 70)
        wx = min(max(left, x + lateral), right - win_w)
        wy = min(max(top, y + vertical), ground)
        self.waypoint = (wx, wy)

    def _begin_thrust(self, now, x, y, cursor, bounds, win_w, win_h, ground, intensity) -> None:
        landing_x = cursor[0] - 30 * (1 if cursor[0] >= x else -1)
        landing_y = cursor[1] - 20
        left, top, right, _b = bounds
        landing_x = min(max(left, landing_x), right - win_w)
        landing_y = min(max(top, landing_y), ground)
        self.leap_origin = (float(x), float(y))
        self.leap_target = (float(landing_x), float(landing_y))
        # Kept for compatibility; the thrust is inertial, not a fixed parabola.
        self.leap_height = 40.0 / max(1.0, intensity * 0.9)
        self._enter("leap", now, intensity)



def command_zero_g(app: Any | None, action: str = "start", *,
                   now: float | None = None) -> dict[str, Any]:
    """Start or land a zero-g sequence on the live stalk machine."""
    import time as _time
    t = _time.time() if now is None else now
    machine = getattr(app, "stalk", None) if app is not None else None
    if machine is None:
        return {"ok": False, "reason": "no machine", "message": "I have no swim controller just now."}
    sleeping = False
    try:
        sleeping = bool((getattr(app, "state", None) or {}).get("sleeping"))
    except Exception:
        sleeping = False
    verb = (action or "start").strip().lower().replace("_", " ").replace("-", " ")
    if verb in {"land", "stop", "end", "off", "down"}:
        if machine.state != "zero_g":
            return {"ok": True, "action": "land", "zero_g": False,
                    "message": "I'm already on the work area."}
        machine.land_zero_g(t)
        return {"ok": True, "action": "land", "zero_g": True,
                "message": "Landing — easing out of zero-g."}
    if sleeping:
        return {"ok": False, "reason": "asleep", "zero_g": False,
                "message": "I'm asleep — wake me first."}
    if machine.state == "zero_g" and not machine.zero_g_forcing_out:
        return {"ok": True, "action": "zero_g", "zero_g": True,
                "message": "Already in zero-g. Say Vex, land to settle."}
    machine.begin_zero_g(t)
    return {"ok": True, "action": "zero_g", "zero_g": True,
            "message": "Zero-g. I'll drift for a while — say Vex, land when you want me down."}


# Tick cadence. Active poses stay at 80 ms so walks/leaps stay smooth.
# Hover is slower than before (160 ms) but still above the 3.2 fps sprite rate.
TICK_ACTIVE_MS = 80
TICK_HOVER_MS = 160
TICK_IDLE_MS = 250
TICK_SLEEP_MS = 400
_ACTIVE_POSES = {
    "walk", "play", "fall", "eat", "think", "talk", "tools",
    "crouch", "leap", "land",
}
_HOVER_POSES = {"hover", "float", "pet", "threat", "hungry"}


def base_tick_delay(pose: str, *, dragging: bool = False) -> int:
    if dragging or (pose or "") in _ACTIVE_POSES:
        return TICK_ACTIVE_MS
    if (pose or "") in _HOVER_POSES:
        return TICK_HOVER_MS
    if pose == "sleep":
        return TICK_SLEEP_MS
    return TICK_IDLE_MS


def scale_tick_delay(base_ms: int, state: str, intensity: float,
                    *, erratic: bool | None = None, cpu_high: bool = False,
                    sleeping: bool = False) -> int:
    if state in {"stalk_burst", "detour", "leap", "crouch"}:
        base_ms = min(base_ms, TICK_ACTIVE_MS)
    elif state in {"land", "sway", "zero_g"}:
        # Sway/land still need slightly tighter position updates for smoothness.
        base_ms = min(base_ms, 110)
    if erratic is None:
        erratic = is_erratic()
    if erratic and not sleeping and state not in {"leap", "crouch"}:
        # Still the existing coalesced tick — just a snappier delay while dashing.
        base_ms = min(base_ms, TICK_HOVER_MS if cpu_high else TICK_ACTIVE_MS)
    return int(base_ms * max(1.0, float(intensity or 1.0)))
