"""Pinned-topic foraging digest — at most three topics, once a day, quiet.

Reuses vex_forage safety (stdlib GET, 384 KB cap, private-IP block,
untrusted-text sanitization, offline fallback, quiet hours). Never pings.
"""
from __future__ import annotations

import time
from typing import Any

MAX_TOPICS = 3
KV_TOPICS = "digest_topics"
KV_ITEMS = "digest_items"
KV_LAST_DAY = "digest_last_day"


def _sanitize(topic: str) -> str:
    try:
        import vex_forage
        return vex_forage.sanitize_topic(topic)
    except Exception:
        return " ".join((topic or "").split())[:80]


def list_topics(store: Any | None) -> list[str]:
    if store is None:
        return []
    try:
        rows = store.get_kv(KV_TOPICS, []) or []
    except Exception:
        return []
    out: list[str] = []
    for raw in rows:
        topic = _sanitize(str(raw))
        if topic and topic.lower() not in {t.lower() for t in out}:
            out.append(topic)
    return out[:MAX_TOPICS]


def _save_topics(store: Any, topics: list[str]) -> None:
    store.set_kv(KV_TOPICS, list(topics)[:MAX_TOPICS])


def pin_topic(store: Any, topic: str) -> dict[str, Any]:
    topic = _sanitize(topic)
    if not topic:
        return {"ok": False, "reason": "empty", "message": "Give me a topic to pin, love."}
    topics = list_topics(store)
    if any(t.lower() == topic.lower() for t in topics):
        return {"ok": True, "topics": topics, "message": f"“{topic}” is already pinned."}
    if len(topics) >= MAX_TOPICS:
        return {"ok": False, "reason": "limit", "topics": topics,
                "message": f"I only keep three pins. Unpin one before adding “{topic}”."}
    topics.append(topic)
    _save_topics(store, topics)
    return {"ok": True, "topics": topics, "message": f"Pinned “{topic}”. I will fold a quiet digest once a day."}


def unpin_topic(store: Any, topic: str) -> dict[str, Any]:
    topic = _sanitize(topic)
    topics = list_topics(store)
    kept = [t for t in topics if t.lower() != topic.lower()]
    if len(kept) == len(topics):
        return {"ok": False, "reason": "missing", "topics": topics,
                "message": f"“{topic}” was not on the pin board."}
    _save_topics(store, kept)
    items = [i for i in list_items(store) if str(i.get("topic") or "").lower() != topic.lower()]
    try:
        store.set_kv(KV_ITEMS, items)
    except Exception:
        pass
    return {"ok": True, "topics": kept, "message": f"Unpinned “{topic}”."}


def list_items(store: Any | None) -> list[dict[str, Any]]:
    if store is None:
        return []
    try:
        rows = store.get_kv(KV_ITEMS, []) or []
    except Exception:
        return []
    return [dict(r) for r in rows if isinstance(r, dict)]


def _store_item(store: Any, item: dict[str, Any]) -> None:
    items = [i for i in list_items(store) if str(i.get("topic") or "").lower() != str(item.get("topic") or "").lower()]
    items.append(item)
    store.set_kv(KV_ITEMS, items[-MAX_TOPICS * 2 :])


def _summarise(topic: str, result: dict[str, Any]) -> dict[str, Any]:
    facts = [str(f).strip() for f in (result.get("facts") or []) if str(f).strip()]
    facts = [f.replace("\n", " ")[:240] for f in facts[:3]]
    if result.get("ok") and facts:
        text = " ".join(facts)[:400]
        ok = True
        reason = ""
    else:
        reason = str(result.get("reason") or "offline")
        text = f"No fresh digest for “{topic}” ({reason})."
        ok = False
    return {
        "topic": topic,
        "ok": ok,
        "text": text,
        "url": result.get("url") or "",
        "reason": reason,
        "at": time.time(),
        "day": time.strftime("%Y-%m-%d", time.localtime()),
    }


def _hunt(topic: str, *, autonomous: bool, store: Any, app: Any | None,
          search_fn=None, fetch_fn=None, digest_fn=None, now: float | None = None) -> dict[str, Any]:
    import vex_forage
    return vex_forage.hunt(
        topic, autonomous=autonomous, store=store, app=app, now=now,
        search_fn=search_fn, fetch_fn=fetch_fn, digest_fn=digest_fn,
    )


def refresh(store: Any, app: Any | None = None, *, autonomous: bool = False,
            search_fn=None, fetch_fn=None, digest_fn=None, now: float | None = None) -> dict[str, Any]:
    """Pull one concise digest per pinned topic. Daily path is quiet-hours gated via forage."""
    topics = list_topics(store)
    if not topics:
        return {"ok": False, "reason": "no topics", "items": [],
                "message": "Pin a topic first — say “Vex, pin topic jumping spiders”."}
    items = []
    for topic in topics:
        try:
            result = _hunt(
                topic, autonomous=autonomous, store=store, app=app, now=now,
                search_fn=search_fn, fetch_fn=fetch_fn, digest_fn=digest_fn,
            )
        except Exception as exc:
            result = {"ok": False, "reason": type(exc).__name__, "facts": []}
        item = _summarise(topic, result or {})
        _store_item(store, item)
        items.append(item)
    day = time.strftime("%Y-%m-%d", time.localtime(now if now is not None else time.time()))
    try:
        store.set_kv(KV_LAST_DAY, day)
    except Exception:
        pass
    ok = any(i.get("ok") for i in items)
    return {
        "ok": ok or bool(items),
        "items": items,
        "topics": topics,
        "message": _card_text(topics, items),
    }


def maybe_daily(store: Any | None, app: Any | None = None, *, now: float | None = None,
                search_fn=None, fetch_fn=None, digest_fn=None) -> dict[str, Any] | None:
    """Once per local day, only if topics are pinned. Quiet; never pops up."""
    if store is None:
        return None
    topics = list_topics(store)
    if not topics:
        return None
    ts = time.time() if now is None else float(now)
    day = time.strftime("%Y-%m-%d", time.localtime(ts))
    try:
        last = str(store.get_kv(KV_LAST_DAY, "") or "")
    except Exception:
        last = ""
    if last == day:
        return None
    return refresh(
        store, app, autonomous=True, now=ts,
        search_fn=search_fn, fetch_fn=fetch_fn, digest_fn=digest_fn,
    )


def _card_text(topics: list[str], items: list[dict[str, Any]]) -> str:
    if not topics:
        return "No topics pinned. Pin up to three with “Vex, pin topic …”."
    if not items:
        return "Pinned: " + ", ".join(topics) + ". Digest will land quietly once a day."
    lines = []
    for item in items:
        topic = item.get("topic") or "topic"
        text = (item.get("text") or "").strip()
        lines.append(f"{topic}: {text}" if text else str(topic))
    return "\n".join(lines)[:600]


def payload(store: Any | None, *, nonce: str = "") -> dict[str, Any]:
    topics = list_topics(store)
    items = list_items(store)
    return {
        "ok": True,
        "topics": topics,
        "items": items,
        "text": _card_text(topics, items),
        "nonce": nonce,
        "max": MAX_TOPICS,
    }
