"""Sales desk: Vex drafts, the owner approves each item with one tap.

Two item kinds:
  - payment_link: create a Stripe Payment Link for an existing product/price
  - post: outreach text (X post, follow-up, abandoned-checkout nudge)

Nothing auto-executes. There is no Approve All. Approving a post only
marks it approved and offers the text to copy; Vex never sends, posts,
or emails. Approving a payment link uses a *separate* restricted write
key (Payment Links write + Products/Prices read) stored under its own
DPAPI name. The money-pulse read key is never used for writes, and the
sales key is never used for anything except listing products/prices and
POSTing /v1/payment_links.
"""
from __future__ import annotations

import json
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable
from urllib.parse import urlparse

import vex_money

KV_SALES_KEY = "stripe_sales_key"
KV_QUEUE = "sales_desk_queue"
KV_AUTO_ON = "sales_auto_draft_on"

ENV_SALES = ("STRIPE_SALES_KEY",)
API_BASE = "https://api.stripe.com/v1"
PENDING_CAP = 5
AUTO_GAP_DAYS = 7
AUTO_ONE_PER_DAY = True

STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_APPROVED_PENDING = "approved_pending"
STATUS_CREATED = "created"
STATUS_DENIED = "denied"

KIND_LINK = "payment_link"
KIND_POST = "post"

POST_KINDS = ("x_post", "follow_up", "abandoned_checkout")

# First-person / founder-story markers the brand must not use.
# Owner names come from vex_config "owner" (name + aliases); none ship filled in.
_FACELESS_BAN = re.compile(
    r"\b(my wife|my kids?|my story|"
    r"i (?:built|founded|started|am a)|selfie|headshot|my photo)\b",
    re.I,
)


def _owner_name_re() -> re.Pattern[str] | None:
    try:
        import vex_config
        names = vex_config.owner_aliases()
    except Exception:
        names = []
    parts = [re.escape(n) for n in names if n]
    if not parts:
        return None
    return re.compile(r"\b(" + "|".join(parts) + r")\b", re.I)



HttpGet = Callable[[str, str], dict[str, Any]]
HttpPost = Callable[[str, str, dict[str, str]], dict[str, Any]]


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


def _audit(action: str, *, ok: bool = True, detail: str = "", actor: str = "vex") -> None:
    try:
        import vex_audit
        vex_audit.append(
            "config",
            "sales:" + action,
            ok=ok,
            detail=vex_money.redact_secrets((detail or "")[:200]),
            actor=actor,
        )
    except Exception:
        pass


def looks_like_stripe_key(value: str) -> bool:
    return vex_money.looks_like_stripe_key(value)


def load_sales_key(store: Any | None = None) -> str:
    """Return the sales write key if present. Never falls back to the money-pulse key."""
    raw = _kv(store, KV_SALES_KEY, "") or ""
    key = raw.strip() if isinstance(raw, str) else ""
    if looks_like_stripe_key(key):
        # Refuse to treat the read-only money key as a write key, even if pasted twice.
        money = ""
        try:
            money = vex_money.load_key(store) or ""
        except Exception:
            money = ""
        if money and key == money:
            return ""
        return key
    import os
    for name in ENV_SALES:
        val = (os.environ.get(name) or "").strip()
        if looks_like_stripe_key(val):
            money = ""
            try:
                money = vex_money.load_key(store) or ""
            except Exception:
                money = ""
            if money and val == money:
                return ""
            return val
    return ""


def has_sales_key(store: Any | None = None) -> bool:
    return bool(load_sales_key(store))


def set_sales_key(store: Any | None, value: str) -> dict[str, Any]:
    raw = (value or "").strip()
    if not looks_like_stripe_key(raw):
        return {
            "ok": False,
            "reason": "invalid",
            "message": (
                "That does not look like a Stripe restricted key (rk_live_… or rk_test_…). "
                "Paste a separate sales key with Payment Links write and Products/Prices read. "
                "I'll encrypt it on this laptop and never print it."
            ),
        }
    money = ""
    try:
        money = vex_money.load_key(store) or ""
    except Exception:
        money = ""
    if money and raw == money:
        return {
            "ok": False,
            "reason": "same_as_read_key",
            "message": (
                "That is the money-pulse read key. The sales key has to be a separate restricted key "
                "with Payment Links write plus Products and Prices read. I will not store the read key for writes."
            ),
        }
    _set(store, KV_SALES_KEY, raw)
    _audit("set_key", ok=True, detail="sales key saved", actor="operator")
    kind = "restricted" if raw.startswith("rk_") else "secret"
    note = ""
    if kind != "restricted":
        note = " A restricted key (rk_…) with only those permissions is safer."
    return {
        "ok": True,
        "kind": kind,
        "message": (
            "Sales key saved encrypted on this laptop, separate from the money-pulse read key. "
            "I'll only use it to look up products/prices and create payment links after you approve one."
            + note
        ),
    }


def clear_sales_key(store: Any | None) -> None:
    _set(store, KV_SALES_KEY, "")


def load_queue(store: Any | None) -> list[dict[str, Any]]:
    raw = _kv(store, KV_QUEUE, []) or []
    if not isinstance(raw, list):
        return []
    return [dict(x) for x in raw if isinstance(x, dict)]


def _save_queue(store: Any | None, items: list[dict[str, Any]]) -> None:
    # Keep a short history so the panel can show recent approvals, but cap growth.
    _set(store, KV_QUEUE, items[-40:])


def pending_items(store: Any | None) -> list[dict[str, Any]]:
    return [i for i in load_queue(store) if i.get("status") == STATUS_PENDING]


def get_item(store: Any | None, item_id: str) -> dict[str, Any] | None:
    want = str(item_id or "").strip()
    if not want:
        return None
    for item in load_queue(store):
        if str(item.get("id") or "") == want:
            return dict(item)
    return None


def _update(store: Any | None, item: dict[str, Any]) -> dict[str, Any]:
    items = load_queue(store)
    found = False
    for i, row in enumerate(items):
        if str(row.get("id") or "") == str(item.get("id") or ""):
            items[i] = dict(item)
            found = True
            break
    if not found:
        items.append(dict(item))
    _save_queue(store, items)
    return dict(item)


def _new_id() -> str:
    return secrets.token_hex(4)


def faceless(text: str) -> str:
    """Strip personal name/story markers so the brand stays faceless."""
    cleaned = text or ""
    cre = _owner_name_re()
    if cre is not None:
        cleaned = cre.sub("", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned


def is_faceless(text: str) -> bool:
    if _FACELESS_BAN.search(text or ""):
        return False
    cre = _owner_name_re()
    if cre is not None and cre.search(text or ""):
        return False
    return True


def _ensure_faceless(text: str, fallback: str) -> str:
    cleaned = faceless(text)
    if cleaned and is_faceless(cleaned):
        return cleaned
    return fallback


def days_since_sale(pulse: dict[str, Any] | None, *, now: float | None = None) -> float | None:
    """Days since the last matched sale, or a large number if there has never been one."""
    ts = time.time() if now is None else float(now)
    if not pulse:
        return None
    summary = pulse.get("summary") if isinstance(pulse, dict) else None
    if not isinstance(summary, dict):
        # pulse itself may already be a summary
        summary = pulse if "total_count" in (pulse or {}) else {}
    last = summary.get("last_sale_at") or pulse.get("last_sale_at")
    count = int(summary.get("total_count") or 0)
    if last:
        try:
            return max(0.0, (ts - float(last)) / 86400.0)
        except (TypeError, ValueError):
            return None
    if count == 0:
        return 10_000.0
    return None


def _product(pid: str) -> dict[str, Any]:
    for prod in vex_money.PRODUCTS:
        if prod["id"] == pid:
            return prod
    return dict(vex_money.PRODUCTS[0])


def _template_post(kind: str, product_id: str, topic: str = "") -> str:
    prod = _product(product_id)
    label = prod["label"]
    price = vex_money.format_aud(int(prod["amount_cents"]))
    topic = faceless(topic or label)
    if kind == "abandoned_checkout":
        return (
            f"Still considering {label}? The checkout is waiting. {price}, no fuss. "
            "Use your saved payment link when you're ready."
        )
    if kind == "follow_up":
        return (
            f"{label} is ready when you are — {price}, delivered as a digital pack. "
            "Here's the link if you want another look."
        )
    # x_post default
    if topic and topic.lower() not in label.lower():
        return f"{label}: {topic}. {price}. A faceless digital pack — link in the reply when it's approved."
    return f"{label} is a faceless digital pack, {price}. Share the payment link once it's approved."


def _template_link_rationale(product_id: str, promo: bool) -> str:
    prod = _product(product_id)
    label = prod["label"]
    standard = vex_money.format_aud(int(prod["amount_cents"]))
    if promo:
        return (
            f"No sales in a week, so this is a promo payment link for an existing {label} price "
            f"(a lower existing price if Stripe already has one, otherwise the standard {standard} price). "
            "Nothing is created until you approve it."
        )
    return (
        f"A payment link for the existing {label} price ({standard}). "
        "Nothing is created until you approve it."
    )


def enqueue(store: Any | None, item: dict[str, Any]) -> dict[str, Any]:
    """Add a pending item, enforcing the 5-pending cap."""
    if len(pending_items(store)) >= PENDING_CAP:
        return {
            "ok": False,
            "reason": "cap",
            "message": "The sales desk already has 5 pending ideas. Approve or deny one first.",
        }
    row = dict(item)
    row.setdefault("id", _new_id())
    row.setdefault("status", STATUS_PENDING)
    row.setdefault("created_at", time.time())
    row["text"] = _ensure_faceless(str(row.get("text") or ""), str(row.get("text") or "A short faceless note."))
    if not is_faceless(row["text"]):
        row["text"] = "A short faceless note about the pack."
    items = load_queue(store)
    items.append(row)
    _save_queue(store, items)
    _audit("draft", ok=True, detail=f"{row.get('kind')} #{row['id']}", actor="vex")
    return {"ok": True, "item": row, "message": _draft_message(row)}


def _draft_message(item: dict[str, Any]) -> str:
    kind = item.get("kind")
    if kind == KIND_LINK:
        return (
            f"Filed a payment-link idea #{item.get('id')} on the Sales desk. "
            "It waits for your tap — I won't create anything in Stripe until you approve it."
        )
    return (
        f"Filed a post draft #{item.get('id')} on the Sales desk. "
        "Approve it and I'll copy the text; I will not send, post, or email it myself."
    )


def draft_payment_link(store: Any | None, *, product_id: str = "starter",
                       promo: bool = False, source: str = "command",
                       now: float | None = None) -> dict[str, Any]:
    prod = _product(product_id)
    title = ("Promo " if promo else "") + prod["label"] + " payment link"
    item = {
        "id": _new_id(),
        "kind": KIND_LINK,
        "product_id": prod["id"],
        "promo": bool(promo),
        "title": title,
        "rationale": _template_link_rationale(prod["id"], bool(promo)),
        "text": title + ". " + _template_link_rationale(prod["id"], bool(promo)),
        "status": STATUS_PENDING,
        "source": source,
        "created_at": time.time() if now is None else float(now),
    }
    return enqueue(store, item)


def draft_post(store: Any | None, *, topic: str = "", post_kind: str = "x_post",
               product_id: str = "starter", source: str = "command",
               complete_fn: Callable[[str], str] | None = None,
               use_brain: bool = False,
               now: float | None = None) -> dict[str, Any]:
    kind = post_kind if post_kind in POST_KINDS else "x_post"
    fallback = _template_post(kind, product_id, topic)
    body = fallback
    if complete_fn is not None or use_brain:
        body = _maybe_brain_post(topic or _product(product_id)["label"], fallback, complete_fn)
    labels = {
        "x_post": "X post draft",
        "follow_up": "Follow-up draft",
        "abandoned_checkout": "Abandoned-checkout nudge",
    }
    title = labels.get(kind, "Post draft")
    if topic:
        title = title + " about " + faceless(topic)[:60]
    item = {
        "id": _new_id(),
        "kind": KIND_POST,
        "post_kind": kind,
        "product_id": product_id,
        "title": title,
        "rationale": "Outreach text only. Approving copies it; I will not send, post, or email it.",
        "text": _ensure_faceless(body, fallback),
        "status": STATUS_PENDING,
        "source": source,
        "created_at": time.time() if now is None else float(now),
    }
    return enqueue(store, item)


def _maybe_brain_post(topic: str, fallback: str,
                      complete_fn: Callable[[str], str] | None = None) -> str:
    """Optional background-priority brain call. Always falls back to a faceless template."""
    prompt = (
        "Write a short faceless promotional post (max 240 characters) about: "
        f"{faceless(topic)}. Do not use any personal name, photo, or founder story. "
        "No first-person biography. You may name the configured products. "
        "Return only the post text."
    )
    text = ""
    if complete_fn is not None:
        try:
            text = (complete_fn(prompt) or "").strip()
        except Exception:
            text = ""
        return _ensure_faceless(text, fallback)
    try:
        import vex_budget
        slot = vex_budget.acquire("sales_draft")
        if not slot.get("ok"):
            return fallback
        import cloud
        complete = getattr(cloud, "_complete", None)
        if not callable(complete):
            return fallback
        # Keep this a single cheap background call; ignore failures.
        raw = complete(prompt)
        if isinstance(raw, dict):
            text = str(raw.get("text") or raw.get("content") or "")
        else:
            text = str(raw or "")
    except Exception:
        return fallback
    return _ensure_faceless(text, fallback)


def maybe_autodraft(store: Any | None, *, pulse: dict[str, Any] | None = None,
                   now: float | None = None) -> dict[str, Any] | None:
    """At most one automatic idea per day, and only when sales have been quiet for a week."""
    ts = time.time() if now is None else float(now)
    day = time.strftime("%Y-%m-%d", time.localtime(ts))
    if AUTO_ONE_PER_DAY and str(_kv(store, KV_AUTO_ON, "") or "") == day:
        return None
    if pulse is None:
        try:
            pulse = vex_money.last_pulse(store)
        except Exception:
            pulse = None
    if not pulse:
        return None
    quiet = days_since_sale(pulse, now=ts)
    if quiet is None or quiet < AUTO_GAP_DAYS:
        return None
    if len(pending_items(store)) >= PENDING_CAP:
        return None
    # Alternate: promo link one day, a post the next, based on the date.
    y, m, d = (int(x) for x in day.split("-"))
    if (y + m + d) % 2 == 0:
        result = draft_payment_link(store, product_id="starter", promo=True, source="auto", now=ts)
    else:
        result = draft_post(
            store, post_kind="x_post", product_id="starter",
            topic="a quiet week", source="auto", complete_fn=lambda _p: "",
            now=ts,
        )
    if result.get("ok"):
        _set(store, KV_AUTO_ON, day)
        return result
    return None


def sales_idea(store: Any | None, *, pulse: dict[str, Any] | None = None,
               now: float | None = None) -> dict[str, Any]:
    """Manual 'Vex, sales idea' — not limited by the once-a-day auto cap."""
    if pulse is None:
        try:
            pulse = vex_money.last_pulse(store)
        except Exception:
            pulse = None
    quiet = days_since_sale(pulse, now=now) if pulse else 10_000.0
    if quiet is not None and quiet >= AUTO_GAP_DAYS:
        return draft_payment_link(store, product_id="starter", promo=True, source="command", now=now)
    # Recent sales, or no pulse: file a post draft instead of another promo link.
    product_id = "pack"
    if pulse:
        summary = pulse.get("summary") if isinstance(pulse, dict) else {}
        pp = int(((summary or {}).get("starter") or {}).get("count") or 0)
        fp = int(((summary or {}).get("pack") or {}).get("count") or 0)
        product_id = "starter" if pp <= fp else "pack"
    return draft_post(store, post_kind="follow_up", product_id=product_id, source="command", now=now)


def approve(store: Any | None, item_id: str, *, actor: str = "operator",
            http_get: HttpGet | None = None, http_post: HttpPost | None = None,
            copy: bool = False) -> dict[str, Any]:
    """The owner's explicit tap. Never called automatically."""
    item = get_item(store, item_id)
    if not item:
        return {"ok": False, "reason": "missing", "message": "I couldn't find that sales item."}
    if item.get("status") == STATUS_DENIED:
        return {"ok": False, "reason": "denied", "message": "That item was already denied."}
    if item.get("kind") == KIND_POST:
        return _approve_post(store, item, actor=actor, copy=copy)
    if item.get("kind") == KIND_LINK:
        return _approve_link(store, item, actor=actor, http_get=http_get, http_post=http_post)
    return {"ok": False, "reason": "unknown", "message": "I don't know that kind of sales item."}


def _approve_post(store: Any | None, item: dict[str, Any], *,
                  actor: str, copy: bool) -> dict[str, Any]:
    item["status"] = STATUS_APPROVED
    item["decided_at"] = time.time()
    item["actor"] = actor
    if copy:
        item["copied_at"] = time.time()
    _update(store, item)
    _audit("approve_post", ok=True, detail=f"#{item.get('id')}", actor=actor)
    return {
        "ok": True,
        "item": public_item(item),
        "copy_text": item.get("text") or "",
        "message": (
            "Approved. The text is ready to copy — I have not sent, posted, or emailed it."
        ),
    }


def _approve_link(store: Any | None, item: dict[str, Any], *,
                  actor: str, http_get: HttpGet | None,
                  http_post: HttpPost | None) -> dict[str, Any]:
    key = load_sales_key(store)
    if not key:
        item["status"] = STATUS_APPROVED_PENDING
        item["decided_at"] = time.time()
        item["actor"] = actor
        item["note"] = "needs_sales_key"
        _update(store, item)
        _audit("approve_link_pending", ok=True, detail=f"#{item.get('id')} needs sales key", actor=actor)
        return {
            "ok": False,
            "reason": "needs_sales_key",
            "item": public_item(item),
            "message": (
                "Approved, but I still need the separate Stripe sales key to create the payment link. "
                "Set it with “Vex, set stripe sales key” or on the phone Sales card. "
                "This item will stay approved-pending until then — I will not use the money-pulse read key."
            ),
        }
    result = create_payment_link(store, item, http_get=http_get, http_post=http_post, key=key)
    if result.get("ok"):
        item["status"] = STATUS_CREATED
        item["payment_url"] = result.get("url") or ""
        item["price_id"] = result.get("price_id") or ""
        item["decided_at"] = time.time()
        item["actor"] = actor
        item["note"] = ""
        _update(store, item)
        _audit("create_link", ok=True, detail=f"#{item.get('id')}", actor=actor)
        return {
            "ok": True,
            "item": public_item(item),
            "copy_text": item.get("payment_url") or "",
            "message": (
                "Payment link created. I only posted to Stripe payment links, nothing else. "
                "Copy the URL when you want it: " + (item.get("payment_url") or "")
            ),
        }
    # Stay approved-pending on a transient failure so the owner can tap again.
    item["status"] = STATUS_APPROVED_PENDING
    item["decided_at"] = time.time()
    item["actor"] = actor
    item["note"] = result.get("reason") or "create_failed"
    _update(store, item)
    _audit("create_link", ok=False, detail=f"#{item.get('id')} {item['note']}", actor=actor)
    return {
        "ok": False,
        "reason": result.get("reason") or "create_failed",
        "item": public_item(item),
        "message": result.get("message") or "I couldn't create that payment link just then.",
    }


def deny(store: Any | None, item_id: str, *, actor: str = "operator") -> dict[str, Any]:
    item = get_item(store, item_id)
    if not item:
        return {"ok": False, "reason": "missing", "message": "I couldn't find that sales item."}
    item["status"] = STATUS_DENIED
    item["decided_at"] = time.time()
    item["actor"] = actor
    _update(store, item)
    _audit("deny", ok=True, detail=f"#{item.get('id')}", actor=actor)
    return {"ok": True, "item": public_item(item), "message": f"Denied sales item #{item.get('id')}."}


def approve_all(*_a, **_k) -> dict[str, Any]:
    """Intentionally absent as a capability. Always refuse."""
    return {
        "ok": False,
        "reason": "no_approve_all",
        "message": "Sales items need a single tap each. There is no Approve All on the sales desk.",
    }


def mark_copied(store: Any | None, item_id: str, *, actor: str = "operator") -> dict[str, Any]:
    item = get_item(store, item_id)
    if not item:
        return {"ok": False, "reason": "missing", "message": "I couldn't find that sales item."}
    item["copied_at"] = time.time()
    _update(store, item)
    _audit("copy", ok=True, detail=f"#{item.get('id')}", actor=actor)
    text = item.get("payment_url") if item.get("kind") == KIND_LINK else item.get("text")
    return {
        "ok": True,
        "item": public_item(item),
        "copy_text": text or "",
        "message": "Copied locally. I still have not sent, posted, or emailed anything.",
    }


def copy_text_for(item: dict[str, Any] | None) -> str:
    if not item:
        return ""
    if item.get("kind") == KIND_LINK:
        return str(item.get("payment_url") or "")
    return str(item.get("text") or "")


# ---- Stripe payment links (sales key only) ---------------------------------

def _allowed_get(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    if parsed.scheme != "https" or parsed.netloc != "api.stripe.com":
        return False
    path = parsed.path or ""
    return path == "/v1/prices" or path.startswith("/v1/prices?") \
        or path == "/v1/products" or path.startswith("/v1/products?") \
        or path.startswith("/v1/prices/") or path.startswith("/v1/products/")


def _allowed_post(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    return (
        parsed.scheme == "https"
        and parsed.netloc == "api.stripe.com"
        and parsed.path == "/v1/payment_links"
        and not parsed.params and not parsed.query
    )



def _stripe_http_error(exc, *, method: str) -> RuntimeError:
    """Classify Stripe HTTP errors. Never auto-retry POSTs (side effect)."""
    code = int(getattr(exc, "code", 0) or 0)
    retry_after = None
    try:
        retry_after = exc.headers.get("Retry-After") if getattr(exc, "headers", None) else None
    except Exception:
        retry_after = None
    body = ""
    try:
        body = (exc.read() or b"").decode("utf-8", errors="replace")[:300]
    except Exception:
        body = ""
    limited = code == 429
    try:
        import vex_budget
        limited = vex_budget.is_rate_limit(status=code, text=body)
        if limited:
            kind = "sales_read" if method == "GET" else "sales_post"
            vex_budget.record_limit(
                "stripe",
                status=code,
                retry_after=retry_after,
                text=body,
                kind=kind,
                key="stripe:" + method.lower(),
                title="stripe " + method.lower(),
                executable=False,
            )
    except Exception:
        pass
    if limited:
        return RuntimeError("stripe rate-limited")
    return RuntimeError(f"stripe HTTP {code}")


def _http_get(url: str, key: str) -> dict[str, Any]:
    if not _allowed_get(url):
        raise RuntimeError("blocked stripe get")
    token = __import__("base64").b64encode((key + ":").encode("utf-8")).decode("ascii")
    req = urllib.request.Request(url, method="GET", headers={
        "Authorization": "Basic " + token,
        "Accept": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, dict) else {"data": []}
    except urllib.error.HTTPError as exc:
        raise _stripe_http_error(exc, method="GET") from None
    except urllib.error.URLError:
        raise RuntimeError("stripe unreachable") from None


def _http_post(url: str, key: str, fields: dict[str, str]) -> dict[str, Any]:
    if not _allowed_post(url):
        raise RuntimeError("blocked stripe post")
    token = __import__("base64").b64encode((key + ":").encode("utf-8")).decode("ascii")
    body = urllib.parse.urlencode(fields).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": "Basic " + token,
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded",
    })
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, dict) else {}
    except urllib.error.HTTPError as exc:
        raise _stripe_http_error(exc, method="POST") from None
    except urllib.error.URLError:
        raise RuntimeError("stripe unreachable") from None


def _price_matches(price: dict[str, Any], product_id: str) -> bool:
    prod = _product(product_id)
    names = tuple(n.lower() for n in prod["names"]) + (prod["label"].lower(),)
    blob_bits = [
        str(price.get("nickname") or ""),
        str(price.get("id") or ""),
    ]
    product = price.get("product")
    if isinstance(product, dict):
        blob_bits.extend(str(product.get(k) or "") for k in ("name", "description", "id"))
        meta = product.get("metadata") or {}
        if isinstance(meta, dict):
            blob_bits.extend(str(v) for v in meta.values())
    elif product:
        blob_bits.append(str(product))
    meta = price.get("metadata") or {}
    if isinstance(meta, dict):
        blob_bits.extend(str(v) for v in meta.values())
    blob = " ".join(blob_bits).lower()
    if any(n in blob for n in names):
        return True
    try:
        amount = int(price.get("unit_amount") or 0)
    except (TypeError, ValueError):
        amount = 0
    cur = str(price.get("currency") or "").lower()
    return amount == int(prod["amount_cents"]) and (not cur or cur == prod["currency"])


def pick_price(prices: list[dict[str, Any]], product_id: str, *, promo: bool) -> dict[str, Any] | None:
    """Choose an existing active price. Promo prefers a lower existing price; never creates one."""
    prod = _product(product_id)
    standard = int(prod["amount_cents"])
    matches = []
    for price in prices or []:
        if not isinstance(price, dict):
            continue
        if price.get("active") is False:
            continue
        if not _price_matches(price, product_id):
            continue
        try:
            amount = int(price.get("unit_amount") or 0)
        except (TypeError, ValueError):
            amount = 0
        matches.append((amount, price))
    if not matches:
        return None
    matches.sort(key=lambda row: row[0] or 10**12)
    if promo:
        cheaper = [row for row in matches if row[0] and row[0] < standard]
        if cheaper:
            return cheaper[0][1]
    for amount, price in matches:
        if amount == standard:
            return price
    return matches[0][1]


def create_payment_link(store: Any | None, item: dict[str, Any], *,
                        http_get: HttpGet | None = None,
                        http_post: HttpPost | None = None,
                        key: str | None = None) -> dict[str, Any]:
    """Create a Payment Link for an existing price. Sales key only; GET prices, POST payment_links."""
    secret = key if key is not None else load_sales_key(store)
    if not secret:
        return {
            "ok": False,
            "reason": "needs_sales_key",
            "message": "I need the separate Stripe sales key to create a payment link.",
        }
    # Belt and braces: never send the money-pulse key.
    try:
        money = vex_money.load_key(store) or ""
    except Exception:
        money = ""
    if money and secret == money:
        return {
            "ok": False,
            "reason": "same_as_read_key",
            "message": "The sales key has to be a separate write key, not the money-pulse read key.",
        }
    getter = http_get or _http_get
    poster = http_post or _http_post
    try:
        listed = getter(API_BASE + "/prices?active=true&limit=100", secret)
    except Exception as exc:
        if "rate-limited" in str(exc).lower():
            try:
                import vex_budget
                extra = vex_budget.status_line()
            except Exception:
                extra = ""
            return {
                "ok": False,
                "reason": "rate_limited",
                "queued": False,
                "message": ((extra + ". ") if extra else "") + "I couldn't list prices just then; I won't create a payment link automatically.",
            }
        return {
            "ok": False,
            "reason": "lookup_failed",
            "message": "I couldn't list existing prices with the sales key just then.",
        }
    rows = listed.get("data") if isinstance(listed, dict) else []
    if not isinstance(rows, list):
        rows = []
    price = pick_price(rows, str(item.get("product_id") or "starter"), promo=bool(item.get("promo")))
    if not price or not price.get("id"):
        return {
            "ok": False,
            "reason": "no_price",
            "message": "I couldn't find an existing Stripe price for that product, so I didn't create a link.",
        }
    fields = {
        "line_items[0][price]": str(price["id"]),
        "line_items[0][quantity]": "1",
    }
    try:
        created = poster(API_BASE + "/payment_links", secret, fields)
    except Exception as exc:
        if "rate-limited" in str(exc).lower():
            try:
                import vex_budget
                extra = vex_budget.status_line()
            except Exception:
                extra = ""
            return {
                "ok": False,
                "reason": "rate_limited",
                "queued": False,
                "message": ((extra + ". ") if extra else "") + "I won't retry creating that payment link automatically. The item stays approved-pending.",
            }
        return {
            "ok": False,
            "reason": "create_failed",
            "message": "Stripe didn't accept the payment-link request just then. The item stays approved-pending.",
        }
    url = ""
    if isinstance(created, dict):
        url = str(created.get("url") or "")
    if not url:
        return {
            "ok": False,
            "reason": "create_failed",
            "message": "Stripe didn't return a payment-link URL. The item stays approved-pending.",
        }
    return {"ok": True, "url": url, "price_id": str(price["id"])}


def public_item(item: dict[str, Any] | None) -> dict[str, Any]:
    if not item:
        return {}
    keys = (
        "id", "kind", "post_kind", "product_id", "promo", "title", "rationale",
        "text", "status", "source", "created_at", "decided_at", "payment_url",
        "price_id", "note", "copied_at",
    )
    out = {k: item.get(k) for k in keys if k in item}
    # Never include a key-shaped field if one slipped in.
    for banned in ("key", "secret", "authorization", "stripe_key", "sales_key"):
        out.pop(banned, None)
    if out.get("text"):
        out["text"] = vex_money.redact_secrets(str(out["text"]))
    if out.get("rationale"):
        out["rationale"] = vex_money.redact_secrets(str(out["rationale"]))
    return out


def current_item(store: Any | None) -> dict[str, Any] | None:
    """The one item the desk should show for a single tap: oldest pending, else approved-pending."""
    items = load_queue(store)
    pending = [i for i in items if i.get("status") == STATUS_PENDING]
    if pending:
        pending.sort(key=lambda i: float(i.get("created_at") or 0))
        return pending[0]
    waiting = [i for i in items if i.get("status") == STATUS_APPROVED_PENDING]
    if waiting:
        waiting.sort(key=lambda i: float(i.get("created_at") or 0))
        return waiting[0]
    return None


def card_line(store: Any | None = None) -> str:
    n = len(pending_items(store))
    waiting = sum(1 for i in load_queue(store) if i.get("status") == STATUS_APPROVED_PENDING)
    bits = []
    if n:
        bits.append(f"{n} sales idea{'s' if n != 1 else ''} waiting for your tap")
    if waiting:
        bits.append(f"{waiting} approved, needing the sales key")
    if not bits:
        return ""
    return "Sales desk: " + "; ".join(bits) + "."


def status_line(store: Any | None = None) -> str:
    n = len(pending_items(store))
    keyed = "Sales write key is set." if has_sales_key(store) else (
        "No sales write key yet — payment links will stay approved-pending until you set one."
    )
    current = current_item(store)
    if current:
        return (
            f"Sales desk: {n} pending. Current #{current.get('id')} "
            f"({current.get('title')}, {current.get('status')}). {keyed} "
            "Approve or deny one at a time — there is no Approve All."
        )
    return f"Sales desk is clear ({n} pending). {keyed}"


def payload(store: Any | None, *, nonce: str = "") -> dict[str, Any]:
    items = [public_item(i) for i in load_queue(store)]
    current = current_item(store)
    return {
        "ok": True,
        "has_sales_key": has_sales_key(store),
        "pending": len(pending_items(store)),
        "cap": PENDING_CAP,
        "current": public_item(current) if current else None,
        "items": items[-20:],
        "line": card_line(store) or status_line(store),
        "nonce": nonce,
    }


def reset_for_tests() -> None:
    return
