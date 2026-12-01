"""Periodic and on-demand self-diagnostics. Read-only; no permission changes."""
from __future__ import annotations

import os
import time
from typing import Any


def memory_integrity(store: Any | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    try:
        import vex_memory
        st = store or vex_memory.get_store()
        row = st._conn.execute("PRAGMA integrity_check").fetchone()
        out["integrity_check"] = (row[0] if row else "missing")
    except Exception as exc:
        out["integrity_check"] = f"error:{type(exc).__name__}"
    try:
        import vex_memory
        ent = vex_memory.APP_ENTROPY + b"|diag"
        blob = vex_memory.protect_bytes(b"diag-roundtrip", ent)
        back = vex_memory.unprotect_bytes(blob, ent)
        out["decrypt_roundtrip"] = back == b"diag-roundtrip"
    except Exception:
        out["decrypt_roundtrip"] = False
    try:
        import vex_hybrid_memory as hm
        n = hm.purge_expired(store)
        buf = hm.buffer_items(store)
        out["buffer_len"] = len(buf)
        out["buffer_cap_ok"] = len(buf) <= hm.BUFFER_CAP
        out["ttl_purged"] = n
        out["core_len"] = len(hm.core_items(store))
    except Exception as exc:
        out["buffer_ttl"] = type(exc).__name__
    try:
        import vex_audit
        out["audit_chain"] = vex_audit.verify_chain()
    except Exception as exc:
        out["audit_chain"] = {"ok": False, "reason": type(exc).__name__}
    return out


def resource_efficiency() -> dict[str, Any]:
    info: dict[str, Any] = {"pid": os.getpid()}
    try:
        import tools
        snap = tools.cached_health() or {}
        import vex_governor
        flat = vex_governor.flatten_health(snap)
        info["system"] = {k: flat.get(k) for k in ("cpu", "ram", "battery")}
    except Exception:
        pass
    # Own RSS if available (Linux /proc or Windows ctypes), never fails the diagnostic.
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                            ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                            ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
            GetCurrentProcess = ctypes.windll.kernel32.GetCurrentProcess
            GetCurrentProcess.restype = wintypes.HANDLE
            GetProcessMemoryInfo = ctypes.windll.psapi.GetProcessMemoryInfo
            counters = PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(counters)
            if GetProcessMemoryInfo(GetCurrentProcess(), ctypes.byref(counters), counters.cb):
                info["own_rss_mb"] = round(counters.WorkingSetSize / (1024 * 1024), 1)
        else:
            # Linux
            pages = 0
            with open("/proc/self/statm", encoding="ascii") as handle:
                pages = int(handle.read().split()[1])
            info["own_rss_mb"] = round(pages * os.sysconf("SC_PAGE_SIZE") / (1024 * 1024), 1)
    except Exception:
        pass
    try:
        import vex_triggers
        import tools
        bi = vex_triggers.battery_intensity(tools.cached_health())
        info["battery_intensity"] = {k: bi[k] for k in ("low_battery", "poll_multiplier", "tick_multiplier", "affection")}
    except Exception:
        pass
    return info


def run(store: Any | None = None) -> dict[str, Any]:
    started = time.time()
    report = {
        "ok": True,
        "memory": memory_integrity(store),
        "resources": resource_efficiency(),
        "elapsed_ms": 0,
    }
    mem = report["memory"]
    chain = mem.get("audit_chain") or {}
    if mem.get("integrity_check") not in {"ok", "OK"} and mem.get("integrity_check") != "ok":
        # sqlite returns "ok"
        if str(mem.get("integrity_check") or "").lower() != "ok":
            report["ok"] = False
    if mem.get("decrypt_roundtrip") is False:
        report["ok"] = False
    if mem.get("buffer_cap_ok") is False:
        report["ok"] = False
    if isinstance(chain, dict) and chain.get("ok") is False:
        report["ok"] = False
    report["elapsed_ms"] = int((time.time() - started) * 1000)
    try:
        import vex_proposals
        err = vex_proposals.get_last_error()
        if err:
            report["last_error"] = err
        report["proposal_stats"] = vex_proposals.proposal_stats()
    except Exception:
        pass
    try:
        import vex_audit
        vex_audit.append("diagnostics", "self_check", ok=bool(report["ok"]),
                         detail=f"elapsed_ms={report['elapsed_ms']}")
    except Exception:
        pass
    return report


def format_report(report: dict[str, Any]) -> str:
    mem = report.get("memory") or {}
    res = report.get("resources") or {}
    chain = mem.get("audit_chain") or {}
    rss = res.get("own_rss_mb")
    rss_s = f"{rss} MB" if rss is not None else "n/a"
    ok = "clean" if report.get("ok") else "issues"
    extra = ""
    last = report.get("last_error") or {}
    if last.get("reason"):
        where = last.get("where") or "error"
        extra += f" last_error[{where}]={last.get('reason')}"
    stats = report.get("proposal_stats") or {}
    if stats:
        extra += f" proposals_applied={int(stats.get('ok') or 0)}/{int(stats.get('ok') or 0) + int(stats.get('fail') or 0)}"
    return (
        f"Diagnostics {ok}: integrity={mem.get('integrity_check')}, "
        f"decrypt_roundtrip={mem.get('decrypt_roundtrip')}, "
        f"buffer={mem.get('buffer_len')}/{ 'ok' if mem.get('buffer_cap_ok') else 'over' }, "
        f"audit_chain={chain.get('ok')}, own_rss={rss_s}, "
        f"took {report.get('elapsed_ms')} ms.{extra} I did not change any permissions."
    )
