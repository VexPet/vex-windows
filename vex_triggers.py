"""Trigger-event engine: critical / normal / low, with quiet hours and thresholds.

Critical: low disk, memory pressure, app crashes (Windows Application Error
1000 / WER if readable), battery warnings, failed logons 4625 if readable
without elevation (else skip). Low/contextual signals never interrupt.
Mic/ambient noise is OFF and not implemented.
"""
from __future__ import annotations

import os
import time
from datetime import datetime
from typing import Any

TIERS = ("critical", "normal", "low")


def _cfg() -> dict[str, Any]:
    import vex_config
    return vex_config.load()


def parse_hhmm(value: str) -> tuple[int, int]:
    parts = (value or "0:0").strip().split(":")
    h = max(0, min(23, int(parts[0])))
    m = max(0, min(59, int(parts[1]) if len(parts) > 1 else 0))
    return h, m


def in_quiet_hours(now: datetime | None = None, cfg: dict[str, Any] | None = None) -> bool:
    cfg = cfg or _cfg()
    qh = cfg.get("quiet_hours") or {}
    if not qh.get("enabled", True):
        return False
    now = now or datetime.now().astimezone()
    sh, sm = parse_hhmm(str(qh.get("start") or "23:00"))
    eh, em = parse_hhmm(str(qh.get("end") or "07:00"))
    start = sh * 60 + sm
    end = eh * 60 + em
    cur = now.hour * 60 + now.minute
    if start == end:
        return False
    if start < end:
        return start <= cur < end
    # wraps midnight (default 23:00-07:00)
    return cur >= start or cur < end


def set_quiet_hours(start: str, end: str) -> dict[str, Any]:
    import vex_config
    cfg = vex_config.load()
    parse_hhmm(start)
    parse_hhmm(end)
    cfg.setdefault("quiet_hours", {})["start"] = start
    cfg["quiet_hours"]["end"] = end
    cfg["quiet_hours"]["enabled"] = True
    vex_config.save(cfg)
    return cfg["quiet_hours"]


def thresholds_text(cfg: dict[str, Any] | None = None) -> str:
    cfg = cfg or _cfg()
    t = cfg.get("thresholds") or {}
    qh = cfg.get("quiet_hours") or {}
    return (
        f"thresholds: disk_free≤{t.get('disk_free_pct')}%  ram≥{t.get('ram_pct')}%  "
        f"battery≤{t.get('battery_pct')}%  cpu≥{t.get('cpu_pct')}%. "
        f"quiet hours {qh.get('start')}-{qh.get('end')} "
        f"({'on' if qh.get('enabled') else 'off'}; critical still allowed)."
    )


def _flat_health(health: dict[str, Any] | None) -> dict[str, Any]:
    try:
        import vex_governor
        return vex_governor.flatten_health(health)
    except Exception:
        return health or {}


def evaluate(health: dict[str, Any] | None = None, now: datetime | None = None) -> list[dict[str, Any]]:
    """Return triggered events, highest severity first. Never includes mic data."""
    cfg = _cfg()
    th = cfg.get("thresholds") or {}
    flat = _flat_health(health)
    events: list[dict[str, Any]] = []

    def add(tier: str, kind: str, detail: str) -> None:
        events.append({"tier": tier, "kind": kind, "detail": detail, "ts": time.time()})

    disk = flat.get("disk")
    ram = flat.get("ram")
    cpu = flat.get("cpu")
    batt = flat.get("battery")
    charging = bool(flat.get("charging"))
    try:
        if disk is not None and (100.0 - float(disk)) <= float(th.get("disk_free_pct") or 10):
            add("critical", "low_disk", f"disk {disk}% used")
    except (TypeError, ValueError):
        pass
    try:
        if ram is not None and float(ram) >= float(th.get("ram_pct") or 90):
            add("critical", "memory_pressure", f"ram {ram}%")
    except (TypeError, ValueError):
        pass
    try:
        if batt is not None and not charging and float(batt) <= float(th.get("battery_pct") or 20):
            add("critical", "battery_low", f"battery {batt}%")
    except (TypeError, ValueError):
        pass
    try:
        if cpu is not None and float(cpu) >= float(th.get("cpu_pct") or 90):
            add("normal", "cpu_high", f"cpu {cpu}%")
    except (TypeError, ValueError):
        pass

    events.extend(_windows_event_signals())
    quiet = in_quiet_hours(now, cfg)
    out = []
    for ev in events:
        if ev["tier"] == "low":
            ev["interrupt"] = False
            ev["context_only"] = True
        elif ev["tier"] == "critical":
            ev["interrupt"] = True if (not quiet or (cfg.get("quiet_hours") or {}).get("critical_allowed", True)) else False
        else:
            ev["interrupt"] = not quiet
        out.append(ev)
    # low/contextual last, never interrupt
    out.sort(key=lambda e: {"critical": 0, "normal": 1, "low": 2}.get(e["tier"], 9))
    return out


CRASH_WINDOW_S = 15 * 60
_CRASH_PROVIDER = "Application Error"
_FRIENDLY_APPS = {
    "msedge.exe": "Edge",
    "msedgewebview2.exe": "Edge",
    "chrome.exe": "Chrome",
    "firefox.exe": "Firefox",
    "explorer.exe": "File Explorer",
    "gx.ai.exe": "GX.AI",
    "razer central.exe": "Razer Central",
    "winword.exe": "Word",
    "excel.exe": "Excel",
    "outlook.exe": "Outlook",
    "code.exe": "VS Code",
}
_SELF_EXES = {"pythonw.exe", "python.exe"}
_seen_crash_keys: set[str] = set()


def reset_for_tests() -> None:
    global _seen_crash_keys
    _seen_crash_keys = set()


def _friendly_app(name: str) -> str:
    base = (name or "").replace("\\", "/").split("/")[-1].split("\\")[-1]
    key = base.lower()
    if key in _FRIENDLY_APPS:
        return _FRIENDLY_APPS[key]
    stem = base[:-4] if key.endswith(".exe") else base
    return stem or "An app"


def _is_self_process(app: str, path: str) -> bool:
    """True for Vex's own interpreter, including intentional watchdog restarts."""
    name = (app or "").replace("\\", "/").split("/")[-1].lower()
    raw = (path or "").lower().replace("/", "\\")
    if "\\vex\\" in raw or raw.endswith("\\vex"):
        return True
    if name in _SELF_EXES and "\\python\\python311\\" in raw:
        return True
    return False


def format_crash_line(app: str, when: datetime, *, module: str = "", exception: str = "") -> str:
    """Plain one-liner, e.g. 'Edge crashed at 3:18 pm'."""
    label = _friendly_app(app)
    local = when.astimezone() if when.tzinfo else when
    hour = local.hour % 12 or 12
    suffix = "am" if local.hour < 12 else "pm"
    return f"{label} crashed at {hour}:{local.minute:02d} {suffix}"


def _parse_system_time(value: str) -> datetime | None:
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def parse_application_error_xml(blob: str) -> list[dict[str, Any]]:
    """Parse one or more wevtutil Application log XML Event documents."""
    import xml.etree.ElementTree as ET
    text = (blob or "").strip()
    if not text:
        return []
    if "<Events" not in text[:80]:
        text = "<Events>" + text + "</Events>"
    # wevtutil often includes the default namespace.
    text = text.replace("xmlns='http://schemas.microsoft.com/win/2004/08/events/event'", "")
    text = text.replace('xmlns="http://schemas.microsoft.com/win/2004/08/events/event"', "")
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return []
    events = []
    nodes = list(root.findall(".//Event"))
    if root.tag.endswith("Event"):
        nodes = [root]
    for ev in nodes:
        system = ev.find("System")
        if system is None:
            continue
        provider = (system.find("Provider").get("Name") if system.find("Provider") is not None else "") or ""
        eid_node = system.find("EventID")
        try:
            event_id = int((eid_node.text or "0").split()[0]) if eid_node is not None else 0
        except (TypeError, ValueError):
            event_id = 0
        rec_node = system.find("EventRecordID")
        record_id = (rec_node.text or "").strip() if rec_node is not None else ""
        ts_node = system.find("TimeCreated")
        when = _parse_system_time(ts_node.get("SystemTime") if ts_node is not None else "")
        data_nodes = ev.findall("./EventData/Data")
        fields: dict[str, str] = {}
        positional: list[str] = []
        for node in data_nodes:
            val = (node.text or "").strip()
            name = node.get("Name") or ""
            if name:
                fields[name] = val
            positional.append(val)
        def pick(*names: str, index: int | None = None) -> str:
            for n in names:
                if fields.get(n):
                    return fields[n]
            if index is not None and 0 <= index < len(positional):
                return positional[index]
            return ""
        events.append({
            "provider": provider,
            "event_id": event_id,
            "record_id": record_id,
            "when": when,
            "app": pick("AppName", "ApplicationName", index=0),
            "module": pick("ModuleName", "ModName", index=3),
            "exception": pick("ExceptionCode", index=6),
            "path": pick("AppPath", "ApplicationPath", index=10),
        })
    return events


def classify_application_errors(records: list[dict[str, Any]], *,
                                now: datetime | None = None,
                                window_s: int = CRASH_WINDOW_S,
                                remember: bool = True) -> list[dict[str, Any]]:
    """Turn parsed event records into at most one plain app-crash heads-up.

    Only Application Error 1000 events inside the time window are considered.
    Vex's own pythonw/python process is skipped. The same crash is not
    surfaced twice in one process lifetime.
    """
    now = now or datetime.now().astimezone()
    if now.tzinfo is None:
        now = now.astimezone()
    found: list[dict[str, Any]] = []
    for rec in records or []:
        if (rec.get("provider") or "") != _CRASH_PROVIDER:
            continue
        if int(rec.get("event_id") or 0) != 1000:
            continue
        when = rec.get("when")
        if when is None:
            continue
        if when.tzinfo is None:
            when = when.astimezone()
        age = (now - when.astimezone(now.tzinfo)).total_seconds()
        if age < 0 or age > float(window_s):
            continue
        app = rec.get("app") or ""
        path = rec.get("path") or ""
        if _is_self_process(app, path):
            continue
        key = str(rec.get("record_id") or "") or f"{app}|{when.isoformat()}"
        if remember and key in _seen_crash_keys:
            continue
        detail = format_crash_line(app, when, module=str(rec.get("module") or ""),
                                   exception=str(rec.get("exception") or ""))
        if remember:
            _seen_crash_keys.add(key)
        found.append({
            "tier": "critical",
            "kind": "app_crash",
            "detail": detail,
            "ts": when.timestamp() if hasattr(when, "timestamp") else time.time(),
            "app": _friendly_app(app),
            "module": rec.get("module") or "",
            "exception": rec.get("exception") or "",
            "interrupt": True,
        })
    return found


def _windows_event_signals(*, now: datetime | None = None,
                           records: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Best-effort, no elevation. Skip gracefully when the log is unreadable."""
    if records is not None:
        return classify_application_errors(records, now=now)
    if os.name != "nt":
        return []
    found: list[dict[str, Any]] = []
    try:
        import shutil
        import subprocess
        import vex_config
        if not vex_config.permission_granted("observe_event_log"):
            return []
        wevt = shutil.which("wevtutil")
        if not wevt:
            return []
        window_ms = int(CRASH_WINDOW_S * 1000)
        crash_q = (
            "*[System[Provider[@Name='Application Error'] and (EventID=1000) "
            f"and TimeCreated[timediff(@SystemTime) <= {window_ms}]]]"
        )
        proc = subprocess.run(
            [wevt, "qe", "Application", "/q:" + crash_q, "/c:5", "/f:xml", "/rd:true"],
            capture_output=True, text=True, timeout=4, shell=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            parsed = parse_application_error_xml(proc.stdout)
            found.extend(classify_application_errors(parsed, now=now))
        logon_q = (
            "*[System[(EventID=4625) and TimeCreated[timediff(@SystemTime) <= "
            f"{window_ms}]]]"
        )
        proc2 = subprocess.run(
            [wevt, "qe", "Security", "/q:" + logon_q, "/c:1", "/f:text", "/rd:true"],
            capture_output=True, text=True, timeout=4, shell=False,
        )
        if proc2.returncode == 0 and proc2.stdout.strip():
            found.append({
                "tier": "critical",
                "kind": "failed_logon",
                "detail": "A failed sign-in was logged in the last 15 minutes.",
                "ts": time.time(),
            })
    except Exception:
        return found
    return found


def should_surface(event: dict[str, Any]) -> bool:
    if event.get("tier") == "low" or event.get("context_only"):
        return False
    return bool(event.get("interrupt"))


def contextual_only(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in events if e.get("tier") == "low" or e.get("context_only")]


# --- snark + battery intensity ------------------------------------------------

def adapt_snark(base: float, *, hour: int | None = None,
                feedback_delta: float = 0.0,
                conversational: str = "") -> float:
    """Keep snark inside 0.55–0.65. Time of day and feedback nudge it; affection is untouched."""
    import vex_governor
    v = float(base)
    hour = datetime.now().hour if hour is None else hour
    # Slightly softer late night, slightly dryer mid-afternoon.
    if hour >= 23 or hour < 7:
        v -= 0.02
    elif 14 <= hour <= 17:
        v += 0.015
    low = (conversational or "").lower()
    if any(w in low for w in ("please", "thank", "love", "sorry")):
        v -= 0.02
    if any(w in low for w in ("shut up", "too much", "stop that", "enough")):
        v -= 0.03
    if any(w in low for w in ("more of that", "funnier", "snark")):
        v += 0.02
    v += float(feedback_delta or 0.0)
    return max(vex_governor.SNARK_MIN, min(vex_governor.SNARK_MAX, v))


def battery_intensity(health: dict[str, Any] | None = None) -> dict[str, float]:
    """Scale poll / tick / brain cadence from battery. Never changes affection."""
    import vex_config
    import vex_governor
    cfg = vex_config.load().get("battery_intensity") or {}
    flat = _flat_health(health)
    batt = flat.get("battery")
    charging = bool(flat.get("charging"))
    low_at = float(cfg.get("low_battery_pct") or 20)
    low = (batt is not None and not charging and float(batt) <= low_at)
    poll_m = float(cfg.get("poll_multiplier") or 1.8) if low else 1.0
    tick_m = float(cfg.get("tick_multiplier") or 1.6) if low else 1.0
    brain_m = float(cfg.get("brain_cooldown_multiplier") or 1.5) if low else 1.0
    return {
        "low_battery": 1.0 if low else 0.0,
        "poll_multiplier": poll_m,
        "tick_multiplier": tick_m,
        "brain_cooldown_multiplier": brain_m,
        "affection": vex_governor.AFFECTION,
    }
