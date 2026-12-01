"""Batch 36: VEX CORE — real, boring numbers about how the brain behaved.

Counts only. No chat, no memories, no keys. Safe to show on a card and
safe to write to a small JSON file in the save folder.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable

FILENAME = "core_stats.json"
_lock = threading.Lock()
_default: "CoreStats | None" = None


class CoreStats:
    def __init__(self, path: str | Path | None = None,
                 clock: Callable[[], float] | None = None) -> None:
        self.path = Path(path) if path is not None else None
        self.clock = clock or time.time
        self.replies = 0
        self.local_util = 0
        self.model_replies = 0
        self.cache_hits = 0
        self.last_ms = 0
        self.last_source = ""
        self.last_at = 0.0
        self.anim_skipped_hidden = 0
        self.anim_skipped_idle = 0
        self.idle_cpu_pct: float | None = None
        self.power_mode = "normal"
        if self.path is not None:
            self.load()

    def record(self, source: str | None, elapsed_ms: float, cache_hit: bool = False) -> None:
        with _lock:
            self.replies += 1
            self.last_ms = max(0, int(round(elapsed_ms)))
            self.last_source = source or ""
            self.last_at = float(self.clock())
            if cache_hit or (source or "").lower() == "cache":
                self.cache_hits += 1
            s = (source or "").lower()
            if "vex-tools" in s or s.startswith("vex tools"):
                self.local_util += 1
            elif s in ("ollama", "ollama-fallback", "groq", "cloud") or "ollama" in s or "groq" in s:
                self.model_replies += 1
            self.save()

    def note_skip(self, hidden: bool = False, idle: bool = False) -> None:
        with _lock:
            if hidden:
                self.anim_skipped_hidden += 1
            elif idle:
                self.anim_skipped_idle += 1

    def set_power_mode(self, mode: str) -> None:
        with _lock:
            self.power_mode = (mode or "normal")[:32]

    def set_idle_cpu(self, pct: float | None) -> None:
        with _lock:
            if pct is None:
                return
            try:
                self.idle_cpu_pct = round(float(pct), 2)
            except (TypeError, ValueError):
                return
            self.save()

    def snapshot(self, memories: int, power_mode: str | None = None,
                 idle_cpu: float | None = None) -> str:
        mode = power_mode if power_mode is not None else self.power_mode
        cpu = idle_cpu if idle_cpu is not None else self.idle_cpu_pct
        brain = self.last_source or "—"
        timing = "—" if self.replies == 0 else f"{self.last_ms} ms"
        cpu_s = "—" if cpu is None else f"{cpu:.1f}%"
        return (
            f"Memories stored: {memories}\n"
            f"Replies this install: {self.replies}  ·  on-device tools: {self.local_util}  "
            f"·  model: {self.model_replies}  ·  cache hits: {self.cache_hits}\n"
            f"Last brain: {brain}\n"
            f"Last response: {timing}\n"
            f"Power mode: {mode}\n"
            f"Idle CPU (last measured): {cpu_s}\n"
            f"Animation skips while hidden / idle: "
            f"{self.anim_skipped_hidden} / {self.anim_skipped_idle}"
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "replies": self.replies,
            "localUtil": self.local_util,
            "modelReplies": self.model_replies,
            "cacheHits": self.cache_hits,
            "lastMs": self.last_ms,
            "lastSource": self.last_source,
            "lastAt": self.last_at,
            "animSkippedHidden": self.anim_skipped_hidden,
            "animSkippedIdle": self.anim_skipped_idle,
            "idleCpuPct": self.idle_cpu_pct,
            "powerMode": self.power_mode,
        }

    def load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            obj = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(obj, dict):
            return
        self.replies = int(obj.get("replies") or 0)
        self.local_util = int(obj.get("localUtil") or 0)
        self.model_replies = int(obj.get("modelReplies") or 0)
        self.cache_hits = int(obj.get("cacheHits") or 0)
        self.last_ms = int(obj.get("lastMs") or 0)
        self.last_source = str(obj.get("lastSource") or "")
        self.last_at = float(obj.get("lastAt") or 0)
        self.anim_skipped_hidden = int(obj.get("animSkippedHidden") or 0)
        self.anim_skipped_idle = int(obj.get("animSkippedIdle") or 0)
        cpu = obj.get("idleCpuPct")
        try:
            self.idle_cpu_pct = None if cpu is None else float(cpu)
        except (TypeError, ValueError):
            self.idle_cpu_pct = None
        self.power_mode = str(obj.get("powerMode") or "normal")

    def save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name("." + self.path.name + ".tmp")
            tmp.write_text(json.dumps(self.as_dict()), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass


def default_path(store: Any | None = None) -> Path:
    import os
    override = os.environ.get("VEX_CORESTATS")
    if override:
        return Path(override)
    base = getattr(store, "path", None) if store is not None else None
    if base:
        return Path(base).with_name(FILENAME)
    import vex_memory
    return vex_memory._save_dir() / FILENAME


def open_stats(store: Any | None = None, path: str | Path | None = None) -> CoreStats:
    global _default
    p = Path(path) if path is not None else default_path(store)
    with _lock:
        if _default is not None and _default.path == p:
            return _default
        _default = CoreStats(p)
        return _default


def reset_for_tests() -> None:
    global _default
    with _lock:
        _default = None
