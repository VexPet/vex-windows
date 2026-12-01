"""One optional unsolicited daily desk card.

At most once per local day, never during quiet hours, never if the
operator has turned it off, and only when there is something worth
saying: due reminders, digest headlines, and a watchman line if an
alert is actually on. No pop-ups.
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any

KV_ENABLED = "daily_card_enabled"
KV_SHOWN = "daily_card_shown"  # {"date": "YYYY-MM-DD", "text": "...", "at": ts}

_enabled: bool | None = None


def _kv(store: Any | None, key: str, default: Any = None) -> Any:
    if store is None:
        return default
    try:
        val = store.get_kv(key, default)
        return default if val is None else val
    except Exception:
        return default


def _set(store: Any | None, key: str, value: Any) -> None:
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
    val = _kv(store, KV_ENABLED, True)
    _enabled = bool(val if val is not None else True)
    return _enabled


def set_enabled(on: bool, store: Any | None = None) -> bool:
    global _enabled
    _enabled = bool(on)
    _set(store, KV_ENABLED, _enabled)
    return _enabled


def _in_quiet() -> bool:
    try:
        import vex_triggers
        return bool(vex_triggers.in_quiet_hours())
    except Exception:
        return False


def _today(now: float | None = None) -> str:
    if now is None:
        return datetime.now().strftime("%Y-%m-%d")
    return datetime.fromtimestamp(float(now)).strftime("%Y-%m-%d")


def last_shown(store: Any | None = None) -> dict[str, Any]:
    raw = _kv(store, KV_SHOWN, {}) or {}
    return dict(raw) if isinstance(raw, dict) else {}


def already_shown_today(store: Any | None = None, now: float | None = None) -> bool:
    shown = last_shown(store)
    return bool(shown.get("date") == _today(now) and shown.get("text"))


def peek_due_reminders(*, now: float | None = None) -> list[dict[str, Any]]:
    """Due but not yet fired — does not mark them fired."""
    try:
        import tools
        data = tools._reminders()
    except Exception:
        return []
    ts = time.time() if now is None else float(now)
    out = []
    for item in data.get("items") or []:
        if item.get("fired"):
            continue
        try:
            due = float(item.get("due") or 0)
        except (TypeError, ValueError):
            continue
        if due <= ts:
            out.append(dict(item))
    return out


def compose(store: Any | None, app: Any | None = None, *,
            now: float | None = None, queried: bool = False) -> str:
    """Build the card text, or '' if there is nothing useful to say."""
    bits: list[str] = []
    due = peek_due_reminders(now=now)
    if due:
        texts = [str(i.get("text") or "").strip()[:60] for i in due[:3]]
        texts = [t for t in texts if t]
        if texts:
            noun = "reminder" if len(due) == 1 else "reminders"
            bits.append(f"{len(due)} due {noun}: " + "; ".join(texts))
    try:
        import vex_digest
        items = vex_digest.list_items(store)
        headlines = []
        for item in items[-3:]:
            text = (item.get("text") or item.get("summary") or "").strip()
            topic = (item.get("topic") or "").strip()
            if text:
                headlines.append((topic + ": " if topic else "") + text[:80])
        if headlines:
            bits.append("Digest: " + " · ".join(headlines[:2]))
    except Exception:
        pass
    try:
        import vex_watchman
        # queried=True so we can mention an alert even if the card itself
        # is being composed on request; maybe_emit still skips quiet hours.
        alert = vex_watchman.current_alert(queried=True)
        if alert and alert.get("text"):
            bits.append("Watchman: " + str(alert.get("text"))[:120])
    except Exception:
        pass
    try:
        import vex_inbox
        line = vex_inbox.card_line(store)
        if line:
            bits.append(line)
    except Exception:
        pass
    try:
        import vex_money
        line = vex_money.card_line(store, queried=queried)
        if line:
            bits.append(line)
    except Exception:
        pass
    try:
        import vex_sales
        line = vex_sales.card_line(store)
        if line:
            bits.append(line)
    except Exception:
        pass
    if not bits:
        return "Desk is clear today." if queried else ""
    return "Today: " + " | ".join(bits)


def maybe_emit(store: Any | None, app: Any | None = None, *,
               now: float | None = None, quiet: bool | None = None) -> dict[str, Any] | None:
    """At most one unsolicited card per local day. None if quiet, off, or empty."""
    if not is_enabled(store):
        return None
    if quiet is None:
        quiet = _in_quiet()
    if quiet:
        return None
    if already_shown_today(store, now):
        return None
    text = compose(store, app, now=now, queried=False)
    if not text:
        return None
    row = {"date": _today(now), "text": text, "at": time.time() if now is None else float(now)}
    _set(store, KV_SHOWN, row)
    return {"ok": True, "text": text, "date": row["date"]}


def current_text(store: Any | None = None, *, now: float | None = None) -> str:
    shown = last_shown(store)
    if shown.get("date") == _today(now):
        return str(shown.get("text") or "")
    return ""


def payload(store: Any | None, *, nonce: str = "", now: float | None = None) -> dict[str, Any]:
    return {
        "ok": True,
        "enabled": is_enabled(store),
        "text": current_text(store, now=now),
        "shown_today": already_shown_today(store, now),
        "nonce": nonce,
    }


def reset_for_tests() -> None:
    global _enabled
    _enabled = None
