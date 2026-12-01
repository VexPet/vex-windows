"""Batch 20 performance helpers: crash-log bounds, healthcheck scoping,
working-set caps, and prompt-free latency events.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

# Crash log: rotate when it exceeds MAX, keep the most recent KEEP bytes.
CRASH_LOG_MAX_BYTES = 64 * 1024
CRASH_LOG_KEEP_BYTES = 24 * 1024

# SQLite WAL autocheckpoint in pages (4 KiB each). 200 pages ~= 800 KiB.
WAL_AUTOCHECKPOINT_PAGES = 200
WAL_CHECKPOINT_INTERVAL_S = 180.0

# Trim PhotoImage / transcript caches if the process working set exceeds this.
WS_TRIM_BYTES = 70 * 1024 * 1024
PHOTO_CACHE_MAX = 120
TRANSCRIPT_MAX_LINES = 200

# Tick bases: active motion stays at 80 ms so leaps/walks stay smooth.
# Hover is 160 ms (~6 position updates/s) because the hover sprite itself
# is only 3.2 fps. Sitting/sleep can be slower.
TICK_ACTIVE_MS = 80
TICK_HOVER_MS = 160
TICK_IDLE_MS = 250
TICK_SLEEP_MS = 400

EVENT_CAP = 400
_START_RE = re.compile(r"^===== start \S+ pid=(\d+) =====", re.MULTILINE)

# Latency event details may only carry short enums / numbers — never prompts.
_BLOCKED_DETAIL = (
    "prompt", "content", "text", "message", "reply", "input", "output",
    "body", "history", "pack", "context", "user", "query", "completion",
)
_ALLOWED_STR = {
    "source", "model", "kind", "ok", "error_class", "status", "call",
    "retry_after",
}


def crash_section(text: str, pid: int | None = None) -> str:
    """Return the current process's start section of crash.log.

    If *pid* is given, prefer that process's last start marker. Otherwise use
    the last start section. If the log has no start markers (unit tests),
    return the whole text so POST_APPLY_CRASH / Traceback still apply.
    """
    raw = text or ""
    matches = list(_START_RE.finditer(raw))
    if not matches:
        return raw
    chosen = matches[-1]
    if pid is not None:
        for m in reversed(matches):
            try:
                if int(m.group(1)) == int(pid):
                    chosen = m
                    break
            except (TypeError, ValueError):
                continue
    start = chosen.start()
    nxt = _START_RE.search(raw, chosen.end())
    end = nxt.start() if nxt else len(raw)
    return raw[start:end]


def rotate_crash_log(path: str | Path | None, *,
                     max_bytes: int = CRASH_LOG_MAX_BYTES,
                     keep_bytes: int = CRASH_LOG_KEEP_BYTES) -> dict[str, Any]:
    """If crash.log is over max_bytes, keep only the trailing keep_bytes.

    The cut is moved back to the previous start marker when one exists in
    the tail, so a start section is not bisected.
    """
    if path is None:
        return {"ok": False, "reason": "no path"}
    p = Path(path)
    try:
        if not p.exists():
            return {"ok": True, "rotated": False, "bytes": 0}
        size = p.stat().st_size
        if size <= max_bytes:
            return {"ok": True, "rotated": False, "bytes": size}
        keep = max(1024, int(keep_bytes))
        with p.open("rb") as fh:
            fh.seek(max(0, size - keep))
            tail = fh.read()
        # Prefer splitting on a start marker so we keep whole sections.
        text = tail.decode("utf-8", errors="replace")
        idx = text.find("===== start ")
        if idx > 0:
            text = text[idx:]
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, p)
        return {"ok": True, "rotated": True, "bytes": len(text.encode("utf-8"))}
    except OSError as exc:
        return {"ok": False, "reason": type(exc).__name__}


_PMC_API = None


def _windows_pmc_api():
    """PROCESS_MEMORY_COUNTERS_EX + GetProcessMemoryInfo, loaded once."""
    global _PMC_API
    if _PMC_API is not None:
        return _PMC_API
    import ctypes
    from ctypes import wintypes

    class _PMC(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivateUsage", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.GetCurrentProcess.argtypes = []
    fns = []
    try:
        fns.append(kernel32.K32GetProcessMemoryInfo)
    except AttributeError:
        pass
    try:
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        fns.append(psapi.GetProcessMemoryInfo)
    except (AttributeError, OSError):
        pass
    for fn in fns:
        fn.restype = wintypes.BOOL
        fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PMC), wintypes.DWORD]
    _PMC_API = {"ctypes": ctypes, "PMC": _PMC, "kernel32": kernel32, "fns": fns}
    return _PMC_API


def working_set_bytes() -> int | None:
    """Current process working set, or None if it cannot be read."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            api = _windows_pmc_api()
            _PMC = api["PMC"]
            kernel32 = api["kernel32"]
            handle = kernel32.GetCurrentProcess()
            info = _PMC()
            info.cb = ctypes.sizeof(_PMC)
            for fn in api["fns"]:
                if fn(handle, ctypes.byref(info), info.cb):
                    return int(info.WorkingSetSize)
        except Exception:
            pass
        return None
    try:
        # Linux: statm rss pages.
        with open("/proc/self/statm", "r", encoding="ascii") as fh:
            parts = fh.read().split()
        return int(parts[1]) * os.sysconf("SC_PAGESIZE")
    except Exception:
        try:
            import resource
            usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            # Linux ru_maxrss is KiB; macOS is bytes. Treat >= 1e7 as bytes.
            return int(usage if usage > 10_000_000 else usage * 1024)
        except Exception:
            return None


def _sanitize_details(details: dict[str, Any] | None) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for key, value in (details or {}).items():
        name = str(key or "").strip()
        low = name.lower().replace("-", "_")
        if not name or any(tok in low for tok in _BLOCKED_DETAIL):
            continue
        if isinstance(value, bool):
            clean[name] = value
        elif isinstance(value, int) and not isinstance(value, bool):
            clean[name] = int(value)
        elif isinstance(value, float):
            clean[name] = round(float(value), 3)
        elif isinstance(value, str) and low in _ALLOWED_STR:
            clean[name] = value.strip()[:64]
        elif value is None and low in _ALLOWED_STR:
            continue
    return clean


def _events_path() -> Path:
    try:
        import state as st
        return st.save_dir() / "events.jsonl"
    except Exception:
        return Path(os.environ.get("LOCALAPPDATA") or "/tmp") / "Vex" / "events.jsonl"


def log_latency(kind: str, details: dict[str, Any] | None = None, *,
                path: Path | None = None, **fields: Any) -> None:
    """Append a prompt-free latency event to events.jsonl (capped)."""
    payload = _sanitize_details({**(details or {}), **fields})
    event = {
        "ts": time.time(),
        "type": "latency",
        "details": {"kind": (kind or "call")[:32], **payload},
        "tick": 0,
    }
    dest = Path(path) if path is not None else _events_path()
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        existing: list[dict[str, Any]] = []
        if dest.exists():
            try:
                for line in dest.read_text(encoding="utf-8", errors="replace").splitlines()[-EVENT_CAP:]:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(row, dict):
                        existing.append(row)
            except OSError:
                existing = []
        existing.append(event)
        existing = existing[-EVENT_CAP:]
        fd, tmp = tempfile.mkstemp(prefix=f".{dest.name}.", dir=str(dest.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                for row in existing:
                    handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, dest)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    except OSError:
        pass


def _tk_image_count(app: Any | None) -> int | None:
    try:
        root = getattr(app, "root", None) if app is not None else None
        if root is None:
            return None
        return len(root.image_names())
    except Exception:
        return None


def _return_working_set_to_os() -> bool:
    """Ask Windows to drop unused pages after we have really freed images."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.GetCurrentProcess.argtypes = []
        handle = kernel32.GetCurrentProcess()
        try:
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            fn = psapi.EmptyWorkingSet
        except (AttributeError, OSError):
            fn = getattr(kernel32, "K32EmptyWorkingSet", None)
            if fn is None:
                return False
        fn.restype = wintypes.BOOL
        fn.argtypes = [wintypes.HANDLE]
        return bool(fn(handle))
    except Exception:
        return False


def maybe_trim_caches(app: Any | None = None, *, force: bool = False,
                      limit: int = WS_TRIM_BYTES) -> dict[str, Any]:
    """If working set or Tk image count is high (or force=True), evict spare
    sprite frames (and delete the Tk images), trim the transcript, and run gc.
    """
    ws = working_set_bytes()
    tk_n = _tk_image_count(app)
    cache_n = None
    try:
        import art
        cache_n = len(getattr(art, "_photos", {}) or {})
        cap = int(getattr(art, "PHOTO_CACHE_MAX", PHOTO_CACHE_MAX) or PHOTO_CACHE_MAX)
    except Exception:
        cap = PHOTO_CACHE_MAX
    over_ws = ws is not None and ws >= limit
    over_images = tk_n is not None and tk_n > cap + 16
    # If WS cannot be read (older helper failed on Windows), still evict
    # when the Python cache is at cap or Tk is holding leftover images.
    over_cache = cache_n is not None and cache_n > cap
    should = force or over_ws or over_images or over_cache or (ws is None and (tk_n or 0) > 8)
    trimmed = False
    removed = 0
    if should:
        try:
            import art
            stage = ""
            pose = ""
            photo = None
            if app is not None:
                stage = str((getattr(app, "state", {}) or {}).get("stage") or "kit")
                pose = str(getattr(app, "pose", "") or "")
                photo = getattr(app, "_photo", None)
            if hasattr(art, "trim_cache"):
                removed = int(art.trim_cache(keep_stage=stage, keep_pose=pose,
                                             keep_photo=photo) or 0)
                trimmed = True
        except Exception:
            pass
        try:
            menu = getattr(app, "menu", None) if app is not None else None
            if menu is not None and hasattr(menu, "trim_transcript"):
                menu.trim_transcript(TRANSCRIPT_MAX_LINES)
                trimmed = True
        except Exception:
            pass
        try:
            canvas = getattr(app, "canvas", None) if app is not None else None
            if canvas is not None:
                n_items = len(canvas.find_all())
                # A normal frame is a handful of items; a pile means delete-all
                # was skipped. Clear and force a redraw.
                if n_items > 80:
                    canvas.delete("all")
                    if hasattr(app, "redraw"):
                        app.redraw(force=True)
                    trimmed = True
        except Exception:
            pass
        try:
            import gc
            gc.collect()
        except Exception:
            pass
        if trimmed and (over_ws or over_images or force):
            _return_working_set_to_os()
    return {
        "ok": True,
        "trimmed": trimmed,
        "ws": ws,
        "tk_images": tk_n,
        "removed": removed,
    }
