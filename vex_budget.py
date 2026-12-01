"""Shared Groq brain budget: priorities, 429 backoff, and a persisted retry queue.

All cloud brain callers must acquire a slot here before posting. User chat
outranks approved-idea drafting, which outranks background work (dreams,
extract, deep-dream). While backing off, background callers are skipped.

Batch 31 generalizes the draft queue to any rate-limited brain/cloud/API
call (Groq, Ollama cloud, Stripe reads, budget exhaustion). Chat/brain
falls back immediately to the local model; only side-effect-free jobs
are auto-retried. Caps in this module are unchanged.
"""
from __future__ import annotations

import json
import os
import random
import threading
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable

PRIORITY_CHAT = 0
PRIORITY_DRAFT = 1
PRIORITY_BACKGROUND = 2

KIND_PRIORITY = {
    "chat": PRIORITY_CHAT,
    "brain_call": PRIORITY_CHAT,
    "implement": PRIORITY_DRAFT,
    "draft": PRIORITY_DRAFT,
    "dream": PRIORITY_BACKGROUND,
    "dream_call": PRIORITY_BACKGROUND,
    "deep_dream": PRIORITY_BACKGROUND,
    "extract": PRIORITY_BACKGROUND,
    "sales_draft": PRIORITY_BACKGROUND,
}

# Stay well under typical free-tier RPM; 429s also set a cooldown.
MAX_CALLS_PER_MINUTE = 20
MIN_INTERVAL = 1.6
MAX_RETRY_AFTER = 180.0
CHAT_WAIT_CAP = 20.0
MAX_DRAFT_ATTEMPTS = 5
MAX_TASK_ATTEMPTS = MAX_DRAFT_ATTEMPTS
MAX_QUEUE_SIZE = 20
BACKOFF_BASE = 5.0
BACKOFF_CAP = 180.0

# Auto-retry only these kinds. Chat is answered locally; Stripe POSTs are never
# replayed (creating a payment link is a side effect).
EXECUTABLE_KINDS = frozenset({"draft", "implement"})
SIDE_EFFECT_KINDS = frozenset({
    "sales_post", "stripe_post", "payment_link", "chat", "extract",
})

_lock = threading.RLock()
_last_call = 0.0
_blocked_until = 0.0
_backoff_steps = 0
_recent: list[float] = []
_last_retry_after: float | None = None
_last_status: int | None = None
_notify: Callable[[str], None] | None = None
_pumping = False
_QUEUE_OVERRIDE: Path | None = None
_provider_until: dict[str, float] = {}


def _queue_path() -> Path:
    if _QUEUE_OVERRIDE is not None:
        return Path(_QUEUE_OVERRIDE)
    try:
        import state as st
        return st.save_dir() / "draft_queue.json"
    except Exception:
        root = Path(os.environ.get("LOCALAPPDATA") or "/tmp") / "Vex"
        root.mkdir(parents=True, exist_ok=True)
        return root / "draft_queue.json"


def parse_retry_after(raw: Any, *, now: float | None = None) -> float:
    """Seconds to wait from a Retry-After header (delta or HTTP-date). 0 if absent."""
    if raw is None or raw == "":
        return 0.0
    text = str(raw).strip()
    try:
        return max(0.0, min(MAX_RETRY_AFTER, float(text)))
    except (TypeError, ValueError):
        pass
    try:
        dt = parsedate_to_datetime(text)
        base = time.time() if now is None else now
        return max(0.0, min(MAX_RETRY_AFTER, dt.timestamp() - base))
    except Exception:
        return 0.0


def next_backoff(step: int) -> float:
    """Exponential backoff with jitter. step is 1-based."""
    exp = BACKOFF_BASE * (2 ** max(0, int(step) - 1))
    wait = min(BACKOFF_CAP, exp)
    jitter = random.uniform(0.0, max(0.25, wait * 0.2))
    return min(BACKOFF_CAP, wait + jitter)


def blocked_until() -> float:
    with _lock:
        return float(_blocked_until)


def is_blocked(now: float | None = None) -> bool:
    t = time.time() if now is None else now
    with _lock:
        return t < float(_blocked_until)


def last_retry_after() -> float | None:
    with _lock:
        return _last_retry_after


def register_notifier(fn: Callable[[str], None] | None) -> None:
    global _notify
    _notify = fn


def notify(text: str) -> None:
    fn = _notify
    if not fn or not text:
        return
    try:
        fn(text)
    except Exception:
        pass


def _prune_recent(now: float) -> None:
    global _recent
    cutoff = now - 60.0
    _recent = [t for t in _recent if t >= cutoff]


def acquire(kind: str = "brain_call", *, now: float | None = None,
            wait: bool = False) -> dict[str, Any]:
    """Reserve a brain-call slot. Background is skipped while backing off."""
    global _last_call
    t = time.time() if now is None else now
    priority = KIND_PRIORITY.get(kind, PRIORITY_BACKGROUND)
    with _lock:
        _prune_recent(t)
        until = float(_blocked_until)
        remaining = max(0.0, until - t)
        if remaining > 0 and priority >= PRIORITY_BACKGROUND:
            return {"ok": False, "skipped": True, "wait_s": remaining,
                    "reason": "backoff"}
        if remaining > 0 and priority == PRIORITY_DRAFT:
            return {"ok": False, "skipped": True, "wait_s": remaining,
                    "reason": "backoff", "queue": True}
        if remaining > 0 and priority == PRIORITY_CHAT:
            if not wait or remaining > CHAT_WAIT_CAP:
                return {"ok": False, "skipped": True, "wait_s": remaining,
                        "reason": "backoff"}
            # fall through after release? we'll sleep below
        if len(_recent) >= MAX_CALLS_PER_MINUTE and priority >= PRIORITY_BACKGROUND:
            return {"ok": False, "skipped": True, "wait_s": 60.0,
                    "reason": "rpm"}
        gap = MIN_INTERVAL - (t - _last_call)
        sleep_for = 0.0
        if remaining > 0 and priority == PRIORITY_CHAT and wait:
            sleep_for = remaining
        elif gap > 0:
            sleep_for = max(sleep_for, gap)
    if sleep_for > 0:
        time.sleep(min(CHAT_WAIT_CAP, sleep_for))
        t = time.time()
        if is_blocked(t) and priority > PRIORITY_CHAT:
            return {"ok": False, "skipped": True, "wait_s": blocked_until() - t,
                    "reason": "backoff", "queue": priority == PRIORITY_DRAFT}
    with _lock:
        _last_call = time.time()
        _recent.append(_last_call)
        return {"ok": True, "skipped": False, "wait_s": 0.0}


def note_result(status: int | None = None, retry_after: Any = None,
                *, now: float | None = None, ok: bool = True,
                text: str = "", reason: str = "") -> dict[str, Any]:
    """Record a completed call. On 429 or other rate-limit wording, start/extend the shared cooldown."""
    global _blocked_until, _backoff_steps, _last_retry_after, _last_status
    t = time.time() if now is None else now
    limited = (not ok or status == 429) and is_rate_limit(status=status, text=text, reason=reason)
    with _lock:
        _last_status = status
        if limited:
            header = parse_retry_after(retry_after, now=t)
            _last_retry_after = header if header > 0 else None
            _backoff_steps += 1
            wait = header if header > 0 else next_backoff(_backoff_steps)
            wait = max(1.0, min(MAX_RETRY_AFTER, wait))
            _blocked_until = max(_blocked_until, t + wait)
            return {"blocked_until": _blocked_until, "wait_s": wait,
                    "retry_after": header or None, "step": _backoff_steps}
        if ok and (status is None or int(status) < 400):
            _backoff_steps = 0
            _last_retry_after = None
        return {"blocked_until": _blocked_until, "wait_s": max(0.0, _blocked_until - t)}


def reset(*, for_tests: bool = False) -> None:
    """Clear in-memory budget state. Test helper; also safe after a long pause."""
    global _last_call, _blocked_until, _backoff_steps, _recent
    global _last_retry_after, _last_status, _pumping
    with _lock:
        _last_call = 0.0
        _blocked_until = 0.0
        _backoff_steps = 0
        _recent = []
        _last_retry_after = None
        _last_status = None
        _pumping = False
        _provider_until.clear()
        if for_tests and _QUEUE_OVERRIDE is not None:
            try:
                path = Path(_QUEUE_OVERRIDE)
                if path.exists():
                    path.unlink()
            except OSError:
                pass


def _load_queue() -> list[dict[str, Any]]:
    path = _queue_path()
    try:
        if not path.exists():
            return []
        raw = json.loads(path.read_text(encoding="utf-8"))
        rows = raw.get("items") if isinstance(raw, dict) else raw
        if not isinstance(rows, list):
            return []
        out = []
        for row in rows:
            item = _normalize_item(row)
            if item:
                out.append(item)
        return out
    except Exception:
        return []


def _save_queue(rows: list[dict[str, Any]]) -> None:
    path = _queue_path()
    payload = {"items": rows[-int(MAX_QUEUE_SIZE):], "updated_at": time.time()}
    tmp = path.with_suffix(".json.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=0), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def queue_draft(idea_id: str, *, title: str = "", reason: str = "",
                attempts: int | None = None) -> dict[str, Any]:
    """Remember an approved idea to redraft when the budget clears."""
    iid = str(idea_id or "").strip()
    if not iid:
        return {"ok": False, "reason": "no id"}
    result = queue_task(
        "draft",
        iid,
        title=title,
        reason=reason,
        attempts=attempts,
        executable=True,
        idea_id=iid,
    )
    return result


def queued_drafts() -> list[dict[str, Any]]:
    with _lock:
        return [r for r in _load_queue()
                if r.get("kind") in EXECUTABLE_KINDS or r.get("idea_id")]


def drop_draft(idea_id: str) -> None:
    iid = str(idea_id or "").strip()
    with _lock:
        rows = [r for r in _load_queue() if str(r.get("idea_id")) != iid]
        _save_queue(rows)


def format_user_error(reason: str = "", *, queued: bool = False) -> str:
    """One concise human line. Never repeats the same clause."""
    raw = " ".join((reason or "").split())
    # Collapse accidental duplication: "foo.foo." or "foofoo"
    if raw and len(raw) >= 16:
        half = len(raw) // 2
        if raw[:half] == raw[half:]:
            raw = raw[:half].rstrip(" .")
        elif raw.endswith(raw[: min(80, half)]):
            # prefix + repeated tail: keep until first repeat of a known clause
            marker = "the brain did not answer"
            i = raw.find(marker)
            j = raw.find(marker, i + 1) if i >= 0 else -1
            if j > i:
                raw = raw[:j].rstrip(" .")
    low = raw.lower()
    rate = (
        queued or "429" in low or "rate limit" in low or "rate-limit" in low
        or low.endswith("rate_limited") or "rate_limited" in low
    )
    if rate:
        return (
            "The cloud brain is rate-limited. I'll retry drafting that approved "
            "idea automatically — I already have the details."
        )
    if raw:
        # One short clause; drop stacked OSError wrappers.
        return "I couldn't draft a safe implementation of that approved idea."
    return "I couldn't draft a safe implementation of that approved idea."


def format_draft_outcome(ok: bool, *, idea_id: str = "", child_id: str = "",
                         gave_up: bool = False) -> str:
    if ok and child_id:
        return (
            f"I filed grounded code proposal #{child_id} for idea #{idea_id} "
            "— it is not applied yet."
        )
    if gave_up:
        return (
            "I couldn't draft the approved idea after several rate-limit retries. "
            "The idea details are still on file; try again in a little while."
        )
    return format_user_error("rate_limited", queued=True)


def pump_drafts(store: Any = None, *, now: float | None = None,
                implementer: Any | None = None,
                root: Any = None) -> dict[str, Any]:
    """Retry one queued approved-idea draft if the budget is clear."""
    global _pumping
    t = time.time() if now is None else now
    if is_blocked(t):
        return {"ok": True, "ran": False, "reason": "backoff"}
    with _lock:
        if _pumping:
            return {"ok": True, "ran": False, "reason": "busy"}
        rows = [r for r in _load_queue()
                if r.get("kind") in EXECUTABLE_KINDS or r.get("idea_id")]
        if not rows:
            return {"ok": True, "ran": False, "reason": "empty"}
        job = rows[0]
        _pumping = True
    try:
        import vex_proposals
        iid = str(job.get("idea_id") or "")
        attempts = int(job.get("attempts") or 0)
        if attempts >= MAX_DRAFT_ATTEMPTS:
            drop_draft(iid)
            if not job.get("notified"):
                notify(format_draft_outcome(False, idea_id=iid, gave_up=True))
            return {"ok": False, "ran": True, "gave_up": True, "idea_id": iid}
        r = vex_proposals.redraft_implementation(
            iid, actor="operator", store=store, implementer=implementer,
            root=root,
        )
        if r.get("ok"):
            drop_draft(iid)
            child = (r.get("code_proposal") or {}).get("id") or ""
            notify(r.get("message") or format_draft_outcome(True, idea_id=iid, child_id=str(child)))
            return {"ok": True, "ran": True, "idea_id": iid, "child_id": child}
        if r.get("queued") or "429" in str(r.get("reason") or "") or r.get("reason") == "rate_limited":
            queue_draft(iid, title=str(job.get("title") or ""),
                        reason=str(r.get("reason") or "rate_limited"),
                        attempts=attempts + 1)
            return {"ok": False, "ran": True, "queued": True, "idea_id": iid}
        # Permanent failure (not a rate limit): drop and say so once.
        drop_draft(iid)
        notify(r.get("message") or format_user_error(str(r.get("reason") or "")))
        return {"ok": False, "ran": True, "idea_id": iid, "reason": r.get("reason")}
    except Exception as exc:
        return {"ok": False, "ran": True, "reason": type(exc).__name__}
    finally:
        with _lock:
            _pumping = False

# ---- Batch 31: general rate-limit queue -------------------------------------

_RATE_PHRASES = (
    "rate limit", "rate-limit", "ratelimit", "too many requests",
    "quota exceeded", "quota exhausted", "resource_exhausted",
    "resource exhausted", "tokens per minute", "tpm exceeded",
    "rpm exceeded", "budget exhausted", "budget exceeded",
    "insufficient_quota", "insufficient quota",
    "exceeded your current quota", "exceeded your quota", "quota_exceeded",
    "budget is exhausted", "budget is exceeded",
)
_RATE_REASONS = frozenset({
    "backoff", "rpm", "rate_limited", "quota", "budget", "budget_exhausted",
})


def is_rate_limit(status: int | None = None, text: str = "",
                  reason: str = "") -> bool:
    """True for HTTP 429, quota/rate-limit wording, or a budget backoff reason.

    Local proposal-cap messages ("rate limit: already N pending proposals")
    are not provider rate limits and must not start a cloud cooldown.
    """
    try:
        if status is not None and int(status) == 429:
            return True
    except (TypeError, ValueError):
        pass
    why = str(reason or "").strip().lower()
    if why in _RATE_REASONS:
        return True
    low = " ".join((str(text or "") + " " + why).lower().split())
    if not low:
        return False
    if "pending" in low and "proposal" in low:
        return False
    return any(p in low for p in _RATE_PHRASES)


def format_retry_clock(ts: float, *, now: float | None = None) -> str:
    """Local 12-hour clock like '4:30 pm'."""
    lt = time.localtime(float(ts))
    hour = lt.tm_hour % 12 or 12
    suffix = "am" if lt.tm_hour < 12 else "pm"
    return f"{hour}:{lt.tm_min:02d} {suffix}"


def retry_at(now: float | None = None) -> float | None:
    """Soonest time cloud/API work should be retried, or None if clear."""
    t = time.time() if now is None else now
    times: list[float] = []
    with _lock:
        until = float(_blocked_until or 0.0)
        if until > t:
            times.append(until)
        for value in _provider_until.values():
            try:
                v = float(value or 0.0)
            except (TypeError, ValueError):
                continue
            if v > t:
                times.append(v)
        for row in _load_queue():
            try:
                nxt = float(row.get("next_at") or 0.0)
            except (TypeError, ValueError):
                continue
            if nxt > t:
                times.append(nxt)
    return min(times) if times else None


def status_line(now: float | None = None) -> str:
    """Plain operator-facing line, or empty when nothing is rate-limited."""
    t = time.time() if now is None else now
    when = retry_at(now=t)
    if when is None:
        return ""
    return f"Rate-limited, retrying at {format_retry_clock(when, now=t)}"


def _normalize_item(row: Any) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    idea = str(row.get("idea_id") or "").strip()
    key = str(row.get("key") or idea or "").strip()
    kind = str(row.get("kind") or ("draft" if idea else "")).strip() or "task"
    if not key:
        return None
    try:
        attempts = int(row.get("attempts") or 0)
    except (TypeError, ValueError):
        attempts = 0
    try:
        next_at = float(row.get("next_at") or 0.0)
    except (TypeError, ValueError):
        next_at = 0.0
    executable = bool(row.get("executable")) if "executable" in row else (kind in EXECUTABLE_KINDS)
    if kind in SIDE_EFFECT_KINDS:
        executable = False
    item = dict(row)
    item["key"] = key[:120]
    item["kind"] = kind[:40]
    item["idea_id"] = idea
    item["title"] = str(item.get("title") or "")[:80]
    item["reason"] = str(item.get("reason") or "")[:200]
    item["attempts"] = max(0, attempts)
    item["next_at"] = next_at
    item["executable"] = executable
    return item


def _item_matches(row: dict[str, Any], key: str, kind: str = "") -> bool:
    if str(row.get("key") or "") == key or str(row.get("idea_id") or "") == key:
        if not kind or str(row.get("kind") or "") == kind or (
            kind in EXECUTABLE_KINDS and str(row.get("kind") or "") in EXECUTABLE_KINDS
        ):
            return True
    return False


def queue_task(kind: str, key: str, *, title: str = "", reason: str = "",
               attempts: int | None = None, next_at: float | None = None,
               executable: bool | None = None, idea_id: str = "",
               source: str = "", now: float | None = None) -> dict[str, Any]:
    """Persist a rate-limited job. Dedupes by key. Never queues side-effect retries as executable."""
    kind = str(kind or "task").strip()[:40] or "task"
    key = str(key or "").strip()[:120]
    if not key:
        return {"ok": False, "reason": "no key"}
    t = time.time() if now is None else now
    can_run = bool(executable) if executable is not None else (kind in EXECUTABLE_KINDS)
    if kind in SIDE_EFFECT_KINDS:
        can_run = False
    with _lock:
        rows = _load_queue()
        existing = next((r for r in rows if _item_matches(r, key, kind)), None)
        until = float(next_at) if next_at is not None else float(_blocked_until or 0.0)
        if until <= t:
            # Honour current provider/budget cooldown when the caller didn't set next_at.
            soon = retry_at(now=t)
            until = soon if soon is not None else (t + next_backoff(max(1, int((existing or {}).get("attempts") or 1))))
        if existing:
            if attempts is not None:
                existing["attempts"] = max(int(existing.get("attempts") or 0), int(attempts))
            else:
                existing["attempts"] = int(existing.get("attempts") or 0)
            existing["reason"] = (reason or existing.get("reason") or "")[:200]
            existing["title"] = title or existing.get("title") or ""
            existing["updated_at"] = t
            existing["next_at"] = max(float(existing.get("next_at") or 0.0), until)
            existing["kind"] = kind or existing.get("kind")
            existing["key"] = key
            existing["executable"] = can_run
            if idea_id:
                existing["idea_id"] = idea_id
            if source:
                existing["source"] = source[:40]
            row = existing
        else:
            if len(rows) >= MAX_QUEUE_SIZE:
                # Prefer dropping the oldest non-executable marker; never exceed the cap.
                drop_i = next((i for i, r in enumerate(rows) if not r.get("executable")), None)
                if drop_i is None and not can_run:
                    return {"ok": False, "reason": "queue_full", "queued": False}
                if drop_i is None:
                    drop_i = 0
                rows.pop(drop_i)
            row = {
                "key": key,
                "kind": kind,
                "idea_id": (idea_id or (key if kind in EXECUTABLE_KINDS else ""))[:120],
                "title": (title or "")[:80],
                "reason": (reason or "")[:200],
                "attempts": int(attempts if attempts is not None else 1),
                "created_at": t,
                "updated_at": t,
                "next_at": until,
                "executable": can_run,
                "source": (source or "")[:40],
                "notified": False,
            }
            rows.append(row)
        _save_queue(rows)
    return {"ok": True, "item": row, "queued": True, "executable": can_run}


def queued_tasks() -> list[dict[str, Any]]:
    with _lock:
        return list(_load_queue())


def clear_queue() -> int:
    """Drop pending retries. Does not deny or delete proposals themselves."""
    with _lock:
        n = len(_load_queue())
        _save_queue([])
        return n


def drop_task(key: str) -> None:
    kid = str(key or "").strip()
    if not kid:
        return
    with _lock:
        rows = [r for r in _load_queue() if not _item_matches(r, kid)]
        _save_queue(rows)


def record_limit(source: str, *, status: int | None = None, retry_after: Any = None,
                 text: str = "", reason: str = "", kind: str = "", key: str = "",
                 title: str = "", now: float | None = None,
                 executable: bool | None = None) -> dict[str, Any]:
    """Record a provider rate limit, queue a visible job, and set cooldown when it is Groq."""
    t = time.time() if now is None else now
    src = str(source or "api").strip()[:40] or "api"
    info: dict[str, Any] = {}
    groqish = src in {"groq", "brain", "chat", "draft", "implement", "dream", "extract", "deep_dream"}
    if groqish or src == "budget":
        # Don't stack another backoff step if the budget already recorded this 429.
        if is_blocked(t):
            wait = max(0.0, float(blocked_until()) - t)
            info = {"wait_s": wait, "blocked_until": blocked_until()}
        else:
            info = note_result(status if status is not None else 429, retry_after,
                               now=t, ok=False, text=text, reason=reason or "rate_limited")
            wait = float(info.get("wait_s") or 0.0)
    else:
        header = parse_retry_after(retry_after, now=t)
        wait = header if header > 0 else next_backoff(1)
        wait = max(1.0, min(MAX_RETRY_AFTER, wait))
        with _lock:
            _provider_until[src] = max(float(_provider_until.get(src) or 0.0), t + wait)
        info = {"wait_s": wait, "blocked_until": t + wait, "retry_after": header or None}
    job_kind = kind or src
    job_key = key or (f"{src}:{job_kind}")
    can_run = executable if executable is not None else (job_kind in EXECUTABLE_KINDS)
    queued = queue_task(
        job_kind,
        job_key,
        title=title or job_kind,
        reason=reason or "rate_limited",
        next_at=t + wait,
        executable=can_run,
        idea_id=job_key if job_kind in EXECUTABLE_KINDS else "",
        source=src,
        now=t,
    )
    info.update(queued)
    info["status_line"] = status_line(now=t)
    return info


def pump_queue(store: Any = None, *, now: float | None = None,
               implementer: Any | None = None,
               root: Any = None) -> dict[str, Any]:
    """Retry one due, executable job (drafts) if the budget is clear. Drop stale markers."""
    t = time.time() if now is None else now
    # Expire non-executable markers whose wait is over — they were status only.
    with _lock:
        rows = _load_queue()
        kept = []
        dropped = 0
        for row in rows:
            nxt = float(row.get("next_at") or 0.0)
            if (not row.get("executable")) and nxt and nxt <= t and not is_blocked(t):
                dropped += 1
                continue
            kept.append(row)
        if dropped:
            _save_queue(kept)
    if is_blocked(t):
        return {"ok": True, "ran": False, "reason": "backoff", "dropped": dropped,
                "status_line": status_line(now=t)}
    return pump_drafts(store, now=t, implementer=implementer, root=root)
