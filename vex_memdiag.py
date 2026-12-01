"""Opt-in local memory diagnostics for Vex.

Off by default. Enable with env VEX_MEMDIAG=1 or a `memdiag.flag` file in
the save directory. Writes JSON lines to memdiag.jsonl (counts and sizes
only — no prompts, tokens, paths to secrets, or chat text).
"""
from __future__ import annotations

import collections
import json
import os
import threading
import time
import tracemalloc
from pathlib import Path
from typing import Any

ENV_NAME = "VEX_MEMDIAG"
FLAG_NAME = "memdiag.flag"
LOG_NAME = "memdiag.jsonl"
INTERVAL_S = 120.0
FIRST_DELAY_S = 15.0
TOP_N = 15

_started = False
_prev_snap = None
_lock = threading.Lock()


def _save_dir() -> Path:
    try:
        import state as st
        return st.save_dir()
    except Exception:
        return Path(os.environ.get("LOCALAPPDATA") or "/tmp") / "Vex"


def enabled() -> bool:
    raw = (os.environ.get(ENV_NAME) or "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    try:
        return (_save_dir() / FLAG_NAME).is_file()
    except Exception:
        return False


def flag_path() -> Path:
    return _save_dir() / FLAG_NAME


def log_path() -> Path:
    return _save_dir() / LOG_NAME


def maybe_start() -> bool:
    """Start tracemalloc early when diagnostics are on. Cheap no-op otherwise."""
    global _started
    if not enabled():
        return False
    with _lock:
        if _started:
            return True
        try:
            if not tracemalloc.is_tracing():
                tracemalloc.start(8)
        except Exception:
            pass
        _started = True
        return True


def _tk_image_count(root: Any) -> int | None:
    if root is None:
        return None
    try:
        names = root.call("image", "names") if hasattr(root, "call") else root.tk.call("image", "names")
        return len(root.tk.splitlist(names))
    except Exception:
        try:
            return len(root.image_names())
        except Exception:
            return None


def _after_count(root: Any) -> int | None:
    if root is None:
        return None
    try:
        info = root.tk.call("after", "info")
        return len(root.tk.splitlist(info))
    except Exception:
        return None


def _canvas_item_count(app: Any) -> int | None:
    try:
        canvas = getattr(app, "canvas", None)
        if canvas is None:
            return None
        return len(canvas.find_all())
    except Exception:
        return None


def _transcript_lines(app: Any) -> int | None:
    try:
        menu = getattr(app, "menu", None)
        tr = getattr(menu, "transcript", None) if menu is not None else None
        if tr is None:
            return None
        return int(float(tr.index("end-1c").split(".")[0]))
    except Exception:
        return None


def _file_size(path: Path) -> int | None:
    try:
        return path.stat().st_size if path.exists() else 0
    except OSError:
        return None


def _gc_counts() -> dict[str, Any]:
    """Cheap GC stats. Do not walk gc.get_objects() — that freezes the UI."""
    import gc
    row: dict[str, Any] = {}
    try:
        row["counts"] = [int(x) for x in gc.get_count()]
    except Exception:
        pass
    try:
        stats = []
        for s in gc.get_stats():
            stats.append({
                "collections": int(s.get("collections") or 0),
                "collected": int(s.get("collected") or 0),
                "uncollectable": int(s.get("uncollectable") or 0),
            })
        row["gens"] = stats
    except Exception:
        pass
    return row


def _tracemalloc_diff(limit: int = TOP_N) -> list[dict[str, Any]]:
    global _prev_snap
    if not tracemalloc.is_tracing():
        return []
    try:
        snap = tracemalloc.take_snapshot()
        # Drop frames from this module so the logger itself is quiet.
        snap = snap.filter_traces((
            tracemalloc.Filter(False, __file__),
        ))
        prev = _prev_snap
        _prev_snap = snap
        if prev is None:
            stats = snap.statistics("lineno")[:limit]
            rows = []
            for st in stats:
                rows.append({
                    "file": Path(st.traceback[0].filename).name[:80] if st.traceback else "",
                    "line": int(st.traceback[0].lineno) if st.traceback else 0,
                    "size": int(st.size),
                    "count": int(st.count),
                })
            return rows
        rows = []
        for st in snap.compare_to(prev, "lineno")[:limit]:
            rows.append({
                "file": Path(st.traceback[0].filename).name[:80] if st.traceback else "",
                "line": int(st.traceback[0].lineno) if st.traceback else 0,
                "size_diff": int(st.size_diff),
                "count_diff": int(st.count_diff),
                "size": int(st.size),
            })
        return rows
    except Exception:
        return []


def collect(app: Any | None = None) -> dict[str, Any]:
    """One snapshot. Safe to call when disabled; still returns a dict."""
    maybe_start()
    ws = None
    try:
        import vex_perf
        ws = vex_perf.working_set_bytes()
    except Exception:
        ws = None
    root = getattr(app, "root", None) if app is not None else None
    photo_cache = None
    try:
        import art
        photo_cache = len(getattr(art, "_photos", {}) or {})
    except Exception:
        pass
    save = _save_dir()
    row: dict[str, Any] = {
        "ts": time.time(),
        "pid": os.getpid(),
        "ws": ws,
        "threads": threading.active_count(),
        "tk_images": _tk_image_count(root),
        "after_callbacks": _after_count(root),
        "canvas_items": _canvas_item_count(app),
        "photo_cache": photo_cache,
        "transcript_lines": _transcript_lines(app),
        "events_bytes": _file_size(save / "events.jsonl"),
        "sqlite_bytes": _file_size(save / "vex_memory.sqlite"),
        "wal_bytes": _file_size(save / "vex_memory.sqlite-wal"),
        "gc": _gc_counts(),
        "trace_top": _tracemalloc_diff(),
    }
    return row


def maybe_snapshot(app: Any | None = None) -> dict[str, Any] | None:
    """Write one line if diagnostics are on. Returns the row, or None if off."""
    if not enabled():
        return None
    row = collect(app)
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    except OSError:
        pass
    return row


def next_delay(first: bool = False) -> float:
    return FIRST_DELAY_S if first else INTERVAL_S
