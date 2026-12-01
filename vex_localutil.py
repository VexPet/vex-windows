"""Batch 36: local-first utilities and a short response cache.

Reminders, timers, to-dos, arithmetic and unit conversions are handled on
the laptop before any network or LLM call. The cache remembers recent
identical chat replies for a few minutes (never secrets, never logged).
"""
from __future__ import annotations

import json
import math
import re
import threading
import time
from decimal import Decimal, ROUND_HALF_UP, localcontext
from pathlib import Path
from typing import Any, Callable

MAX_EXPR = 200
MAX_DEPTH = 40
CACHE_TTL_S = 10 * 60
CACHE_CAP = 32
TODO_FILE = "todos.json"
TODO_CAP = 80

_cache_lock = threading.Lock()
_cache: dict[str, dict[str, Any]] = {}
# insertion order for eviction
_cache_order: list[str] = []

_STOP_WORDS = re.compile(
    r"^(?:calc(?:ulate)?|compute|what(?:'s| is)|whats|how much is|work out)\s+",
    re.I,
)
_WORD_OPS = (
    (re.compile(r"\bsquare root of\b", re.I), "sqrt "),
    (re.compile(r"\bmultiplied by\b|\btimes\b", re.I), "*"),
    (re.compile(r"\bdivided by\b|\bover\b", re.I), "/"),
    (re.compile(r"\bplus\b", re.I), "+"),
    (re.compile(r"\bminus\b|\btake away\b", re.I), "-"),
    (re.compile(r"\bpercent\b|\bper cent\b", re.I), "%"),
    (re.compile(r"\bsquared\b", re.I), "^2"),
    (re.compile(r"\bcubed\b", re.I), "^3"),
    (re.compile(r"\bto the power of\b", re.I), "^"),
)


class CalcError(ValueError):
    pass


def normalise_math(raw: str) -> str:
    s = (raw or "").lower().strip().rstrip("= ?.").strip()
    s = _STOP_WORDS.sub("", s)
    s = re.sub(r"(\d),(\d{3})", r"\1\2", s)
    s = re.sub(r"(\d),(\d{3})", r"\1\2", s)
    s = s.replace("×", "*").replace("÷", "/").replace("−", "-").replace("$", "")
    for pat, rep in _WORD_OPS:
        s = pat.sub(rep, s)
    s = re.sub(r"(\d)\s*x\s*(\d)", r"\1*\2", s)
    s = re.sub(r"(\d)\s*x\s*(\d)", r"\1*\2", s)
    return re.sub(r"\s+", " ", s).strip()


def looks_like_math(raw: str) -> bool:
    s = normalise_math(raw)
    if not s or len(s) > MAX_EXPR:
        return False
    if not re.fullmatch(r"[\d\s.+\-*/^%()√sqrt]+", s):
        return False
    return any(c.isdigit() for c in s) and (any(c in s for c in "+-*/^%√") or "sqrt" in s)


class _P:
    def __init__(self, s: str) -> None:
        self.s = s
        self.i = 0
        self.depth = 0

    def peek(self) -> str | None:
        while self.i < len(self.s) and self.s[self.i] == " ":
            self.i += 1
        return self.s[self.i] if self.i < len(self.s) else None

    def eat(self, c: str) -> bool:
        if self.peek() == c:
            self.i += 1
            return True
        return False

    def expr(self) -> tuple[float, bool]:
        v, _ = self.term()
        while True:
            c = self.peek()
            if c in ("+", "-"):
                self.i += 1
                r, pct = self.term()
                if pct:
                    v = v * (1 + r) if c == "+" else v * (1 - r)
                else:
                    v = v + r if c == "+" else v - r
            else:
                return v, False

    def term(self) -> tuple[float, bool]:
        v, pct = self.power()
        while True:
            c = self.peek()
            if c in ("*", "/"):
                self.i += 1
                r, _ = self.power()
                if c == "/" and r == 0.0:
                    raise CalcError("Can't divide by zero. Even I know that.")
                v = v * r if c == "*" else v / r
                pct = False
            else:
                return v, pct

    def power(self) -> tuple[float, bool]:
        b, pct = self.unary()
        if self.eat("^"):
            e, _ = self.power()
            if abs(e) > 1000:
                raise CalcError("That exponent is too big.")
            return b ** e, False
        return b, pct

    def unary(self) -> tuple[float, bool]:
        if self.eat("-"):
            v, p = self.unary()
            return -v, p
        if self.eat("+"):
            return self.unary()
        return self.postfix()

    def postfix(self) -> tuple[float, bool]:
        v = self.primary()
        if self.eat("%"):
            return v / 100.0, True
        return v, False

    def primary(self) -> float:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise CalcError("Too many brackets.")
        try:
            c = self.peek()
            if c is None:
                raise CalcError("That sum ended early.")
            if c == "(":
                self.i += 1
                v, _ = self.expr()
                if not self.eat(")"):
                    raise CalcError("Missing a closing bracket.")
                return v
            if c == "√":
                self.i += 1
                v = self.primary()
                if v < 0:
                    raise CalcError("No square roots of negatives here.")
                return math.sqrt(v)
            if self.s.startswith("sqrt", self.i):
                self.i += 4
                v = self.primary()
                if v < 0:
                    raise CalcError("No square roots of negatives here.")
                return math.sqrt(v)
            start = self.i
            while self.i < len(self.s) and (self.s[self.i].isdigit() or self.s[self.i] == "."):
                self.i += 1
            if start == self.i:
                raise CalcError(f"I don't understand '{self.s[start:start+10]}'.")
            try:
                return float(self.s[start:self.i])
            except ValueError as exc:
                raise CalcError("Bad number.") from exc
        finally:
            self.depth -= 1


def eval_math(raw: str) -> float:
    s0 = normalise_math(raw)
    if len(s0) > MAX_EXPR:
        raise CalcError("That's too long for me.")
    m = re.fullmatch(r"(-?[\d.]+)\s*%\s*of\s+(-?[\d.]+)", s0)
    if m:
        return float(m.group(1)) / 100.0 * float(m.group(2))
    m = re.fullmatch(r"(-?[\d.]+)\s+(?:is\s+)?(?:what|how many)\s*%\s*of\s+(-?[\d.]+)", s0)
    if m:
        d = float(m.group(2))
        if d == 0.0:
            raise CalcError("Can't take a percent of zero.")
        return float(m.group(1)) / d * 100.0
    if not re.fullmatch(r"[\d\s.+\-*/^%()√sqrt]+", s0):
        raise CalcError("I can only do numbers and + - × ÷ ^ % ( ).")
    p = _P(s0)
    v, _ = p.expr()
    if p.peek() is not None:
        raise CalcError(f"I got lost at '{s0[p.i:p.i+10]}'.")
    if math.isnan(v) or math.isinf(v):
        raise CalcError("That number is too big for my tentacles.")
    return v


def fmt_number(v: float) -> str:
    if abs(v) >= 1e15 or (abs(v) < 1e-6 and v != 0.0):
        return f"{v:.6g}"
    # Avoid Decimal edge cases; 12 significant figures, no scientific notation.
    plain = f"{v:.12g}"
    if "e" in plain.lower():
        plain = f"{v:.10f}".rstrip("0").rstrip(".")
    if "." in plain:
        ip, frac = plain.split(".", 1)
        frac = frac.rstrip("0")
    else:
        ip, frac = plain, ""
    neg = ip.startswith("-")
    body = ip[1:] if neg else ip
    if len(body) > 4:
        grouped = ",".join(reversed([body[max(i-3, 0):i] for i in range(len(body), 0, -3)]))
    else:
        grouped = body
    return ("-" if neg else "") + grouped + (("." + frac) if frac else "")


# ---- units (SI factors; Australian tablespoon 20 ml, metric cup 250 ml) ----

class _U:
    __slots__ = ("dim", "f", "name")

    def __init__(self, dim: str, f: float, name: str) -> None:
        self.dim, self.f, self.name = dim, f, name


def _units() -> dict[str, _U]:
    table: dict[str, _U] = {}

    def add(dim: str, f: float, name: str, *aliases: str) -> None:
        u = _U(dim, f, name)
        table[name] = u
        for a in aliases:
            table[a] = u

    add("length", 0.001, "mm", "millimetre", "millimetres", "millimeter", "millimeters")
    add("length", 0.01, "cm", "centimetre", "centimetres", "centimeter", "centimeters")
    add("length", 1.0, "m", "metre", "metres", "meter", "meters")
    add("length", 1000.0, "km", "kilometre", "kilometres", "kilometer", "kilometers", "kms")
    add("length", 0.0254, "in", "inch", "inches")
    add("length", 0.3048, "ft", "foot", "feet")
    add("length", 0.9144, "yd", "yard", "yards")
    add("length", 1609.344, "mi", "mile", "miles")
    add("length", 1852.0, "nmi", "nautical mile", "nautical miles")
    add("weight", 0.001, "mg", "milligram", "milligrams")
    add("weight", 1.0, "g", "gram", "grams", "gm")
    add("weight", 1000.0, "kg", "kilo", "kilos", "kilogram", "kilograms", "kgs")
    add("weight", 1_000_000.0, "t", "tonne", "tonnes", "ton", "tons")
    add("weight", 28.349523125, "oz", "ounce", "ounces")
    add("weight", 453.59237, "lb", "lbs", "pound", "pounds")
    add("weight", 6350.29318, "st", "stone", "stones")
    add("volume", 1.0, "ml", "millilitre", "millilitres", "milliliter", "milliliters", "mls")
    add("volume", 1000.0, "l", "litre", "litres", "liter", "liters")
    add("volume", 5.0, "tsp", "teaspoon", "teaspoons")
    add("volume", 20.0, "tbsp", "tablespoon", "tablespoons")
    add("volume", 250.0, "cup", "cups")
    add("volume", 29.5735, "fl oz", "floz", "fluid ounce", "fluid ounces")
    add("volume", 3785.41, "gal", "gallon", "gallons")
    add("volume", 568.261, "pint", "pints")
    add("speed", 1.0, "km/h", "kmh", "kph", "kmph", "kilometres per hour", "kilometers per hour")
    add("speed", 1.609344, "mph", "miles per hour")
    add("speed", 3.6, "m/s", "mps", "metres per second", "meters per second")
    add("speed", 1.852, "knots", "knot", "kn", "kt")
    add("data", 1.0, "B", "byte", "bytes")
    add("data", 1e3, "KB", "kb", "kilobyte", "kilobytes")
    add("data", 1e6, "MB", "mb", "megabyte", "megabytes", "megs")
    add("data", 1e9, "GB", "gb", "gigabyte", "gigabytes", "gigs")
    add("data", 1e12, "TB", "tb", "terabyte", "terabytes")
    add("data", 1024.0, "KiB", "kib")
    add("data", 1024.0 * 1024, "MiB", "mib")
    add("data", 1024.0 * 1024 * 1024, "GiB", "gib")
    add("data", 0.125, "bit", "bits")
    return table


_UNITS = _units()
_TEMPS = {
    "c": "°C", "°c": "°C", "celsius": "°C", "centigrade": "°C", "degrees c": "°C",
    "f": "°F", "°f": "°F", "fahrenheit": "°F", "degrees f": "°F",
    "k": "K", "kelvin": "K",
}
_CONVERT = re.compile(
    r"^(?:convert\s+)?(-?\d+(?:\.\d+)?)\s*([a-zA-Z°/ ]+?)\s+(?:to|in|into|as)\s+([a-zA-Z°/ ]+?)\s*\??$",
    re.I,
)


def parse_convert(raw: str) -> tuple[float, str, str] | None:
    s = (raw or "").strip().rstrip("?.").strip()
    s = re.sub(r"^(?:please\s+)?(?:convert|how many|what is|what's)\s+", "", s, flags=re.I)
    # "how many miles in 5 km"
    m = re.fullmatch(r"(?:how many\s+)?([a-zA-Z°/ ]+?)\s+in\s+(-?\d+(?:\.\d+)?)\s*([a-zA-Z°/ ]+)", s, re.I)
    if m:
        return float(m.group(2)), m.group(3).strip(), m.group(1).strip()
    m = _CONVERT.fullmatch(s)
    if not m:
        return None
    return float(m.group(1)), m.group(2).strip(), m.group(3).strip()


def convert_units(amount: float, src: str, dest: str) -> str | None:
    def temp_key(s: str) -> str | None:
        k = s.lower().removeprefix("degrees ").strip()
        return _TEMPS.get(k) or _TEMPS.get(s.lower())

    tf, tt = temp_key(src), temp_key(dest)
    if tf and tt:
        c = amount if tf == "°C" else ((amount - 32) * 5 / 9 if tf == "°F" else amount - 273.15)
        if c < -273.15:
            raise CalcError("That's colder than absolute zero.")
        out = c if tt == "°C" else (c * 9 / 5 + 32 if tt == "°F" else c + 273.15)
        return f"{fmt_number(amount)} {tf} = {fmt_number(round(out * 100) / 100.0)} {tt}"
    a = _UNITS.get(src) or _UNITS.get(src.lower()) or _UNITS.get(src.lower().removesuffix("s"))
    b = _UNITS.get(dest) or _UNITS.get(dest.lower()) or _UNITS.get(dest.lower().removesuffix("s"))
    if a is None or b is None:
        return None
    if a.dim != b.dim:
        raise CalcError(f"Can't turn {a.dim} into {b.dim}.")
    v = amount * a.f / b.f
    note = ""
    if b.name == "tbsp" or a.name == "tbsp":
        note = " (Australian 20 ml tablespoon)"
    elif b.name == "cup" or a.name == "cup":
        note = " (metric 250 ml cup)"
    return f"{fmt_number(amount)} {a.name} = {fmt_number(v)} {b.name}{note}"


# ---- to-dos ----

def _todo_path(store: Any | None = None) -> Path:
    import os
    override = os.environ.get("VEX_TODOS")
    if override:
        return Path(override)
    base = getattr(store, "path", None) if store is not None else None
    if base:
        return Path(base).with_name(TODO_FILE)
    import vex_memory
    return vex_memory._save_dir() / TODO_FILE


def _load_todos(store: Any | None = None) -> list[dict[str, Any]]:
    path = _todo_path(store)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    rows = raw.get("items") if isinstance(raw, dict) else raw
    return [r for r in (rows or []) if isinstance(r, dict) and r.get("text")]


def _save_todos(rows: list[dict[str, Any]], store: Any | None = None) -> None:
    path = _todo_path(store)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = rows[-TODO_CAP:]
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"items": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def add_todo(text: str, store: Any | None = None, *, clock: Callable[[], float] | None = None) -> dict[str, Any]:
    body = re.sub(r"\s+", " ", (text or "").strip())[:200]
    if not body:
        return {"ok": False, "message": "Tell me what to add. Try “todo buy milk”."}
    rows = _load_todos(store)
    item = {"id": str(int((clock or time.time)() * 1000))[-10:], "text": body, "done": False, "at": (clock or time.time)()}
    rows.append(item)
    _save_todos(rows, store)
    return {"ok": True, "item": item, "message": f"Added to your list: {body}"}


def list_todos(store: Any | None = None) -> dict[str, Any]:
    rows = _load_todos(store)
    open_rows = [r for r in rows if not r.get("done")]
    if not open_rows:
        return {"ok": True, "items": rows, "message": "Your to-do list is empty. Say “todo …” to add one."}
    bits = [f"{i+1}. {r.get('text')}" for i, r in enumerate(open_rows[-20:])]
    return {"ok": True, "items": rows, "message": "To-dos:\n" + "\n".join(bits)}


def finish_todo(needle: str, store: Any | None = None) -> dict[str, Any]:
    q = (needle or "").strip()
    rows = _load_todos(store)
    if not rows:
        return {"ok": False, "message": "Nothing on the list to tick off."}
    # number?
    if q.isdigit():
        open_rows = [r for r in rows if not r.get("done")]
        idx = int(q) - 1
        if 0 <= idx < len(open_rows):
            open_rows[idx]["done"] = True
            _save_todos(rows, store)
            return {"ok": True, "message": f"Done: {open_rows[idx].get('text')}"}
    qn = q.lower()
    for r in rows:
        if not r.get("done") and qn in str(r.get("text") or "").lower():
            r["done"] = True
            _save_todos(rows, store)
            return {"ok": True, "message": f"Done: {r.get('text')}"}
    return {"ok": False, "message": f"I couldn't find “{q}” on the list."}


def clear_done_todos(store: Any | None = None) -> dict[str, Any]:
    rows = [r for r in _load_todos(store) if not r.get("done")]
    _save_todos(rows, store)
    return {"ok": True, "message": "Cleared the finished to-dos."}


# ---- timers / reminders (reuse tools) ----

_TIMER = re.compile(
    r"(?:set\s+(?:a\s+)?timer|start\s+(?:a\s+)?timer|timer)\s*(?:for\s+)?(.+)",
    re.I,
)
_TIMER_FLIP = re.compile(
    r"(\d+(?:\.\d+)?)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?)\s+timer",
    re.I,
)
_DUR = re.compile(
    r"^\s*(?:for\s+)?(\d+(?:\.\d+)?)\s*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)\s*(.*)$",
    re.I,
)


def parse_timer(arg: str) -> tuple[float, str] | None:
    raw = (arg or "").strip()
    m = _TIMER_FLIP.search(raw)
    if m:
        raw = f"{m.group(1)} {m.group(2)}"
    else:
        m2 = _TIMER.search(raw)
        if m2:
            raw = m2.group(1).strip()
    m = _DUR.match(raw)
    if not m:
        return None
    n = float(m.group(1))
    unit = m.group(2).lower()
    label = (m.group(3) or "").strip(" :-")
    if unit.startswith("h"):
        seconds = n * 3600
    elif unit.startswith("m"):
        seconds = n * 60
    else:
        seconds = n
    if seconds <= 0 or seconds > 24 * 3600:
        return None
    return seconds, label


def _looks_secret(text: str) -> bool:
    low = (text or "").lower()
    return bool(re.search(r"(sk_live_|sk_test_|api[_-]?key|password|token\s*[:=]|bearer\s+\w)", low))


def cache_key(text: str, history: list[dict[str, Any]] | None = None) -> str:
    tail = []
    for m in (history or [])[-2:]:
        if isinstance(m, dict):
            tail.append(str(m.get("role") or "") + ":" + str(m.get("content") or "")[:80])
    return (text or "").strip().lower() + "||" + "||".join(tail)


def cache_get(text: str, history: list[dict[str, Any]] | None = None,
              *, now: float | None = None) -> dict[str, Any] | None:
    if _looks_secret(text):
        return None
    key = cache_key(text, history)
    t = now if now is not None else time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if not hit:
            return None
        if t - float(hit.get("at") or 0) > CACHE_TTL_S:
            _cache.pop(key, None)
            if key in _cache_order:
                _cache_order.remove(key)
            return None
        return {"text": hit["text"], "source": hit.get("source") or "cache", "cache_hit": True}


def cache_put(text: str, reply: str, source: str,
              history: list[dict[str, Any]] | None = None,
              *, now: float | None = None) -> None:
    if _looks_secret(text) or _looks_secret(reply) or not (reply or "").strip():
        return
    # Don't cache utilities or one-off tool results.
    if (source or "").startswith("vex-tools"):
        return
    key = cache_key(text, history)
    t = now if now is not None else time.time()
    with _cache_lock:
        if key not in _cache:
            _cache_order.append(key)
        _cache[key] = {"text": reply, "source": source, "at": t}
        while len(_cache_order) > CACHE_CAP:
            old = _cache_order.pop(0)
            _cache.pop(old, None)


def cache_reset() -> None:
    with _cache_lock:
        _cache.clear()
        _cache_order.clear()


def cache_size() -> int:
    with _cache_lock:
        return len(_cache)


def try_handle(text: str, store: Any | None = None) -> dict[str, Any] | None:
    """Return a local utility result, or None to fall through to the brain."""
    raw = (text or "").strip()
    if not raw:
        return None
    # Batch 37: allowlisted PC control, before other utilities.
    try:
        import vex_pccontrol
        hit = vex_pccontrol.try_handle(raw, store=store)
        if hit:
            return hit
    except Exception:
        pass
    # Drop a leading "Vex," if it arrived this far.
    low = re.sub(r"^vex[,\s:]+", "", raw, flags=re.I).strip()

    # To-dos
    if re.fullmatch(r"(todos?|to-dos?|to dos?|my todos?|todo list|to-do list|list todos?|show todos?)", low, re.I):
        r = list_todos(store)
        return {"text": r["message"], "source": "vex-tools", "tools_used": ["todos"], "extracted": 0}
    m = re.match(r"(?:add\s+)?(?:a\s+)?(?:todo|to-do|to do|task)\s*[:\-]?\s+(.+)", low, re.I)
    if m:
        r = add_todo(m.group(1), store)
        return {"text": r["message"], "source": "vex-tools", "tools_used": ["todo"], "extracted": 0}
    m = re.match(r"add\s+(.+?)\s+to\s+(?:my\s+|the\s+)?(?:todo|to-do|task|shopping)\s*list", low, re.I)
    if m:
        r = add_todo(m.group(1), store)
        return {"text": r["message"], "source": "vex-tools", "tools_used": ["todo"], "extracted": 0}
    m = re.match(r"(?:done|tick(?:\s+off)?|check\s+off|finished|completed)\s+(.+)", low, re.I)
    if m and not looks_like_math(low):
        r = finish_todo(m.group(1), store)
        return {"text": r["message"], "source": "vex-tools", "tools_used": ["todo"], "extracted": 0}
    if re.fullmatch(r"clear (?:done|completed|finished|ticked)", low, re.I):
        r = clear_done_todos(store)
        return {"text": r["message"], "source": "vex-tools", "tools_used": ["todo"], "extracted": 0}

    # Timers
    if re.search(r"\btimer\b", low, re.I):
        parsed = parse_timer(low)
        if parsed:
            seconds, label = parsed
            try:
                import tools
                result = tools.set_timer(seconds=seconds, label=label)
                msg = result.get("message") or f"Timer set for {int(seconds)} seconds."
                return {"text": msg, "source": "vex-tools", "tools_used": ["set_timer"], "extracted": 0}
            except Exception:
                return {"text": f"Timer set for {int(seconds)}s" + (f" ({label})" if label else "") + ".",
                        "source": "vex-tools", "tools_used": ["set_timer"], "extracted": 0}

    # Reminders (natural phrasing that didn't already hit a command)
    if re.match(r"(?:remind\s+me|set\s+(?:a\s+)?reminder|reminder)\b", low, re.I):
        try:
            import vex_commands
            import tools
            arg = re.sub(r"^(?:remind\s+me|set\s+(?:a\s+)?reminder|reminder)\s*", "", low, flags=re.I)
            parsed = vex_commands.parse_reminder(arg)
            if parsed:
                _what, _when, minutes, iso = parsed
                result = tools.set_reminder(_what, minutes=minutes, iso_time=iso)
                msg = result.get("message") or "Reminder set."
                return {"text": msg, "source": "vex-tools", "tools_used": ["set_reminder"], "extracted": 0}
        except Exception:
            return None

    # Conversions first (more specific than bare maths)
    conv = parse_convert(low)
    if conv:
        try:
            out = convert_units(*conv)
        except CalcError as exc:
            return {"text": str(exc), "source": "vex-tools", "tools_used": ["convert"], "extracted": 0}
        if out:
            return {"text": out, "source": "vex-tools", "tools_used": ["convert"], "extracted": 0}

    # Arithmetic
    if looks_like_math(low):
        try:
            v = eval_math(low)
        except CalcError as exc:
            return {"text": str(exc), "source": "vex-tools", "tools_used": ["calc"], "extracted": 0}
        return {"text": fmt_number(v), "source": "vex-tools", "tools_used": ["calc"], "extracted": 0}

    return None
