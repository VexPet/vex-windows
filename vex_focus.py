"""Recent foreground window titles for the resume brief.

Uses only GetForegroundWindow / GetWindowText (and a process image name
for filter hints). No hooks, screenshots, or keystrokes. Titles that look
private or like a password manager are dropped. The operator can turn
this off. The brief shows titles only after an idle gap or when asked.
"""
from __future__ import annotations

import re
import time
from typing import Any

KV_ENABLED = "focus_enabled"
KV_RING = "focus_ring"
KV_GUARD = "focus_guard_enabled"
KV_SWITCHES = "focus_switches"
KV_NUDGE = "focus_guard_nudge"
RING_MAX = 10
SWITCH_LOG_MAX = 40
SAMPLE_GAP = 8.0
DWELL_SEC = 45 * 60
SWITCH_COUNT = 15
SWITCH_WINDOW = 5 * 60
NUDGE_GAP = 20 * 60

_PRIVATE_TITLE = re.compile(
    r"\b(incognito|inprivate|in-private|private browsing|private window|"
    r"1password|bitwarden|lastpass|keepass(?:xc)?|dashlane|nordpass|"
    r"proton pass|roboform|enpass|password manager|credential manager|"
    r"windows security|sign[- ]in|auth\.?\s*prompt)\b",
    re.I,
)
_PRIVATE_EXE = re.compile(
    r"(1password|bitwarden|lastpass|keepassxc|keepass|dashlane|nordpass|"
    r"proton-pass|protonpass|roboform|enpass|windowshello|credentialui)",
    re.I,
)

_ring: list[dict[str, Any]] = []
_enabled: bool | None = None
_guard_enabled: bool | None = None
_last_sample_at = 0.0
_last_key = ""
_switches: list[dict[str, Any]] = []
_switches_loaded = False
_dwell_key = ""
_dwell_start = 0.0
_last_nudge_at = 0.0
_fs_api: Any = None


def _store_get(store: Any | None, key: str, default: Any) -> Any:
    if store is None:
        return default
    try:
        val = store.get_kv(key, default)
        return default if val is None else val
    except Exception:
        return default


def _store_set(store: Any | None, key: str, value: Any) -> None:
    if store is None:
        return
    try:
        store.set_kv(key, value)
    except Exception:
        pass


def is_enabled(store: Any | None = None) -> bool:
    global _enabled
    if _enabled is not None:
        return bool(_enabled)
    val = _store_get(store, KV_ENABLED, True)
    _enabled = bool(val if val is not None else True)
    return _enabled


def set_enabled(on: bool, store: Any | None = None) -> bool:
    global _enabled
    _enabled = bool(on)
    _store_set(store, KV_ENABLED, _enabled)
    return _enabled


def is_private(title: str, exe: str = "") -> bool:
    text = (title or "").strip()
    if not text:
        return True
    if _PRIVATE_TITLE.search(text):
        return True
    name = (exe or "").replace("\\", "/").split("/")[-1]
    if name and _PRIVATE_EXE.search(name):
        return True
    return False


def _load_ring(store: Any | None) -> list[dict[str, Any]]:
    global _ring
    if _ring:
        return _ring
    rows = _store_get(store, KV_RING, []) or []
    if isinstance(rows, list):
        _ring = [dict(r) for r in rows if isinstance(r, dict) and r.get("title")]
    return _ring


def _save_ring(store: Any | None) -> None:
    _store_set(store, KV_RING, list(_ring[-RING_MAX:]))


def record(title: str, exe: str = "", *, now: float | None = None,
           store: Any | None = None) -> dict[str, Any] | None:
    """Append a title to the ring if enabled, non-private, and not a repeat."""
    if not is_enabled(store):
        return None
    text = " ".join((title or "").split())[:160]
    if is_private(text, exe):
        return None
    global _last_key
    key = text.lower() + "|" + (exe or "").lower()
    if key == _last_key:
        return None
    _last_key = key
    _load_ring(store)
    item = {
        "title": text,
        "exe": (exe or "").replace("\\", "/").split("/")[-1][:80],
        "at": time.time() if now is None else float(now),
    }
    global _ring
    _ring.append(item)
    _ring = _ring[-RING_MAX:]
    _save_ring(store)
    _note_dwell(text, exe, item["at"])
    _record_switch(item, store)
    return item


def recent(store: Any | None = None) -> list[dict[str, Any]]:
    return list(_load_ring(store)[-RING_MAX:])


def resume_line(store: Any | None = None) -> str:
    rows = recent(store)
    if not rows:
        return ""
    titles: list[str] = []
    seen = set()
    for row in reversed(rows):
        title = (row.get("title") or "").strip()
        low = title.lower()
        if not title or low in seen:
            continue
        seen.add(low)
        titles.append(title[:70])
        if len(titles) >= 3:
            break
    if not titles:
        return ""
    return "Last at: " + " · ".join(reversed(titles))


def _foreground() -> tuple[str, str] | None:
    """Return (title, exe) for the current foreground window, or None."""
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return None
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        length = int(user32.GetWindowTextLengthW(hwnd) or 0)
        buf = ctypes.create_unicode_buffer(max(length, 1) + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value or ""
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        exe = ""
        if pid.value:
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
            if handle:
                try:
                    size = wintypes.DWORD(32768)
                    pathbuf = ctypes.create_unicode_buffer(32768)
                    q = getattr(kernel32, "QueryFullProcessImageNameW", None)
                    if q and q(handle, 0, pathbuf, ctypes.byref(size)):
                        exe = pathbuf.value or ""
                finally:
                    kernel32.CloseHandle(handle)
        return title, exe
    except Exception:
        return None


def sample(store: Any | None = None, *, now: float | None = None,
           force: bool = False) -> dict[str, Any] | None:
    """Low-rate poll. Safe to call from the 15s desk tick. Never raises."""
    if not is_enabled(store):
        return None
    ts = time.time() if now is None else float(now)
    global _last_sample_at
    if not force and (ts - _last_sample_at) < SAMPLE_GAP:
        return None
    _last_sample_at = ts
    pair = _foreground()
    if not pair:
        return None
    title, exe = pair
    _note_dwell(title, exe, ts)
    return record(title, exe, now=ts, store=store)


def is_guard_enabled(store: Any | None = None) -> bool:
    global _guard_enabled
    if _guard_enabled is not None:
        return bool(_guard_enabled)
    val = _store_get(store, KV_GUARD, True)
    _guard_enabled = bool(val if val is not None else True)
    return _guard_enabled


def set_guard_enabled(on: bool, store: Any | None = None) -> bool:
    global _guard_enabled
    _guard_enabled = bool(on)
    _store_set(store, KV_GUARD, _guard_enabled)
    return _guard_enabled


def _load_switches(store: Any | None) -> list[dict[str, Any]]:
    global _switches, _switches_loaded
    if _switches_loaded:
        return _switches
    rows = _store_get(store, KV_SWITCHES, []) or []
    if isinstance(rows, list):
        _switches = [dict(r) for r in rows if isinstance(r, dict) and r.get("at")]
    _switches_loaded = True
    return _switches


def _save_switches(store: Any | None) -> None:
    _store_set(store, KV_SWITCHES, list(_switches[-SWITCH_LOG_MAX:]))


def _note_dwell(title: str, exe: str, ts: float) -> None:
    global _dwell_key, _dwell_start
    key = (" ".join((title or "").split())[:160]).lower() + "|" + (exe or "").lower()
    if key != _dwell_key:
        _dwell_key = key
        _dwell_start = float(ts)
    elif not _dwell_start:
        _dwell_start = float(ts)


def _record_switch(item: dict[str, Any], store: Any | None) -> None:
    global _switches
    _load_switches(store)
    _switches.append({"at": item.get("at"), "title": item.get("title"), "exe": item.get("exe")})
    _switches = _switches[-SWITCH_LOG_MAX:]
    _save_switches(store)


def switches_since(store: Any | None, start: float) -> list[dict[str, Any]]:
    rows = _load_switches(store)
    return [r for r in rows if float(r.get("at") or 0) >= float(start)]


def current_dwell(*, now: float | None = None) -> float:
    if not _dwell_start:
        return 0.0
    ts = time.time() if now is None else float(now)
    return max(0.0, ts - float(_dwell_start))


def _fullscreen_api() -> Any:
    global _fs_api
    if _fs_api is not None:
        return _fs_api
    try:
        import ctypes
        from ctypes import wintypes

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        user32 = ctypes.WinDLL("user32")
        _fs_api = (user32, RECT, MONITORINFO, ctypes)
        return _fs_api
    except Exception:
        _fs_api = False
        return None


def is_fullscreen() -> bool:
    """True when the foreground window covers its monitor. Cached ctypes types."""
    api = _fullscreen_api()
    if not api:
        return False
    user32, RECT, MONITORINFO, ctypes = api
    try:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        win = RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(win)):
            return False
        MONITOR_DEFAULTTONEAREST = 2
        mon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        if not mon:
            return False
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(mon, ctypes.byref(info)):
            return False
        monr = info.rcMonitor
        # A couple of pixels of tolerance for borders / scaling.
        return (
            win.left <= monr.left + 2
            and win.top <= monr.top + 2
            and win.right >= monr.right - 2
            and win.bottom >= monr.bottom - 2
        )
    except Exception:
        return False


def _nudge_at(store: Any | None) -> float:
    global _last_nudge_at
    if _last_nudge_at:
        return float(_last_nudge_at)
    raw = _store_get(store, KV_NUDGE, {}) or {}
    if isinstance(raw, dict):
        try:
            _last_nudge_at = float(raw.get("at") or 0)
        except (TypeError, ValueError):
            _last_nudge_at = 0.0
    return float(_last_nudge_at or 0)


def _mark_nudge(store: Any | None, ts: float, kind: str) -> None:
    global _last_nudge_at
    _last_nudge_at = float(ts)
    _store_set(store, KV_NUDGE, {"at": _last_nudge_at, "kind": kind})


def maybe_nudge(store: Any | None = None, *, now: float | None = None,
                sleeping: bool = False, fullscreen: bool | None = None,
                quiet: bool | None = None) -> dict[str, Any] | None:
    """Gentle dwell / hop reminder. At most once per 20 minutes. No extra timers."""
    if not is_enabled(store) or not is_guard_enabled(store):
        return None
    if sleeping:
        return None
    if quiet is None:
        try:
            import vex_triggers
            quiet = bool(vex_triggers.in_quiet_hours())
        except Exception:
            quiet = False
    if quiet:
        return None
    if fullscreen is None:
        fullscreen = is_fullscreen()
    if fullscreen:
        return None
    ts = time.time() if now is None else float(now)
    if (ts - _nudge_at(store)) < NUDGE_GAP:
        return None
    hops = switches_since(store, ts - SWITCH_WINDOW)
    if len(hops) >= SWITCH_COUNT:
        _mark_nudge(store, ts, "switching")
        return {
            "ok": True,
            "kind": "switching",
            "text": (
                "That's a lot of app-hopping in five minutes. "
                "A short pause, a stretch, or a cup of tea might help."
            ),
        }
    dwell = current_dwell(now=ts)
    if dwell >= DWELL_SEC:
        title = ""
        rows = recent(store)
        if rows:
            title = (rows[-1].get("title") or "").strip()[:60]
        where = f" in “{title}”" if title else ""
        minutes = int(dwell // 60)
        _mark_nudge(store, ts, "dwell")
        return {
            "ok": True,
            "kind": "dwell",
            "text": (
                f"You've been in one window{where} for about {minutes} minutes. "
                "A stretch or a cup of tea wouldn't hurt."
            ),
        }
    return None


def reset_for_tests() -> None:
    global _ring, _enabled, _last_sample_at, _last_key
    global _guard_enabled, _switches, _switches_loaded
    global _dwell_key, _dwell_start, _last_nudge_at
    _ring = []
    _enabled = None
    _guard_enabled = None
    _last_sample_at = 0.0
    _last_key = ""
    _switches = []
    _switches_loaded = True  # keep tests from loading a leftover store
    _dwell_key = ""
    _dwell_start = 0.0
    _last_nudge_at = 0.0
