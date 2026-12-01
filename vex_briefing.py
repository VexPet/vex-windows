"""Batch 34: daily morning briefing pushed to the phone PWA.

Once per local day at the configured time (default 08:00 Sydney / PC local),
compose a short digest: sales (Stripe read-only, only if a key is present),
items awaiting your yes, the queue, backups and reminders. It is stored in
the encrypted kv and shown on the PWA BRIEFING card (plus the phone chat feed).
It is never sent to anyone else. No paid/cloud calls.
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Callable

KV_ENABLED = "briefing_enabled"
KV_HOUR = "briefing_hour"
KV_MINUTE = "briefing_minute"
KV_LAST_DAY = "briefing_last_day"
KV_LAST = "briefing_last"
DEFAULT_HOUR = 8

_busy = threading.Event()


def is_enabled(store: Any) -> bool:
    v = store.get_kv(KV_ENABLED, True) if store is not None else True
    return bool(v)


def set_enabled(store: Any, on: bool) -> str:
    store.set_kv(KV_ENABLED, bool(on))
    h, m = get_time(store)
    return (f"Morning briefing ON at {h:02d}:{m:02d}. It lands on your phone's BRIEFING card."
            if on else "Morning briefing OFF. Say “Vex, briefing on” to bring it back.")


def get_time(store: Any) -> tuple[int, int]:
    try:
        h = int(store.get_kv(KV_HOUR, DEFAULT_HOUR)) if store is not None else DEFAULT_HOUR
        m = int(store.get_kv(KV_MINUTE, 0)) if store is not None else 0
    except (TypeError, ValueError):
        h, m = DEFAULT_HOUR, 0
    return max(0, min(23, h)), max(0, min(59, m))


def parse_time(arg: str) -> tuple[int, int] | None:
    s = (arg or "").strip().lower().replace(".", ":")
    m = re.match(r"^(\d{1,2})(?::(\d{2}))?\s*(am|pm|a|p)?$", s)
    if not m:
        return None
    h = int(m.group(1))
    mi = int(m.group(2) or 0)
    ap = m.group(3) or ""
    if ap.startswith("p") and h < 12:
        h += 12
    if ap.startswith("a") and h == 12:
        h = 0
    if h > 23 or mi > 59:
        return None
    return h, mi


def set_time(store: Any, arg: str) -> str:
    t = parse_time(arg)
    if not t:
        return "Give me a time like “briefing at 7” or “briefing at 6:30”."
    store.set_kv(KV_HOUR, t[0])
    store.set_kv(KV_MINUTE, t[1])
    store.set_kv(KV_ENABLED, True)
    note = " That's inside quiet hours, so it will wait until they end." if _quiet_at(t[0]) else ""
    return f"Briefing set for {t[0]:02d}:{t[1]:02d} each morning.{note}"


def _quiet_at(hour: int) -> bool:
    try:
        import vex_triggers
        return bool(vex_triggers.in_quiet_hours(datetime.now().replace(hour=hour, minute=1)))
    except Exception:
        return hour >= 23 or hour < 7


# ---------------------------------------------------------------------------
# sections (each fails soft)
# ---------------------------------------------------------------------------

def _sales(store: Any, refresh: bool) -> str:
    try:
        import vex_money
        if not vex_money.has_key(store):
            return ""
        if refresh:
            try:
                vex_money.refresh(store)
            except Exception:
                pass
        line = vex_money.format_summary(store) if hasattr(vex_money, "format_summary") else ""
        line = " ".join(str(line or "").split())
        return ("Sales: " + line[:220]) if line else ""
    except Exception:
        return ""


def _awaiting(store: Any) -> str:
    bits = []
    try:
        import vex_proposals
        n = len(vex_proposals.pending_proposals(store) or [])
        if n:
            bits.append(f"{n} proposal{'s' if n != 1 else ''}")
    except Exception:
        pass
    try:
        import vex_sales
        n = len(vex_sales.pending_items(store) or [])
        if n:
            bits.append(f"{n} sales draft{'s' if n != 1 else ''}")
    except Exception:
        pass
    try:
        import vex_routines
        n = len(vex_routines.list_routines(store, status="pending"))
        if n:
            bits.append(f"{n} routine{'s' if n != 1 else ''}")
    except Exception:
        pass
    return ("Awaiting your yes: " + ", ".join(bits) + ".") if bits else "Nothing awaiting your yes."


def _queue() -> str:
    try:
        import vex_budget
        rows = vex_budget.queued_tasks() or []
        if not rows:
            return "Queue: empty."
        return f"Queue: {len(rows)} waiting. " + " ".join(str(vex_budget.status_line() or "").split())[:120]
    except Exception:
        return ""


def _backup(store: Any) -> str:
    try:
        import vex_backup
        return " ".join(str(vex_backup.status_line(store) or "").split())[:200]
    except Exception:
        return ""


def _reminders(now: float) -> str:
    try:
        import tools
        items = tools._reminders().get("items") or []
    except Exception:
        return ""
    horizon = now + 24 * 3600
    due = []
    for it in items:
        if it.get("fired"):
            continue
        try:
            d = float(it.get("due") or 0)
        except (TypeError, ValueError):
            continue
        if d <= horizon:
            due.append((d, str(it.get("text") or "")[:60]))
    if not due:
        return "Reminders: none today."
    due.sort()
    parts = [f"{datetime.fromtimestamp(d).strftime('%H:%M')} {t}" for d, t in due[:3]]
    more = f" (+{len(due) - 3} more)" if len(due) > 3 else ""
    return "Reminders: " + "; ".join(parts) + more


def compose(store: Any, *, now: float | None = None, refresh_sales: bool = True) -> dict[str, Any]:
    ts = time.time() if now is None else float(now)
    lines = [f"Morning briefing — {datetime.fromtimestamp(ts).strftime('%a %d %b, %H:%M')}"]
    for part in (_sales(store, refresh_sales), _awaiting(store), _queue(), _backup(store), _reminders(ts)):
        if part:
            lines.append(part)
    try:
        import vex_money
        text = vex_money.redact_secrets("\n".join(lines))
    except Exception:
        text = "\n".join(lines)
    return {"id": str(int(ts)), "at": ts, "text": text}


def deliver(store: Any, brief: dict[str, Any], *, to_chat: bool = True) -> dict[str, Any]:
    """Store for the PWA card and drop a line in the phone chat feed. Local only."""
    store.set_kv(KV_LAST, brief)
    if to_chat:
        try:
            import cloud
            hist = cloud._load_history()
            hist.append({"role": "assistant", "content": brief.get("text", "")[:2000],
                         "at": datetime.fromtimestamp(brief.get("at") or time.time()).isoformat(timespec="seconds")})
            cloud._save_history(hist)
        except Exception:
            pass
    return brief


def last(store: Any) -> dict[str, Any] | None:
    v = store.get_kv(KV_LAST, None) if store is not None else None
    return v if isinstance(v, dict) else None


def run_now(store: Any, *, now: float | None = None, refresh_sales: bool = True) -> dict[str, Any]:
    return deliver(store, compose(store, now=now, refresh_sales=refresh_sales))


def is_due(store: Any, now: float | None = None) -> bool:
    if store is None or not is_enabled(store):
        return False
    ts = time.time() if now is None else float(now)
    local = datetime.fromtimestamp(ts)
    h, m = get_time(store)
    if (local.hour, local.minute) < (h, m):
        return False
    if store.get_kv(KV_LAST_DAY, "") == local.date().isoformat():
        return False
    try:
        import vex_triggers
        if vex_triggers.in_quiet_hours(local):
            return False
    except Exception:
        pass
    # Too late in the day to be a "morning" briefing: skip silently and mark done.
    if local - local.replace(hour=h, minute=m, second=0, microsecond=0) > timedelta(hours=6):
        store.set_kv(KV_LAST_DAY, local.date().isoformat())
        return False
    return True


def maybe_run(store: Any, *, now: float | None = None,
              spawn: Callable[[Callable[[], None]], None] | None = None) -> bool:
    """Tick hook: cheap check on the UI thread; the compose runs off-thread."""
    if _busy.is_set() or not is_due(store, now):
        return False
    ts = time.time() if now is None else float(now)
    store.set_kv(KV_LAST_DAY, datetime.fromtimestamp(ts).date().isoformat())
    _busy.set()

    def work() -> None:
        try:
            run_now(store, now=ts)
        except Exception:
            pass
        finally:
            _busy.clear()

    if spawn:
        spawn(work)
    else:
        threading.Thread(target=work, name="vex-briefing", daemon=True).start()
    return True


def payload(store: Any, *, nonce: str = "") -> dict[str, Any]:
    h, m = get_time(store)
    out: dict[str, Any] = {"ok": True, "enabled": is_enabled(store), "hour": h, "minute": m,
                           "last": last(store), "nonce": nonce}
    try:
        import vex_routines
        out["routines"] = vex_routines.list_routines(store)
        out["learning"] = vex_routines.learning_enabled(store)
    except Exception:
        out["routines"], out["learning"] = [], False
    return out
