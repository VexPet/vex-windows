"""Local text clipboard history, DPAPI-encrypted, secret-hostile.

Last 20 text clips are stored in the existing memory kv (DPAPI). Nothing
that looks like a secret is kept. Password-manager foreground windows are
skipped. Clipboard contents are never added to the cloud context pack.
"""
from __future__ import annotations

import os

import math
import re
import time
from typing import Any

KV_ENABLED = "clipboard_enabled"
KV_ITEMS = "clipboard_history"
MAX_ITEMS = 20
MAX_CHARS = 2000
POLL_GAP = 2.0

# Prefixes and shapes that must never be stored.
_KEY_PREFIX = re.compile(
    r"(?i)\b(?:sk-|sk_|gsk_|ghp_|AKIA|rk_live_|rk_test_|sk_live_|sk_test_|"
    r"xox[bposa]-|ghc_|glpat-|ya29\.|AIza)"
)
_AKIA = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")
_PEM = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----")
_PASSWORD_ASSIGN = re.compile(
    r"(?i)\b(?:api[_-]?key|password|passwd|secret|token|private[_-]?key|bearer)\s*[:=]\s*\S{8,}"
)
_TOKENISH = re.compile(r"[A-Za-z0-9_\-./+=]{32,}")
_CARD = re.compile(r"\b(?:\d[ -]*?){13,19}\b")

_enabled: bool | None = None
_items: list[dict[str, Any]] | None = None
_last_seq = -1
_last_poll_at = 0.0
_last_hash = ""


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


def luhn_ok(num: str) -> bool:
    digits = [int(c) for c in re.sub(r"\D", "", num or "")]
    if len(digits) < 13 or len(digits) > 19:
        return False
    total = 0
    alt = False
    for d in reversed(digits):
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def _entropy(token: str) -> float:
    if not token:
        return 0.0
    counts: dict[str, int] = {}
    for ch in token:
        counts[ch] = counts.get(ch, 0) + 1
    n = len(token)
    return -sum((c / n) * math.log2(c / n) for c in counts.values())


def looks_like_secret(text: str) -> tuple[bool, str]:
    """Return (flagged, reason). Used to refuse storage, not to log the text."""
    raw = text or ""
    if not raw.strip():
        return False, ""
    try:
        import vex_hybrid_memory as hm
        flagged, reason = hm.is_sensitive(raw)
        if flagged:
            return True, reason or "sensitive"
    except Exception:
        pass
    if _PEM.search(raw):
        return True, "private-key"
    if _JWT.search(raw):
        return True, "jwt"
    if _AKIA.search(raw) or _KEY_PREFIX.search(raw):
        return True, "api-key"
    if _PASSWORD_ASSIGN.search(raw):
        return True, "credential-pattern"
    for m in _CARD.finditer(raw):
        if luhn_ok(m.group(0)):
            return True, "card-pattern"
    for tok in _TOKENISH.findall(raw):
        if tok.lower().startswith("http"):
            continue
        # Long high-entropy strings: mixed charset, not ordinary sentences.
        if len(tok) >= 32 and _entropy(tok) >= 3.5 and len(set(tok)) >= 16:
            return True, "high-entropy"
    return False, ""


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


def _load(store: Any | None) -> list[dict[str, Any]]:
    global _items
    if _items is not None:
        return _items
    raw = _kv(store, KV_ITEMS, []) or []
    rows = raw if isinstance(raw, list) else (raw.get("items") if isinstance(raw, dict) else [])
    _items = [dict(r) for r in (rows or []) if isinstance(r, dict) and r.get("text")]
    return _items


def _save(store: Any | None) -> None:
    _set(store, KV_ITEMS, list((_items or [])[-MAX_ITEMS:]))


def items(store: Any | None = None) -> list[dict[str, Any]]:
    return list(_load(store)[-MAX_ITEMS:])


def clear(store: Any | None = None) -> None:
    global _items, _last_hash
    _items = []
    _last_hash = ""
    _save(store)


def offer(text: str, *, store: Any | None = None, now: float | None = None,
          source_private: bool = False) -> dict[str, Any]:
    """Maybe keep a clip. Never stores secrets or password-manager copies."""
    if not is_enabled(store):
        return {"ok": False, "reason": "off"}
    if source_private:
        return {"ok": False, "reason": "password-manager"}
    raw = (text or "").replace("\x00", "")
    raw = raw.strip()
    if not raw:
        return {"ok": False, "reason": "empty"}
    clipped = raw[:MAX_CHARS]
    flagged, reason = looks_like_secret(clipped)
    if flagged:
        return {"ok": False, "reason": reason or "secret"}
    digest = clipped[:240] + "|" + str(len(clipped))
    global _last_hash
    if digest == _last_hash:
        return {"ok": False, "reason": "duplicate"}
    rows = _load(store)
    if rows and (rows[-1].get("text") or "") == clipped:
        _last_hash = digest
        return {"ok": False, "reason": "duplicate"}
    _last_hash = digest
    item = {"text": clipped, "at": time.time() if now is None else float(now)}
    global _items
    rows.append(item)
    _items = rows[-MAX_ITEMS:]
    _save(store)
    return {"ok": True, "item": item}


def search(store: Any | None, query: str, limit: int = 8) -> list[dict[str, Any]]:
    q = " ".join((query or "").split()).lower()
    rows = items(store)
    if not q:
        return list(reversed(rows[-limit:]))
    hits = []
    for row in reversed(rows):
        text = (row.get("text") or "")
        if q in text.lower():
            hits.append(row)
            if len(hits) >= limit:
                break
    return hits


def _sequence() -> int | None:
    try:
        import ctypes
        user32 = ctypes.windll.user32
        fn = getattr(user32, "GetClipboardSequenceNumber", None)
        if not fn:
            return None
        return int(fn())
    except Exception:
        return None


def _read_text() -> str | None:
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        CF_UNICODETEXT = 13
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return None
        if not user32.OpenClipboard(None):
            return None
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return None
            kernel32.GlobalLock.restype = ctypes.c_void_p
            kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return None
            try:
                return ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()
    except Exception:
        return None


def _foreground_private() -> bool:
    try:
        import vex_focus
        pair = vex_focus._foreground()
        if not pair:
            return False
        title, exe = pair
        return vex_focus.is_private(title, exe)
    except Exception:
        return False


def poll(store: Any | None = None, *, now: float | None = None,
         force: bool = False) -> dict[str, Any] | None:
    """Cheap sequence-number check; only opens the clipboard when it changed."""
    if not is_enabled(store):
        return None
    ts = time.time() if now is None else float(now)
    global _last_poll_at, _last_seq
    if not force and (ts - _last_poll_at) < POLL_GAP:
        return None
    _last_poll_at = ts
    seq = _sequence()
    if seq is not None and seq == _last_seq and not force:
        return None
    if seq is not None:
        _last_seq = seq
    text = _read_text()
    if text is None:
        return None
    return offer(text, store=store, now=ts, source_private=_foreground_private())


def format_hits(hits: list[dict[str, Any]], query: str = "") -> str:
    if not hits:
        if query:
            return f"Nothing in the clipboard history about “{query[:60]}”."
        return "Clipboard history is empty."
    lines = []
    for i, row in enumerate(hits[:8], 1):
        snippet = " ".join((row.get("text") or "").split())[:120]
        lines.append(f"{i}. {snippet}")
    return "Here's what I kept locally:\n" + "\n".join(lines)


def reset_for_tests() -> None:
    global _enabled, _items, _last_seq, _last_poll_at, _last_hash
    _enabled = None
    _items = None
    _last_seq = -1
    _last_poll_at = 0.0
    _last_hash = ""


def set_text(text: str) -> dict[str, Any]:
    """Put text on the system clipboard. Never used to read secrets."""
    value = str(text or "")
    if not value:
        return {"ok": False, "reason": "empty", "message": "Nothing to copy."}
    if os.name != "nt":
        return {"ok": False, "reason": "not_windows", "message": "Clipboard copy is only wired on Windows."}
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        CF_UNICODETEXT = 13
        GMEM_MOVEABLE = 0x0002
        data = value.encode("utf-16le") + b"\x00\x00"
        handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not handle:
            return {"ok": False, "reason": "alloc"}
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            kernel32.GlobalFree(handle)
            return {"ok": False, "reason": "lock"}
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            kernel32.GlobalUnlock(handle)
        if not user32.OpenClipboard(None):
            kernel32.GlobalFree(handle)
            return {"ok": False, "reason": "open"}
        try:
            user32.EmptyClipboard()
            if not user32.SetClipboardData(CF_UNICODETEXT, handle):
                return {"ok": False, "reason": "set"}
            handle = None  # system owns it now
        finally:
            user32.CloseClipboard()
            if handle:
                kernel32.GlobalFree(handle)
        return {"ok": True, "message": "Copied to the clipboard."}
    except Exception as exc:
        return {"ok": False, "reason": type(exc).__name__, "message": "I could not copy that to the clipboard."}
