"""Intelligence layer: memory, patterns, suggestions, diagnostics inputs.

Independently enableable. Never flips permissions or executes allow-listed
actions; it only scores, remembers, and recommends.
"""
from __future__ import annotations

from typing import Any

LAYER = "intelligence"


def enabled() -> bool:
    import vex_config
    return vex_config.layer_enabled(LAYER)


def remember_observation(text: str, store: Any | None = None, **kw: Any) -> dict[str, Any]:
    if not enabled():
        return {"ok": False, "reason": "layer-disabled"}
    import vex_hybrid_memory as hm
    return hm.observe(text, store=store, **kw)


def suggest(state: dict[str, Any] | None, governor: Any | None, store: Any | None = None) -> dict[str, Any] | None:
    if not enabled():
        return None
    try:
        import vex_intel
        return vex_intel.propose_suggestion(state, governor, store)
    except Exception:
        return None


def digest_nutrient(text: str, url: str, store: Any | None = None) -> dict[str, Any] | None:
    if not enabled():
        return None
    try:
        import vex_intel
        fact = vex_intel.upsert_fact(
            f"{text} (source: {url})"[:400],
            kind="fact",
            confidence=0.6,
            source="nutrient",
            topic="web",
            store=store,
        )
        return fact
    except Exception:
        return None
