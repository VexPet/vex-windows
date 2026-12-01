"""Quiet laptop watchman: sustained CPU/RAM pressure, approval-only close.

Low-overhead sampling. Silent when load is normal and silent during quiet
hours (23:00–07:00) unless the operator queries it. Never offers to close a
protected process and never terminates anything without an explicit approve.
"""
from __future__ import annotations

import os
import threading
import time
from collections import deque
from typing import Any, Callable

CPU_LIMIT = 75.0
CPU_STREAK = 3
RAM_PRESSURE = 85.0
RAM_UNDER_BYTES = int(1.2 * 1024 ** 3)
RAM_SOLO_BYTES = int(2.0 * 1024 ** 3)
SAMPLE_INTERVAL = 15.0
HISTORY_SIZE = 8
DISMISS_COOLDOWN = 2 * 3600
MAX_ALERT_TEXT = 240

# Hard-coded denylist. Names are matched case-insensitively without .exe.
PROTECTED_EXACT = frozenset({
    "system", "registry", "smss", "csrss", "wininit", "services", "lsass",
    "svchost", "dwm", "explorer", "winlogon", "fontdrvhost", "lsm",
    "conhost", "idle", "memory compression", "secure system",
    "python", "pythonw", "py", "cloudflared",
    "msmpeng", "nissrv", "mpdefendercoreservice", "securityhealthservice",
    "securityhealthsystray", "smartscreen", "mssense", "sensecmcore",
})
PROTECTED_PREFIXES = (
    "grok", "cursor", "msmpeng", "securityhealth", "mpdefender",
    "antimalware", "defender",
)
PROTECTED_PIDS = frozenset({0, 4})

_lock = threading.RLock()
_history: deque[dict[str, Any]] = deque(maxlen=HISTORY_SIZE)
_prev_cpu: dict[int, tuple[int, float]] = {}
_alert: dict[str, Any] | None = None
_dismissed: dict[str, float] = {}
_sample_fn: Callable[[], dict[str, Any]] | None = None
_kill_fn: Callable[[int, str], dict[str, Any]] | None = None
_now_fn: Callable[[], float] | None = None
_last_sample_at = 0.0


def _now() -> float:
    return float(_now_fn()) if _now_fn else time.time()


def _norm_name(name: str) -> str:
    raw = (name or "").strip().lower()
    if raw.endswith(".exe"):
        raw = raw[:-4]
    return raw


def is_protected(name: str, pid: int | None = None) -> bool:
    """True for Windows system, Vex, tunnel, editor, and antivirus processes."""
    if pid is not None and int(pid) in PROTECTED_PIDS:
        return True
    n = _norm_name(name)
    if not n:
        return True
    if n in PROTECTED_EXACT:
        return True
    return any(n.startswith(p) or p in n for p in PROTECTED_PREFIXES)


def reset_state() -> None:
    """Test helper. Clears in-memory samples and the active alert."""
    global _alert, _last_sample_at
    with _lock:
        _history.clear()
        _prev_cpu.clear()
        _alert = None
        _dismissed.clear()
        _last_sample_at = 0.0


def set_hooks(*, sample_fn=None, kill_fn=None, now_fn=None) -> None:
    """Test hooks. Pass None to restore defaults."""
    global _sample_fn, _kill_fn, _now_fn
    _sample_fn = sample_fn
    _kill_fn = kill_fn
    _now_fn = now_fn


def dismiss_key(pid: int, reason: str) -> str:
    return f"{int(pid)}:{reason}"


def classify_process(proc: dict[str, Any], ram_used_percent: float | None) -> str | None:
    """Return 'cpu' or 'ram' when a non-protected process crosses a threshold."""
    if is_protected(str(proc.get("name") or ""), proc.get("pid")):
        return None
    cpu = float(proc.get("cpu_percent") or 0.0)
    ram = int(proc.get("ram_bytes") or 0)
    if cpu >= CPU_LIMIT:
        return "cpu"
    if ram >= RAM_SOLO_BYTES:
        return "ram"
    if (ram_used_percent or 0) >= RAM_PRESSURE and ram >= RAM_UNDER_BYTES:
        return "ram"
    return None


def _pick_candidate(history: list[dict[str, Any]]) -> dict[str, Any] | None:
    if len(history) < 2:
        return None
    # Prefer a CPU streak (needs CPU_STREAK samples) over a shorter RAM streak.
    needed = {"cpu": CPU_STREAK, "ram": 2}
    tallies: dict[tuple[int, str], dict[str, Any]] = {}
    for snap in history:
        ram_pct = snap.get("ram_used_percent")
        seen = set()
        for proc in snap.get("processes") or []:
            reason = classify_process(proc, ram_pct)
            if not reason:
                continue
            pid = int(proc.get("pid") or 0)
            key = (pid, reason)
            if key in seen:
                continue
            seen.add(key)
            row = tallies.setdefault(key, {
                "pid": pid,
                "name": proc.get("name") or "process",
                "reason": reason,
                "streak": 0,
                "cpu_percent": 0.0,
                "ram_bytes": 0,
                "tail": True,
            })
            row["name"] = proc.get("name") or row["name"]
            row["cpu_percent"] = float(proc.get("cpu_percent") or 0.0)
            row["ram_bytes"] = int(proc.get("ram_bytes") or 0)
            if row.get("tail"):
                row["streak"] = int(row["streak"]) + 1
        for key, row in tallies.items():
            if key not in seen:
                row["tail"] = False
    best = None
    for row in tallies.values():
        if int(row["streak"]) < needed[row["reason"]]:
            continue
        if best is None:
            best = row
            continue
        if row["reason"] == "cpu" and best["reason"] != "cpu":
            best = row
        elif row["reason"] == best["reason"] and row["cpu_percent"] >= best["cpu_percent"]:
            if row["cpu_percent"] > best["cpu_percent"] or row["ram_bytes"] > best["ram_bytes"]:
                best = row
    return dict(best) if best else None


def _alert_id(pid: int, name: str, reason: str, day: str) -> str:
    return f"wm-{day}-{int(pid)}-{_norm_name(name)}-{reason}"


def _format_alert(row: dict[str, Any]) -> str:
    name = str(row.get("name") or "process")
    pid = int(row.get("pid") or 0)
    if row.get("reason") == "cpu":
        return (
            f"{name} (pid {pid}) has been at {row.get('cpu_percent', 0):.0f}% CPU. "
            "Approve Close or Dismiss."
        )[:MAX_ALERT_TEXT]
    gb = int(row.get("ram_bytes") or 0) / (1024 ** 3)
    return (
        f"{name} (pid {pid}) is using {gb:.1f} GB of RAM under pressure. "
        "Approve Close or Dismiss."
    )[:MAX_ALERT_TEXT]


def _in_quiet() -> bool:
    try:
        import vex_triggers
        return bool(vex_triggers.in_quiet_hours())
    except Exception:
        return False


def ingest_sample(sample: dict[str, Any], *, queried: bool = False,
                  quiet: bool | None = None) -> dict[str, Any] | None:
    """Fold a sample into the streak history and maybe surface one alert."""
    global _alert, _last_sample_at
    quiet = _in_quiet() if quiet is None else bool(quiet)
    now = float(sample.get("at") or _now())
    with _lock:
        _history.append(dict(sample))
        _last_sample_at = now
        # Drop expired dismissals.
        for key, until in list(_dismissed.items()):
            if until <= now:
                _dismissed.pop(key, None)
        cand = _pick_candidate(list(_history))
        if not cand:
            _alert = None
            return None
        key = dismiss_key(int(cand["pid"]), str(cand["reason"]))
        if key in _dismissed:
            _alert = None
            return None
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        visible = (not quiet) or queried
        if not visible:
            _alert = None
            return None
        _alert = {
            "id": _alert_id(int(cand["pid"]), str(cand["name"]), str(cand["reason"]), day),
            "pid": int(cand["pid"]),
            "name": str(cand["name"]),
            "reason": str(cand["reason"]),
            "cpu_percent": float(cand.get("cpu_percent") or 0.0),
            "ram_bytes": int(cand.get("ram_bytes") or 0),
            "can_close": not is_protected(str(cand["name"]), int(cand["pid"])),
            "text": _format_alert(cand),
            "at": now,
            "quiet": bool(quiet),
        }
        # Belt and braces: never offer to close a protected process.
        if not _alert["can_close"]:
            _alert = None
            return None
        return dict(_alert)


def current_alert(*, queried: bool = False, quiet: bool | None = None) -> dict[str, Any] | None:
    quiet = _in_quiet() if quiet is None else bool(quiet)
    with _lock:
        if not _alert:
            return None
        if quiet and not queried:
            return None
        return dict(_alert)


def payload(*, queried: bool = False, nonce: str = "") -> dict[str, Any]:
    alert = current_alert(queried=queried)
    out: dict[str, Any] = {
        "ok": True,
        "alert": alert,
        "quiet_hours": _in_quiet(),
        "nonce": nonce,
    }
    return out


def dismiss(alert_id: str = "", *, actor: str = "operator") -> dict[str, Any]:
    global _alert
    with _lock:
        cur = _alert
        if not cur:
            return {"ok": False, "reason": "no alert"}
        if alert_id and alert_id != cur.get("id"):
            return {"ok": False, "reason": "stale alert"}
        key = dismiss_key(int(cur["pid"]), str(cur["reason"]))
        _dismissed[key] = _now() + DISMISS_COOLDOWN
        _alert = None
    _audit("watchman_dismiss", True, f"{cur.get('name')} pid={cur.get('pid')}", actor)
    return {"ok": True, "message": "Dismissed. I will stay quiet about that process for a while."}


def approve_close(alert_id: str = "", *, actor: str = "operator") -> dict[str, Any]:
    """Terminate only the currently offered, non-protected process after an explicit tap."""
    global _alert
    with _lock:
        cur = dict(_alert) if _alert else None
    if not cur:
        return {"ok": False, "reason": "no alert", "message": "There is nothing to close."}
    if alert_id and alert_id != cur.get("id"):
        return {"ok": False, "reason": "stale alert", "message": "That alert has already changed. Refresh and look again."}
    name = str(cur.get("name") or "")
    pid = int(cur.get("pid") or 0)
    if is_protected(name, pid) or not cur.get("can_close"):
        _audit("watchman_kill_blocked", False, f"{name} pid={pid}", actor)
        return {"ok": False, "reason": "protected",
                "message": "I will not close a protected process."}
    # Re-check the live name before touching anything.
    live = _lookup_process(pid)
    if live and is_protected(str(live.get("name") or name), pid):
        _audit("watchman_kill_blocked", False, f"{live.get('name')} pid={pid}", actor)
        return {"ok": False, "reason": "protected",
                "message": "I will not close a protected process."}
    if live and _norm_name(str(live.get("name") or "")) != _norm_name(name):
        return {"ok": False, "reason": "name mismatch",
                "message": "That process is no longer the one I flagged."}
    killer = _kill_fn or _windows_terminate
    try:
        result = killer(pid, name)
    except Exception as exc:
        result = {"ok": False, "reason": type(exc).__name__}
    ok = bool(result.get("ok"))
    _audit("watchman_approve_close", ok, f"{name} pid={pid} {result.get('reason') or ''}", actor)
    if ok:
        with _lock:
            if _alert and _alert.get("id") == cur.get("id"):
                _alert = None
            _dismissed[dismiss_key(pid, str(cur.get("reason") or "cpu"))] = _now() + DISMISS_COOLDOWN
        return {"ok": True, "message": f"Closed {name} (pid {pid}) at your say-so.", "pid": pid, "name": name}
    return {"ok": False, "reason": result.get("reason") or "terminate failed",
            "message": result.get("message") or f"Could not close {name}."}


def maybe_sample(*, queried: bool = False, force: bool = False) -> dict[str, Any] | None:
    """Take a low-overhead sample if the interval has elapsed. Safe to call often."""
    now = _now()
    with _lock:
        if not force and _last_sample_at and (now - _last_sample_at) < SAMPLE_INTERVAL:
            return current_alert(queried=queried)
    sample = (_sample_fn or _live_sample)()
    if not isinstance(sample, dict):
        return current_alert(queried=queried)
    sample.setdefault("at", now)
    return ingest_sample(sample, queried=queried)


def _live_sample() -> dict[str, Any]:
    ram_pct = None
    try:
        import tools
        health = tools.cached_health() or {}
        ram_pct = (health.get("ram") or {}).get("used_percent")
        if ram_pct is None:
            mem = tools._mem_status()
            if mem:
                total, avail = mem
                ram_pct = round(100.0 * (total - avail) / total, 1) if total else None
    except Exception:
        ram_pct = None
    procs: list[dict[str, Any]] = []
    if os.name == "nt":
        try:
            procs = _windows_processes()
        except Exception:
            procs = []
    return {"at": _now(), "ram_used_percent": ram_pct, "processes": procs}


def _lookup_process(pid: int) -> dict[str, Any] | None:
    if _sample_fn is not None:
        snap = _sample_fn() or {}
        for proc in snap.get("processes") or []:
            if int(proc.get("pid") or 0) == int(pid):
                return dict(proc)
        return None
    if os.name != "nt":
        return None
    try:
        for proc in _windows_processes():
            if int(proc.get("pid") or 0) == int(pid):
                return proc
    except Exception:
        return None
    return None


def _audit(action: str, ok: bool, detail: str, actor: str) -> None:
    try:
        import vex_audit
        vex_audit.append("watchman", action, ok=ok, detail=detail[:200], actor=actor)
    except Exception:
        pass


_WIN_PROC = None


def _windows_proc_api():
    """Load Toolhelp/psapi types once — rebuilding Structures every tick leaks."""
    global _WIN_PROC
    if _WIN_PROC is not None:
        return _WIN_PROC
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    MAX_PATH = 260

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * MAX_PATH),
        ]

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD),
                    ("dwHighDateTime", wintypes.DWORD)]

    class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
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
        ]

    def _filetime(ft: FILETIME) -> int:
        return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)

    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.OpenProcess.restype = wintypes.HANDLE
    _WIN_PROC = {
        "ctypes": ctypes, "wintypes": wintypes,
        "kernel32": kernel32, "psapi": psapi,
        "PROCESSENTRY32W": PROCESSENTRY32W,
        "FILETIME": FILETIME,
        "PROCESS_MEMORY_COUNTERS": PROCESS_MEMORY_COUNTERS,
        "_filetime": _filetime,
    }
    return _WIN_PROC


def _windows_processes() -> list[dict[str, Any]]:
    """Enumerate names, CPU delta, and working set via Toolhelp + psapi. No shell."""
    api = _windows_proc_api()
    ctypes = api["ctypes"]
    wintypes = api["wintypes"]
    kernel32 = api["kernel32"]
    psapi = api["psapi"]
    PROCESSENTRY32W = api["PROCESSENTRY32W"]
    FILETIME = api["FILETIME"]
    PROCESS_MEMORY_COUNTERS = api["PROCESS_MEMORY_COUNTERS"]
    _filetime = api["_filetime"]

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    PROCESS_QUERY_INFORMATION = 0x0400
    TH32CS_SNAPPROCESS = 0x00000002

    CreateToolhelp32Snapshot = kernel32.CreateToolhelp32Snapshot
    Process32FirstW = kernel32.Process32FirstW
    Process32NextW = kernel32.Process32NextW
    OpenProcess = kernel32.OpenProcess
    CloseHandle = kernel32.CloseHandle
    GetProcessTimes = kernel32.GetProcessTimes
    GetProcessMemoryInfo = psapi.GetProcessMemoryInfo

    snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == wintypes.HANDLE(-1).value:
        return []
    entries: list[tuple[int, str]] = []
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not Process32FirstW(snap, ctypes.byref(pe)):
            return []
        while True:
            entries.append((int(pe.th32ProcessID), pe.szExeFile or ""))
            if not Process32NextW(snap, ctypes.byref(pe)):
                break
    finally:
        CloseHandle(snap)

    cpus = max(1, os.cpu_count() or 1)
    now = _now()
    out: list[dict[str, Any]] = []
    access = PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_QUERY_INFORMATION
    stale = set(_prev_cpu.keys())
    for pid, raw_name in entries:
        if pid in PROTECTED_PIDS:
            continue
        name = raw_name or f"pid-{pid}"
        handle = OpenProcess(access, False, pid)
        cpu_pct = 0.0
        ram_bytes = 0
        if handle:
            try:
                ctime = FILETIME(); etime = FILETIME(); ktime = FILETIME(); utime = FILETIME()
                if GetProcessTimes(handle, ctypes.byref(ctime), ctypes.byref(etime),
                                   ctypes.byref(ktime), ctypes.byref(utime)):
                    ticks = _filetime(ktime) + _filetime(utime)
                    prev = _prev_cpu.get(pid)
                    _prev_cpu[pid] = (ticks, now)
                    stale.discard(pid)
                    if prev:
                        dt = max(1e-3, now - prev[1])
                        delta = max(0, ticks - prev[0])
                        # FILETIME is 100-ns ticks. 10_000_000 ticks = 1 second.
                        cpu_pct = (delta / 10_000_000.0) / dt / cpus * 100.0
                        cpu_pct = max(0.0, min(100.0, cpu_pct))
                pmc = PROCESS_MEMORY_COUNTERS()
                pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
                if GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
                    ram_bytes = int(pmc.WorkingSetSize)
            finally:
                CloseHandle(handle)
        out.append({
            "pid": pid,
            "name": name,
            "cpu_percent": round(cpu_pct, 1),
            "ram_bytes": ram_bytes,
        })
    for pid in stale:
        _prev_cpu.pop(pid, None)
    return out


def _windows_terminate(pid: int, name: str) -> dict[str, Any]:
    if os.name != "nt":
        return {"ok": False, "reason": "not windows"}
    if is_protected(name, pid):
        return {"ok": False, "reason": "protected"}
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    OpenProcess = kernel32.OpenProcess
    OpenProcess.restype = wintypes.HANDLE
    handle = OpenProcess(0x0001, False, int(pid))  # PROCESS_TERMINATE
    if not handle:
        err = ctypes.get_last_error()
        return {"ok": False, "reason": f"open failed ({err})",
                "message": "Windows would not let me open that process."}
    try:
        if not kernel32.TerminateProcess(handle, 1):
            err = ctypes.get_last_error()
            return {"ok": False, "reason": f"terminate failed ({err})",
                    "message": "Windows refused the close."}
        return {"ok": True}
    finally:
        kernel32.CloseHandle(handle)
