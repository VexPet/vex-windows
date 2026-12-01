"""Read-only Stripe money pulse for the configured products (starter examples: Starter and Pack).

Uses a locally stored restricted key (DPAPI kv) or a process/user env
value if one already exists. Never writes to Stripe, never prints the
key, and never calls Groq.
"""
from __future__ import annotations

import base64
import json
import re
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any, Callable

KV_KEY = "stripe_restricted_key"
KV_CACHE = "money_pulse"
KV_FIRST_SALE = "money_first_sale"
ENV_NAMES = ("STRIPE_RESTRICTED_KEY", "STRIPE_SECRET_KEY", "STRIPE_API_KEY")
DAILY_GAP = 20 * 3600  # once a day, with a little slack if the clock drifts
API_BASE = "https://api.stripe.com/v1"
PRODUCTS = (
    {"id": "starter", "label": "Starter", "amount_cents": 1900, "currency": "aud",
     "names": ("starter",)},
    {"id": "pack", "label": "Pack", "amount_cents": 2900, "currency": "aud",
     "names": ("pack",)},
)
_KEY_RE = re.compile(r"^(rk|sk)_(live|test)_[A-Za-z0-9]{8,}$")

HttpGet = Callable[[str, str], dict[str, Any]]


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


def looks_like_stripe_key(value: str) -> bool:
    return bool(_KEY_RE.match((value or "").strip()))


_REDACT_KEY = re.compile(r"(?i)((?:rk|sk)_(?:live|test)_)[A-Za-z0-9]+")


def redact_secrets(text: str) -> str:
    """Replace Stripe-shaped keys so they never appear in chat logs or bubbles."""
    return _REDACT_KEY.sub(r"\1[redacted]", text or "")


def _read_user_env(name: str) -> str:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment") as key:
            val, _typ = winreg.QueryValueEx(key, name)
            return str(val or "")
    except Exception:
        return ""


def _stored_key(store: Any | None) -> str:
    raw = _kv(store, KV_KEY, "") or ""
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return ""


def load_key(store: Any | None = None) -> str:
    """Return the key if present. Caller must never print or log it."""
    key = _stored_key(store)
    if looks_like_stripe_key(key):
        return key
    import os
    for name in ENV_NAMES:
        val = (os.environ.get(name) or _read_user_env(name) or "").strip()
        if looks_like_stripe_key(val):
            return val
    return ""


def has_key(store: Any | None = None) -> bool:
    return bool(load_key(store))


def key_kind(store: Any | None = None) -> str:
    key = load_key(store)
    if not key:
        return "none"
    if key.startswith("rk_"):
        return "restricted"
    if key.startswith("sk_"):
        return "secret"
    return "other"


def set_key(store: Any | None, value: str) -> dict[str, Any]:
    raw = (value or "").strip()
    if not looks_like_stripe_key(raw):
        return {
            "ok": False,
            "reason": "invalid",
            "message": (
                "That does not look like a Stripe restricted key (rk_live_… or rk_test_…). "
                "Paste a read-only restricted key; I will encrypt it on this laptop and never print it."
            ),
        }
    _set(store, KV_KEY, raw)
    kind = "restricted" if raw.startswith("rk_") else "secret"
    note = ""
    if kind != "restricted":
        note = " A restricted read-only key (rk_…) is safer; I'll still only send GET requests."
    return {
        "ok": True,
        "kind": kind,
        "message": "Stripe key saved encrypted on this laptop. I'll only use it for a read-only sales check." + note,
    }


def clear_key(store: Any | None) -> None:
    _set(store, KV_KEY, "")


def _blob(obj: Any) -> str:
    if not obj:
        return ""
    if isinstance(obj, dict):
        bits = [str(obj.get(k) or "") for k in (
            "description", "name", "statement_descriptor", "statement_descriptor_suffix",
            "receipt_email",
        )]
        meta = obj.get("metadata") or {}
        if isinstance(meta, dict):
            bits.extend(str(v) for v in meta.values())
        display = obj.get("display_items") or obj.get("line_items") or []
        if isinstance(display, dict):
            display = display.get("data") or []
        if isinstance(display, list):
            for item in display:
                if isinstance(item, dict):
                    bits.append(_blob(item))
                    bits.append(_blob(item.get("price") or {}))
                    bits.append(_blob(item.get("price_data") or {}))
                    bits.append(_blob(item.get("product") or {}))
        return " ".join(bits).lower()
    return str(obj).lower()


def _cents(obj: dict[str, Any]) -> int:
    for key in ("amount_captured", "amount_total", "amount"):
        if obj.get(key) is not None:
            try:
                return int(obj.get(key) or 0)
            except (TypeError, ValueError):
                continue
    return 0


def _currency(obj: dict[str, Any]) -> str:
    return str(obj.get("currency") or "").strip().lower()


def _successful_charge(obj: dict[str, Any]) -> bool:
    status = str(obj.get("status") or "").lower()
    if obj.get("paid") is True or status in {"succeeded", "paid"}:
        return not bool(obj.get("refunded"))
    return False


def _successful_session(obj: dict[str, Any]) -> bool:
    pay = str(obj.get("payment_status") or "").lower()
    status = str(obj.get("status") or "").lower()
    return pay == "paid" or status in {"complete", "completed"}


def _match_product(obj: dict[str, Any]) -> str | None:
    cents = _cents(obj)
    cur = _currency(obj)
    blob = _blob(obj)
    for prod in PRODUCTS:
        names = prod["names"]
        if any(n in blob for n in names):
            return str(prod["id"])
        if cents == prod["amount_cents"] and (not cur or cur == prod["currency"]):
            return str(prod["id"])
    return None


def _dedupe_key(kind: str, obj: dict[str, Any]) -> str:
    for key in ("payment_intent", "id", "charge"):
        val = obj.get(key)
        if isinstance(val, dict):
            val = val.get("id")
        if val:
            return str(val)
    return kind + ":" + str(obj.get("created") or "") + ":" + str(_cents(obj))


def parse_sales(charges: list[dict[str, Any]] | None,
                sessions: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Summarise successful payments for the configured products from mocked or live lists."""
    tallies = {p["id"]: {"count": 0, "total_cents": 0, "label": p["label"],
                         "unit_cents": p["amount_cents"]} for p in PRODUCTS}
    seen: set[str] = set()
    last_ts = 0.0
    rows: list[tuple[str, dict[str, Any]]] = []
    for obj in charges or []:
        if isinstance(obj, dict) and _successful_charge(obj):
            rows.append(("charge", obj))
    for obj in sessions or []:
        if isinstance(obj, dict) and _successful_session(obj):
            rows.append(("session", obj))
    for kind, obj in rows:
        pid = _match_product(obj)
        if not pid:
            continue
        key = _dedupe_key(kind, obj)
        if key in seen:
            continue
        seen.add(key)
        tallies[pid]["count"] += 1
        tallies[pid]["total_cents"] += _cents(obj) or tallies[pid]["unit_cents"]
        try:
            created = float(obj.get("created") or 0)
        except (TypeError, ValueError):
            created = 0.0
        if created:
            last_ts = max(last_ts, created)
    total = sum(t["total_cents"] for t in tallies.values())
    count = sum(t["count"] for t in tallies.values())
    return {
        "starter": tallies["starter"],
        "pack": tallies["pack"],
        "total_cents": total,
        "total_count": count,
        "currency": "aud",
        "last_sale_at": last_ts or None,
    }


def format_aud(cents: int) -> str:
    return f"A${cents / 100:.0f}" if cents % 100 == 0 else f"A${cents / 100:.2f}"


def format_summary(summary: dict[str, Any] | None, *, missing_key: bool = False) -> str:
    if missing_key:
        return (
            "Money pulse needs a restricted Stripe key. "
            "Paste one in the phone Money card or say “Vex, set stripe key” — I'll encrypt it here and only read charges."
        )
    if not summary:
        return "No money pulse yet."
    pp = summary.get("starter") or {}
    fp = summary.get("pack") or {}
    return (
        f"Money: Starter {int(pp.get('count') or 0)} ({format_aud(int(pp.get('total_cents') or 0))}) · "
        f"Pack {int(fp.get('count') or 0)} ({format_aud(int(fp.get('total_cents') or 0))}) · "
        f"total {format_aud(int(summary.get('total_cents') or 0))}."
    )


def last_pulse(store: Any | None = None) -> dict[str, Any]:
    raw = _kv(store, KV_CACHE, {}) or {}
    return dict(raw) if isinstance(raw, dict) else {}


def first_sale_done(store: Any | None = None) -> bool:
    return bool(_kv(store, KV_FIRST_SALE, False))


def _http_get(url: str, key: str) -> dict[str, Any]:
    token = base64.b64encode((key + ":").encode("utf-8")).decode("ascii")
    req = urllib.request.Request(url, method="GET", headers={
        "Authorization": "Basic " + token,
        "Accept": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
            data = json.loads(raw)
            return data if isinstance(data, dict) else {"data": []}
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"stripe HTTP {exc.code}") from None
    except urllib.error.URLError:
        raise RuntimeError("stripe unreachable") from None


def _list(kind: str, key: str, http_get: HttpGet) -> list[dict[str, Any]]:
    url = f"{API_BASE}/{kind}?limit=100"
    data = http_get(url, key)
    rows = data.get("data") if isinstance(data, dict) else []
    return [r for r in (rows or []) if isinstance(r, dict)]


def refresh(store: Any | None, *, http_get: HttpGet | None = None,
            now: float | None = None, key: str | None = None) -> dict[str, Any]:
    ts = time.time() if now is None else float(now)
    secret = (key if key is not None else load_key(store))
    if not secret:
        result = {
            "ok": False,
            "reason": "no_key",
            "has_key": False,
            "message": format_summary(None, missing_key=True),
            "at": ts,
        }
        return result
    getter = http_get or _http_get
    try:
        charges = _list("charges", secret, getter)
        sessions = _list("checkout/sessions", secret, getter)
    except Exception as exc:
        return {
            "ok": False,
            "reason": "fetch_failed",
            "has_key": True,
            "message": "I couldn't reach Stripe for a read-only pulse just now. I'll try again later.",
            "error_class": type(exc).__name__,
            "at": ts,
        }
    summary = parse_sales(charges, sessions)
    celebrate = False
    celebrate_text = ""
    if int(summary.get("total_count") or 0) > 0 and not first_sale_done(store):
        _set(store, KV_FIRST_SALE, {"at": ts, "total_count": summary["total_count"]})
        celebrate = True
        if (summary["starter"]["count"] and not summary["pack"]["count"]):
            celebrate_text = "First real Starter sale landed. Nice one."
        elif (summary["pack"]["count"] and not summary["starter"]["count"]):
            celebrate_text = "First Pack sale landed. Nice one."
        else:
            celebrate_text = "First real sale landed. " + format_summary(summary)
    cache = {
        "at": ts,
        "date": datetime.fromtimestamp(ts).strftime("%Y-%m-%d"),
        "summary": summary,
        "has_key": True,
    }
    _set(store, KV_CACHE, cache)
    return {
        "ok": True,
        "has_key": True,
        "summary": summary,
        "message": format_summary(summary),
        "celebrate": celebrate,
        "celebrate_text": celebrate_text,
        "at": ts,
    }


def maybe_daily(store: Any | None, *, http_get: HttpGet | None = None,
                now: float | None = None, force: bool = False) -> dict[str, Any] | None:
    """Fetch at most about once a day. Safe on the watchman worker thread."""
    ts = time.time() if now is None else float(now)
    if not force:
        prev = last_pulse(store)
        at = float(prev.get("at") or 0)
        if at and (ts - at) < DAILY_GAP:
            return None
        if not has_key(store):
            # Don't hammer anything; remember we looked so the daily card can mention the need once cached? Skip.
            return None
    return refresh(store, http_get=http_get, now=ts)


def card_line(store: Any | None = None, *, queried: bool = False) -> str:
    pulse = last_pulse(store)
    summary = pulse.get("summary") if isinstance(pulse, dict) else None
    if summary and (queried or int((summary or {}).get("total_count") or 0) > 0):
        return format_summary(summary)
    if queried and not has_key(store):
        return format_summary(None, missing_key=True)
    return ""


def payload(store: Any | None, *, nonce: str = "") -> dict[str, Any]:
    pulse = last_pulse(store)
    summary = pulse.get("summary") if pulse else None
    keyed = has_key(store)
    return {
        "ok": True,
        "has_key": keyed,
        "key_kind": key_kind(store) if keyed else "none",
        "summary": summary or {},
        "text": format_summary(summary, missing_key=(not keyed and not summary)),
        "at": pulse.get("at") if pulse else None,
        "nonce": nonce,
    }


def reset_for_tests() -> None:
    return
