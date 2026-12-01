"""Observation layer: local health, triggers, and dream-fuel.

Independently enableable. Scope is local-only signals. Never opens a microphone.
Does not perform actions.
"""
from __future__ import annotations

from typing import Any

LAYER = "observation"


def enabled() -> bool:
    import vex_config
    return vex_config.layer_enabled(LAYER)


def poll(health: dict[str, Any] | None = None, state: dict[str, Any] | None = None) -> dict[str, Any]:
    if not enabled():
        return {"ok": False, "reason": "layer-disabled", "events": []}
    try:
        import tools
        health = health or tools.cached_health() or tools.poll_health(max_age=60, wait_cpu=False)
    except Exception:
        health = health or {}
    events: list[dict[str, Any]] = []
    try:
        import vex_triggers
        events = vex_triggers.evaluate(health)
    except Exception:
        events = []
    try:
        import vex_dreamfuel
        vex_dreamfuel.append("observe", "ok", health=health, state=state or {}, behaviour="observe")
    except Exception:
        pass
    return {"ok": True, "health": health, "events": events}


def contextual() -> list[dict[str, Any]]:
    if not enabled():
        return []
    try:
        import vex_triggers
        return vex_triggers.contextual_only(vex_triggers.evaluate())
    except Exception:
        return []
