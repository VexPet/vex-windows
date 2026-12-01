#!/usr/bin/env python3
"""One-shot live Groq + tool test. Never prints the key; only its length."""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import cloud
import state as st
from learn import Mind


def main() -> int:
    key = cloud.groq_key()
    print(f"GROQ_LEN={len(key)}")
    print(f"STATUS={cloud.brain_status()}")
    if not key:
        print("RESULT=waiting_on_key")
        return 2
    state, _ = st.load_state()
    mind = Mind()
    # One chat round-trip that should trigger the laptop_health tool.
    prompt = "Give me a short laptop health check — CPU, RAM, disk, battery and uptime, please."
    result = cloud.converse(prompt, state, mind)
    text = (result.get("text") or "").replace("\n", " ")[:240]
    print(f"SOURCE={result.get('source')}")
    print(f"MODEL={result.get('model')}")
    print(f"TOOLS={','.join(result.get('tools_used') or []) or 'none'}")
    print(f"EXTRACTED={result.get('extracted')}")
    print("REPLY=" + text.encode("ascii", "replace").decode("ascii"))
    ok = result.get("source") == "groq" and "laptop_health" in (result.get("tools_used") or [])
    print("RESULT=" + ("pass" if ok else "fail"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
