"""Batch 34: learned routines.

Vex logs which of HIS OWN Vex commands you run (command name + canonical
text, encrypted kv, capped). When the same allowlisted command happens at a
similar time on 3+ days, or the same 2-3 command sequence happens 3+ times,
Vex PROPOSES a routine. Proposals sit pending until you say
“approve routine N” (or tap APPROVE with the phone nonce). Nothing runs
unapproved. A routine can only chain existing allowlisted Vex commands
through vex_commands.respond — never shell, never code.
"""
from __future__ import annotations

import threading
import time
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any, Callable

KV_LOG = "routine_cmd_log"
KV_ROUTINES = "routines"
KV_LEARNING = "routine_learning"
KV_NEXT_ID = "routine_next_id"
LOG_CAP = 400
MIN_REPEATS = 3
TIME_WINDOW_MIN = 30
SEQ_GAP_S = 180
MAX_PENDING = 5

# Only harmless, existing commands may be chained. Canonical spoken text per command.
SAFE: dict[str, str] = {
    "zero_g": "Vex, zero g",
    "mood": "Vex, mood",
    "health": "Vex, health",
    "daily_card": "Vex, daily card",
    "money_pulse": "Vex, money pulse",
    "sales_status": "Vex, sales status",
    "refresh_digest": "Vex, refresh digest",
    "inbox_list": "Vex, inbox",
    "queue": "Vex, queue",
    "proposals": "Vex, proposals",
    "recall": "Vex, what do you remember",
    "patterns": "Vex, patterns",
    "show_dreams": "Vex, show dreams",
    "topics": "Vex, topics",
    "folder_status": "Vex, show folder",
    "briefing_now": "Vex, briefing now",
    "memory_status": "Vex, memory status",
    "laser": "Vex, laser",
}
# movement has two safe forms
SAFE_MOVEMENT = {"mesh monkeys": "Vex, mesh monkeys", "calm core": "Vex, calm core"}

_lock = threading.RLock()
_local = threading.local()


def learning_enabled(store: Any) -> bool:
    return bool(store.get_kv(KV_LEARNING, True)) if store is not None else False


def set_learning(store: Any, on: bool) -> str:
    store.set_kv(KV_LEARNING, bool(on))
    if not on:
        store.set_kv(KV_LOG, [])
        return "Learning off. I've cleared my usage log and won't watch your habits."
    return "Learning on. I'll notice repeats and only ever propose — you approve."


def canonical(name: str, arg: str = "") -> str:
    if name == "movement":
        return SAFE_MOVEMENT.get((arg or "").strip().lower(), "")
    if name == "zero_g":
        return "Vex, land" if (arg or "").strip().lower() == "land" else "Vex, zero g"
    return SAFE.get(name, "")


def in_routine() -> bool:
    return bool(getattr(_local, "running", False))


def log_command(store: Any, name: str, arg: str = "", *, now: float | None = None) -> bool:
    if store is None or in_routine() or not learning_enabled(store):
        return False
    text = canonical(name, arg)
    if not text:
        return False
    ts = time.time() if now is None else float(now)
    with _lock:
        rows = store.get_kv(KV_LOG, []) or []
        rows.append({"c": text, "t": ts})
        store.set_kv(KV_LOG, rows[-LOG_CAP:])
    return True


def _mins(ts: float) -> int:
    d = datetime.fromtimestamp(ts)
    return d.hour * 60 + d.minute


def detect(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pure: return candidate routines from a usage log."""
    out: list[dict[str, Any]] = []
    by_cmd: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        by_cmd[str(r.get("c"))].append(float(r.get("t") or 0))
    for cmd, times in by_cmd.items():
        # time-of-day clusters: distinct days within ±TIME_WINDOW_MIN of an anchor
        best: tuple[int, int] | None = None
        for anchor in times:
            am = _mins(anchor)
            days = {datetime.fromtimestamp(t).date() for t in times
                    if min(abs(_mins(t) - am), 1440 - abs(_mins(t) - am)) <= TIME_WINDOW_MIN}
            if len(days) >= MIN_REPEATS and (best is None or len(days) > best[1]):
                ms = sorted(_mins(t) for t in times
                            if min(abs(_mins(t) - am), 1440 - abs(_mins(t) - am)) <= TIME_WINDOW_MIN)
                best = (ms[len(ms) // 2], len(days))
        if best:
            at = f"{best[0] // 60:02d}:{(best[0] % 60) // 5 * 5:02d}"
            out.append({"kind": "time", "steps": [cmd], "at": at, "evidence": best[1]})
    # sequences of 2-3 commands, each within SEQ_GAP_S of the previous
    seqs: Counter = Counter()
    srt = sorted(rows, key=lambda r: float(r.get("t") or 0))
    for i in range(len(srt)):
        for n in (2, 3):
            win = srt[i:i + n]
            if len(win) < n:
                continue
            if any(float(win[j + 1]["t"]) - float(win[j]["t"]) > SEQ_GAP_S for j in range(n - 1)):
                continue
            steps = tuple(str(w["c"]) for w in win)
            if len(set(steps)) < n:
                continue
            seqs[steps] += 1
    for steps, cnt in seqs.items():
        if cnt >= MIN_REPEATS:
            out.append({"kind": "sequence", "steps": list(steps), "at": "", "evidence": cnt})
    # prefer longer sequences: drop 2-seqs fully contained in a qualifying 3-seq
    threes = [tuple(c["steps"]) for c in out if c["kind"] == "sequence" and len(c["steps"]) == 3]
    out = [c for c in out if not (c["kind"] == "sequence" and len(c["steps"]) == 2
                                  and any(tuple(c["steps"]) in (t[:2], t[1:]) for t in threes))]
    return out


def _sig(c: dict[str, Any]) -> str:
    return c["kind"] + "|" + (c.get("at") or "")[:2] + "|" + ">".join(c["steps"])


def list_routines(store: Any, status: str = "") -> list[dict[str, Any]]:
    rows = store.get_kv(KV_ROUTINES, []) if store is not None else []
    rows = rows if isinstance(rows, list) else []
    return [r for r in rows if not status or r.get("status") == status]


def _save(store: Any, rows: list[dict[str, Any]]) -> None:
    store.set_kv(KV_ROUTINES, rows[-60:])


def propose_from_log(store: Any, *, now: float | None = None) -> list[dict[str, Any]]:
    """Detect and file new pending routine proposals. Never activates anything."""
    if store is None or not learning_enabled(store):
        return []
    with _lock:
        rows = list_routines(store)
        known = {r.get("sig") for r in rows}
        pending = sum(1 for r in rows if r.get("status") == "pending")
        new = []
        for c in detect(store.get_kv(KV_LOG, []) or []):
            sig = _sig(c)
            if sig in known or pending >= MAX_PENDING:
                continue
            nid = int(store.get_kv(KV_NEXT_ID, 1) or 1)
            store.set_kv(KV_NEXT_ID, nid + 1)
            item = dict(c, id=nid, sig=sig, status="pending",
                        created=time.time() if now is None else float(now), last_run="")
            rows.append(item)
            known.add(sig)
            pending += 1
            new.append(item)
        if new:
            _save(store, rows)
    return new


def describe(r: dict[str, Any]) -> str:
    steps = " → ".join(s.replace("Vex, ", "") for s in r.get("steps") or [])
    when = f"daily at {r['at']}" if r.get("kind") == "time" else "on “run routine %s”" % r.get("id")
    return f"#{r.get('id')} [{r.get('status')}] {steps} ({when}; seen {r.get('evidence')}×)"


def summary(store: Any) -> str:
    rows = [r for r in list_routines(store) if r.get("status") in ("pending", "active")]
    head = "Learning is ON." if learning_enabled(store) else "Learning is OFF."
    if not rows:
        return head + " No routines yet. Use a Vex command at the same time three days running and I'll propose one."
    return head + "\n" + "\n".join("• " + describe(r) for r in rows[-10:]) + \
        "\nSay “approve routine N” or “drop routine N”. Nothing runs until you approve."


def _find(rows: list[dict[str, Any]], rid: Any) -> dict[str, Any] | None:
    try:
        rid = int(str(rid).strip().lstrip("#"))
    except (TypeError, ValueError):
        return None
    for r in rows:
        if int(r.get("id") or 0) == rid:
            return r
    return None


def approve(store: Any, rid: Any, *, actor: str) -> dict[str, Any]:
    if (actor or "").lower() in {"vex", "self", "pet", "assistant", "model", "routine"}:
        return {"ok": False, "message": "Vex cannot approve his own routine."}
    with _lock:
        rows = list_routines(store)
        r = _find(rows, rid)
        if not r or r.get("status") != "pending":
            return {"ok": False, "message": f"No pending routine #{rid}."}
        if not all(_safe_step(s) for s in r.get("steps") or []):
            r["status"] = "dropped"
            _save(store, rows)
            return {"ok": False, "message": "That routine has a step I won't chain, so I dropped it."}
        r["status"] = "active"
        r["approved_at"] = time.time()
        _save(store, rows)
    return {"ok": True, "message": "Approved. " + describe(r)}


def drop(store: Any, rid: Any) -> dict[str, Any]:
    with _lock:
        rows = list_routines(store)
        r = _find(rows, rid)
        if not r or r.get("status") == "dropped":
            return {"ok": False, "message": f"No routine #{rid} to drop."}
        r["status"] = "dropped"
        _save(store, rows)
    return {"ok": True, "message": f"Dropped routine #{r.get('id')}. I won't propose it again."}


def _safe_step(text: str) -> bool:
    try:
        import vex_commands
        cmd = vex_commands.parse(text)
    except Exception:
        return False
    if not cmd:
        return False
    return bool(canonical(cmd.get("name") or "", cmd.get("arg") or "")) and \
        canonical(cmd["name"], cmd.get("arg") or "") == text


def run(app: Any, rid: Any, *, respond: Callable[[Any, str], Any] | None = None,
        status: str = "active") -> dict[str, Any]:
    """Run an ACTIVE routine's steps through vex_commands.respond only."""
    store = getattr(app, "memory_store", None)
    r = _find(list_routines(store), rid)
    if not r or r.get("status") != status:
        return {"ok": False, "message": f"Routine #{rid} isn't approved. Say “approve routine {rid}” first."}
    if respond is None:
        import vex_commands
        respond = vex_commands.respond
    replies = []
    _local.running = True
    try:
        for step in r.get("steps") or []:
            if not _safe_step(step):
                replies.append(f"(skipped {step})")
                continue
            out = respond(app, step) or {}
            replies.append(str(out.get("text") or "")[:160])
    finally:
        _local.running = False
    with _lock:
        rows = list_routines(store)
        rr = _find(rows, rid)
        if rr:
            rr["last_run"] = datetime.now().date().isoformat()
            _save(store, rows)
    return {"ok": True, "message": f"Ran routine #{r.get('id')}: " + " | ".join(replies)}


def due_time_routines(store: Any, now: float | None = None) -> list[dict[str, Any]]:
    ts = time.time() if now is None else float(now)
    local = datetime.fromtimestamp(ts)
    today = local.date().isoformat()
    try:
        import vex_triggers
        if vex_triggers.in_quiet_hours(local):
            return []
    except Exception:
        pass
    out = []
    for r in list_routines(store, status="active"):
        if r.get("kind") != "time" or r.get("last_run") == today:
            continue
        try:
            h, m = (int(x) for x in str(r.get("at")).split(":"))
        except ValueError:
            continue
        delta = (local.hour * 60 + local.minute) - (h * 60 + m)
        if 0 <= delta <= 20:
            out.append(r)
    return out
