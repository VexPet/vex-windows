#!/usr/bin/env python3
"""Run one real deep-dream cycle against the live save. Prints a secret-free report."""
from __future__ import annotations

import json
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import state as st
import tools
from learn import Mind
import dreams


def main() -> int:
    state, _repaired = st.load_state()
    st.apply_elapsed(state)
    mind = Mind()
    health = None
    try:
        health = tools.laptop_health()
        if not health.get("ok"):
            health = health  # still pass through for whatever fields exist
    except Exception:
        health = None
    result = dreams.run_deep_cycle(state, mind, health)
    st.persist(state)
    # Secret-free stdout for the operator / test harness.
    print("SOURCE=" + str(result.get("source")))
    print("POTENCY=" + str(result.get("potency")))
    print("RECENT_IN_WINDOW=" + str(result.get("recent_dreams_in_window")))
    print("HEALTH=" + str(result.get("health")))
    print("STAGE=" + str(result.get("stage")) + " GEN=" + str(result.get("generation")))
    b, a, g = result["before"], result["after"], result["gains"]
    print(f"HUNGER_BEFORE={b['hunger']:.4f}")
    print(f"HUNGER_AFTER={a['hunger']:.4f}")
    print(f"HUNGER_DELTA={g.get('hunger', 0):.4f}")
    print(f"ENERGY_BEFORE={b['energy']:.4f}")
    print(f"ENERGY_AFTER={a['energy']:.4f}")
    print(f"ENERGY_DELTA={g.get('energy', 0):.4f}")
    print(f"MOOD_BEFORE={b['mood']:.4f}")
    print(f"MOOD_AFTER={a['mood']:.4f}")
    print(f"BOND={b['bond']:.4f}")
    print("DREAM_TEXT_BEGIN")
    print(result.get("text") or "")
    print("DREAM_TEXT_END")
    payload = dict(result)
    # health already formatted as a string
    import vex_memory
    vex_memory.persist_document("last_deep_dream", payload)
    print("WROTE=encrypted-store:last_deep_dream")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
