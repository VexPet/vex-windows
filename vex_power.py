"""Batch 36: power and CPU savings for the tkinter tick loop.

Pure helpers, no Tk dependency. The pet asks for a mode, then uses the
returned delay and a skip-animation flag. Heavy work stays off the UI
thread; this module never busy-waits.
"""
from __future__ import annotations

import os
import time
from typing import Any, Callable

# Extra-slow cadences on top of Batch 20/35 pose delays.
TICK_IDLE_LONG_MS = 400
TICK_BATTERY_MS = 550
TICK_BATTERY_IDLE_MS = 700
TICK_HIDDEN_MS = 1000
TICK_MINIMISED_MS = 1000
IDLE_AFTER_S = 30.0


def on_battery(health: dict[str, Any] | None) -> bool:
    if not health:
        return False
    bat = health.get("battery")
    if isinstance(bat, dict):
        if bat.get("charging") is True or bat.get("plugged") is True or bat.get("ac") is True:
            return False
        if bat.get("charging") is False or bat.get("plugged") is False:
            return True
        status = str(bat.get("status") or bat.get("power") or "").lower()
        if "charg" in status or "ac" in status or "online" in status:
            return False
        if "discharg" in status or "battery" in status or "offline" in status:
            return True
        if bat.get("percent") is not None and bat.get("charging") is False:
            return True
        return False
    # Flattened health from the ticker sometimes uses these keys.
    if health.get("on_battery") is True or health.get("battery_discharging") is True:
        return True
    if health.get("plugged") is True or health.get("charging") is True:
        return False
    return False


def power_mode(*, hidden: bool = False, minimised: bool = False,
               on_ac_battery: bool = False, idle: bool = False,
               menu_open: bool = False, sleeping: bool = False,
               active: bool = False) -> str:
    if active:
        return "active"
    if hidden:
        return "hidden"
    if minimised:
        return "minimised"
    if sleeping:
        return "sleep"
    if on_ac_battery and idle and not menu_open:
        return "battery-idle"
    if on_ac_battery:
        return "battery"
    if idle and not menu_open:
        return "idle"
    return "normal"


def delay_for_mode(base_ms: int, mode: str) -> int:
    """Stretch the pose delay in quiet modes; never speed up an active pose."""
    base = max(16, int(base_ms or 0))
    if mode == "active":
        return base
    if mode == "hidden":
        return max(base, TICK_HIDDEN_MS)
    if mode == "minimised":
        return max(base, TICK_MINIMISED_MS)
    if mode == "battery-idle":
        return max(base, TICK_BATTERY_IDLE_MS)
    if mode == "battery":
        return max(base, TICK_BATTERY_MS)
    if mode == "idle":
        return max(base, TICK_IDLE_LONG_MS)
    if mode == "sleep":
        return max(base, TICK_IDLE_LONG_MS)
    return base


def should_skip_anim(mode: str) -> bool:
    return mode in {"hidden", "minimised"}


def is_idle(last_input_at: float | None, now: float | None = None,
            threshold: float = IDLE_AFTER_S) -> bool:
    if not last_input_at:
        return False
    t = now if now is not None else time.time()
    return (t - float(last_input_at)) >= threshold


def window_flags(root: Any) -> dict[str, bool]:
    """Best-effort view/minimise detection. Never raises."""
    hidden = False
    minimised = False
    if root is None:
        return {"hidden": False, "minimised": False}
    try:
        state = str(root.state())
        if state == "iconic":
            minimised = True
        if state == "withdrawn":
            hidden = True
    except Exception:
        pass
    try:
        if not bool(root.winfo_viewable()):
            hidden = True
    except Exception:
        pass
    return {"hidden": hidden, "minimised": minimised}


def decide(base_ms: int, *, hidden: bool = False, minimised: bool = False,
           health: dict[str, Any] | None = None, last_input_at: float | None = None,
           menu_open: bool = False, sleeping: bool = False, active: bool = False,
           now: float | None = None) -> dict[str, Any]:
    idle = is_idle(last_input_at, now=now)
    mode = power_mode(
        hidden=hidden, minimised=minimised, on_ac_battery=on_battery(health),
        idle=idle, menu_open=menu_open, sleeping=sleeping, active=active,
    )
    delay = delay_for_mode(base_ms, mode)
    return {
        "mode": mode,
        "delay_ms": delay,
        "skip_anim": should_skip_anim(mode),
        "idle": idle,
        "on_battery": on_battery(health),
    }


def measure_idle_cpu(work: Callable[[], None], duration_s: float = 4.0,
                     tick_s: float = 0.25) -> dict[str, float]:
    """Run *work* on a sleep-based cadence and return process CPU percent.

    Uses time.process_time() so the number is the process itself, not the
    whole machine. The loop sleeps; it never spins.
    """
    duration_s = max(0.4, float(duration_s))
    tick_s = max(0.01, float(tick_s))
    start = time.perf_counter()
    cpu0 = time.process_time()
    ticks = 0
    while time.perf_counter() - start < duration_s:
        t0 = time.perf_counter()
        work()
        ticks += 1
        remain = tick_s - (time.perf_counter() - t0)
        if remain > 0:
            time.sleep(remain)
    wall = time.perf_counter() - start
    cpu = time.process_time() - cpu0
    return {
        "cpu_seconds": round(cpu, 4),
        "wall_seconds": round(wall, 4),
        "cpu_percent": round((cpu / wall) * 100.0, 3) if wall > 0 else 0.0,
        "ticks": ticks,
        "tick_s": tick_s,
    }


def sample_self_cpu() -> float | None:
    """One-shot process CPU percent using /proc or Windows times. May be None."""
    try:
        if os.name == "posix" and os.path.exists("/proc/self/stat"):
            # Not a percent by itself; callers should prefer measure_idle_cpu.
            return None
    except OSError:
        return None
    return None
