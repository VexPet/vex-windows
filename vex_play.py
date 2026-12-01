"""Interactive play: fling, silk, laser, pet/tickle/boop, file-feed, window perch.

Pure functions here stay CPU-light and easy to unit-test. Window-system
hooks are read-only (foreground rect, drop filename/stat). Nothing in this
module opens, moves, or deletes a dropped file, and silk/laser overlays
must be created click-through by the caller.
"""
from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

GRAVITY = 380.0  # px/s^2 — floaty, not a slam
SILK_GRAVITY = 980.0  # silk still pendulums honestly
BOUNCE_DAMP = 0.86  # soft edge rebounds (keep most speed)
FLOOR_FRICTION = 0.92
AIR_DRAG = 0.06
SPIN_DECAY = 0.28  # 1/s, slow
FLING_MIN_SPEED = 380.0  # px/s
LAND_SPEED = 70.0
SILK_TOP_MARGIN = 90.0
LASER_TTL = 120.0
STROKE_WINDOW = 0.7

# Extension -> flavour label. Only the extension is ever logged.
FLAVOUR = {
    ".py": "spicy",
    ".pyw": "spicy",
    ".js": "spicy",
    ".ts": "spicy",
    ".rs": "spicy",
    ".c": "spicy",
    ".cpp": "spicy",
    ".pdf": "dry",
    ".doc": "dry",
    ".docx": "dry",
    ".txt": "dry",
    ".rtf": "dry",
    ".md": "thoughtful",
    ".json": "crunchy",
    ".csv": "dry",
    ".xlsx": "dry",
    ".xml": "crunchy",
    ".zip": "crunchy",
    ".7z": "crunchy",
    ".rar": "crunchy",
    ".png": "sweet",
    ".jpg": "sweet",
    ".jpeg": "sweet",
    ".gif": "sweet",
    ".webp": "sweet",
    ".mp3": "fizzy",
    ".wav": "fizzy",
    ".mp4": "chewy",
    ".exe": "suspicious",
    ".dll": "suspicious",
    ".bat": "suspicious",
    ".ps1": "suspicious",
}

FLAVOUR_LINES = {
    "spicy": "Pfaah — {name} bites back. {ext} is spicy. I like it.",
    "dry": "{name} is dry as a lecture. {ext} flakes everywhere. Still eating.",
    "thoughtful": "{name} tastes like a well-argued footnote. {ext}, surprisingly tender.",
    "crunchy": "Crunch. {name} shatters into tidy {ext} crumbs.",
    "sweet": "Ooh, {name} is candy-coloured. {ext} sugar on my fangs.",
    "fizzy": "{name} pops on the tongue. {ext} static. Delightful.",
    "chewy": "{name} takes some work. {ext} is a long chew.",
    "suspicious": "I sniffed {name} and ate only the name. {ext} can stay on the plate.",
    "bland": "A nameless snack called {name}. {ext}, mostly texture.",
}


def play_enabled(name: str, cfg: dict[str, Any] | None = None) -> bool:
    try:
        import vex_config
        cfg = cfg or vex_config.load()
    except Exception:
        cfg = cfg or {}
    flags = (cfg or {}).get("play") or {}
    if name not in flags:
        return True
    return bool(flags.get(name))


def set_play_flag(name: str, enabled: bool, *, actor: str = "operator") -> dict[str, Any]:
    import vex_config
    if (actor or "").lower() in {"vex", "self", "pet", "assistant", "model"}:
        return {"ok": False, "reason": "vex cannot flip play flags"}
    cfg = vex_config.load()
    cfg.setdefault("play", {})[name] = bool(enabled)
    vex_config.save(cfg)
    try:
        import vex_audit
        vex_audit.append("play", f"{name}:{'on' if enabled else 'off'}", ok=True, actor=actor)
    except Exception:
        pass
    return {"ok": True, "flag": name, "enabled": bool(enabled)}


@dataclass
class Body:
    x: float = 0.0
    y: float = 0.0
    vx: float = 0.0
    vy: float = 0.0
    mode: str = "idle"  # idle, fling, silk_drop, silk_swing, silk_climb, land, window
    pose: str = "sit"
    anchor_x: float = 0.0
    anchor_y: float = 0.0
    silk_len: float = 0.0
    silk_theta: float = 0.0  # from downward vertical, radians
    silk_omega: float = 0.0
    until: float = 0.0
    window_hwnd: int = 0
    bounced: int = 0
    spin: float = 0.0


@dataclass
class Step:
    x: int
    y: int
    vx: float
    vy: float
    mode: str
    pose: str
    landed: bool = False
    bounced: bool = False
    silk: tuple[float, float, float, float] | None = None  # x0,y0,x1,y1
    done: bool = False


def clamp_box(x, y, bounds, win_w, win_h, ground) -> tuple[float, float]:
    left, top, right, _b = bounds
    x = min(max(left, x), max(left, right - win_w))
    y = min(max(top, y), ground)
    return x, y


def release_velocity(samples: list[tuple[float, float, float]], now: float | None = None,
                     window: float = 0.10) -> tuple[float, float]:
    """px/s from recent drag samples of (t, x, y)."""
    if len(samples) < 2:
        return 0.0, 0.0
    now = samples[-1][0] if now is None else now
    use = [s for s in samples if now - s[0] <= window]
    if len(use) < 2:
        use = samples[-4:]
    t0, x0, y0 = use[0]
    t1, x1, y1 = use[-1]
    dt = t1 - t0
    if dt < 0.012:
        return 0.0, 0.0
    return (x1 - x0) / dt, (y1 - y0) / dt


def should_fling(vx: float, vy: float) -> bool:
    return math.hypot(vx, vy) >= FLING_MIN_SPEED


def near_top(y: float, bounds: tuple[int, int, int, int], margin: float = SILK_TOP_MARGIN) -> bool:
    return y <= bounds[1] + margin


def fling_step(body: Body, dt: float, bounds, win_w: int, win_h: int, ground: int) -> Step:
    left, top, right, _b = bounds
    dt = max(0.008, min(0.05, float(dt)))
    body.vy += GRAVITY * dt
    drag = max(0.0, 1.0 - AIR_DRAG * dt)
    body.vx *= drag
    body.vy *= drag
    # Slow spin decay; a fling imparts spin from horizontal speed if unset.
    if abs(getattr(body, "spin", 0.0)) < 1e-3 and abs(body.vx) > 40:
        body.spin = max(-2.4, min(2.4, body.vx / 400.0))
    body.spin *= max(0.0, 1.0 - SPIN_DECAY * dt)
    body.x += body.vx * dt
    body.y += body.vy * dt
    bounced = False
    if body.x <= left:
        body.x = left
        body.vx = abs(body.vx) * BOUNCE_DAMP
        body.spin = -body.spin * 0.85
        bounced = True
    elif body.x >= right - win_w:
        body.x = right - win_w
        body.vx = -abs(body.vx) * BOUNCE_DAMP
        body.spin = -body.spin * 0.85
        bounced = True
    if body.y <= top:
        body.y = top
        body.vy = abs(body.vy) * BOUNCE_DAMP
        body.spin *= -0.85
        bounced = True
    landed = False
    done = False
    speed = math.hypot(body.vx, body.vy)
    pose = "leap" if body.vy < -30 else ("hover" if speed < 90 else "fall")
    if body.y >= ground:
        body.y = ground
        if speed <= LAND_SPEED or abs(body.vy) <= LAND_SPEED * 0.8:
            # Soft settle — bleed remaining speed, no hard stop slam.
            body.vy = 0.0
            body.vx *= 0.4
            body.mode = "land"
            body.until = time.time() + 0.7
            pose = "land"
            landed = True
            done = False
        else:
            body.vy = -abs(body.vy) * BOUNCE_DAMP
            body.vx *= FLOOR_FRICTION
            body.spin *= -0.8
            bounced = True
            pose = "land" if abs(body.vy) < 120 else "fall"
    if bounced:
        body.bounced += 1
    body.pose = pose
    x, y = clamp_box(body.x, body.y, bounds, win_w, win_h, ground)
    body.x, body.y = x, y
    return Step(int(round(x)), int(round(y)), body.vx, body.vy, body.mode, pose,
                landed=landed, bounced=bounced, done=done)


def start_silk(body: Body, bounds, win_w: int, ground: int, now: float | None = None) -> None:
    left, top, right, _b = bounds
    cx = body.x + win_w / 2
    body.anchor_x = min(max(left + 8, cx), right - 8)
    body.anchor_y = float(top)
    dx = (body.x + win_w / 2) - body.anchor_x
    dy = (body.y + 40) - body.anchor_y
    body.silk_len = max(80.0, min(math.hypot(dx, dy), (ground - top) * 0.85))
    body.silk_theta = math.atan2(dx, max(20.0, dy))
    body.silk_omega = 0.0
    body.mode = "silk_swing"
    body.pose = "hover"
    body.until = (now or time.time()) + 2.4


def silk_step(body: Body, dt: float, bounds, win_w: int, win_h: int, ground: int,
              now: float | None = None) -> Step:
    dt = max(0.008, min(0.05, float(dt)))
    now = time.time() if now is None else now
    # Pendulum: theta measured from downward vertical.
    # angular acc = - (g/L) sin(theta) - damp * omega
    length = max(60.0, body.silk_len)
    acc = -(SILK_GRAVITY / length) * math.sin(body.silk_theta) - 1.8 * body.silk_omega
    body.silk_omega += acc * dt
    body.silk_theta += body.silk_omega * dt
    # Soft clamp wild swings.
    body.silk_theta = max(-1.1, min(1.1, body.silk_theta))
    pose = "hover"
    if body.mode == "silk_swing" and now >= body.until:
        body.mode = "silk_climb"
        body.until = now + 1.6
    if body.mode == "silk_climb":
        body.silk_len = max(36.0, body.silk_len - 220.0 * dt)
        pose = "walk"
        if body.silk_len <= 42.0:
            body.mode = "idle"
            body.vx = body.vy = 0.0
            body.y = body.anchor_y
            body.pose = "sit"
            x, y = clamp_box(body.x, body.y, bounds, win_w, win_h, ground)
            body.x, body.y = x, y
            return Step(int(x), int(y), 0, 0, "idle", "sit", done=True,
                        silk=(body.anchor_x, body.anchor_y, body.anchor_x, body.anchor_y + 20))
    cx = body.anchor_x + length * math.sin(body.silk_theta)
    cy = body.anchor_y + length * math.cos(body.silk_theta)
    body.x = cx - win_w / 2
    body.y = cy - 40
    x, y = clamp_box(body.x, body.y, bounds, win_w, win_h, ground)
    body.x, body.y = x, y
    body.pose = pose
    silk = (body.anchor_x, body.anchor_y, x + win_w / 2, y + 36)
    return Step(int(x), int(y), body.vx, body.vy, body.mode, pose, silk=silk)


def classify_stroke(samples: list[tuple[float, float, float]]) -> str:
    """Return 'pet', 'tickle', or ''. samples are (t, x, y) pointer positions."""
    if len(samples) < 4:
        return ""
    t0, t1 = samples[0][0], samples[-1][0]
    dt = t1 - t0
    if dt < 0.18 or dt > 2.5:
        return ""
    path = 0.0
    reversals = 0
    prev_dx = 0.0
    prev_dy = 0.0
    for i in range(1, len(samples)):
        dx = samples[i][1] - samples[i - 1][1]
        dy = samples[i][2] - samples[i - 1][2]
        path += math.hypot(dx, dy)
        if i > 1 and path > 8:
            if prev_dx * dx < 0 and abs(dx) > 3:
                reversals += 1
            if prev_dy * dy < 0 and abs(dy) > 3:
                reversals += 1
        prev_dx, prev_dy = dx, dy
    speed = path / max(dt, 0.01)
    # Fast wiggling: high speed or lots of direction changes in a tight window.
    if speed >= 520 or (reversals >= 5 and speed >= 280):
        return "tickle"
    # Slow hovering / stroking: enough travel, modest speed, some continuity.
    if 36 <= path <= 420 and speed <= 380 and reversals <= 4:
        return "pet"
    return ""


def describe_drop(path: str | os.PathLike) -> dict[str, Any]:
    """Read only filename, extension, and size. Never open or alter the file."""
    raw = os.fspath(path)
    name = os.path.basename(raw)
    ext = os.path.splitext(name)[1].lower()
    size = None
    try:
        # os.path.getsize uses stat, not a content read.
        if os.path.isfile(raw):
            size = int(os.path.getsize(raw))
    except OSError:
        size = None
    flavour = FLAVOUR.get(ext, "bland")
    line = FLAVOUR_LINES.get(flavour, FLAVOUR_LINES["bland"]).format(
        name=name or "this",
        ext=ext or "(no type)",
    )
    boost = 3.0 if flavour == "suspicious" else 8.0
    if flavour in {"spicy", "sweet"}:
        boost = 10.0
    return {
        "ok": True,
        "name": name,
        "ext": ext or "",
        "size": size,
        "flavour": flavour,
        "line": line,
        "boost": boost,
        "log": ext or "(none)",
    }


def apply_stat_boost(state: dict[str, Any], *, mood: float = 0.0, energy: float = 0.0,
                     nutrient: float = 0.0, hunger: float = 0.0) -> None:
    def _bump(key, amt, lo=0.0, hi=100.0):
        if not amt:
            return
        state[key] = max(lo, min(hi, float(state.get(key) or 0) + amt))
    _bump("mood", mood)
    _bump("energy", energy)
    _bump("nutrient", nutrient)
    _bump("hunger", hunger)


def foreground_top(exclude_hwnds: set[int] | None = None) -> dict[str, Any] | None:
    """Read-only: top edge of the foreground window, or None."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        hwnd = int(user32.GetForegroundWindow() or 0)
        if not hwnd:
            return None
        if exclude_hwnds and hwnd in exclude_hwnds:
            return None
        if user32.IsIconic(hwnd):
            return None
        desktop = int(user32.GetDesktopWindow() or 0)
        shell = int(user32.GetShellWindow() or 0)
        if hwnd in {desktop, shell}:
            return None

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        rect = RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        left, top, right, bottom = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
        width = right - left
        height = bottom - top
        if width < 160 or height < 80:
            return None
        return {"hwnd": hwnd, "left": left, "top": top, "right": right, "bottom": bottom,
                "width": width, "height": height}
    except Exception:
        return None


def perch_y(window: dict[str, Any], win_h: int) -> int:
    # Sit so tentacles hook the top edge (sprite includes a bubble above).
    return int(window["top"] - win_h + 52)


@dataclass
class Laser:
    on: bool = False
    started: float = 0.0
    until: float = 0.0
    color: str = "#ff3a2e"  # red; alternates with phosphor green, never #00FF01

    def toggle(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        if self.on and now < self.until:
            self.on = False
            self.until = 0.0
            return False
        self.on = True
        self.started = now
        self.until = now + LASER_TTL
        return True

    def active(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        if not self.on:
            return False
        if now >= self.until:
            self.on = False
            return False
        return True


# --- Windows-only UI helpers (safe no-ops elsewhere) ---

WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
GWL_EXSTYLE = -20
WM_DROPFILES = 0x0233
GA_ROOT = 2


def toplevel_hwnd(widget) -> int:
    if os.name != "nt":
        return 0
    try:
        import ctypes
        hwnd = int(widget.winfo_id())
        root = int(ctypes.windll.user32.GetAncestor(hwnd, GA_ROOT) or 0)
        return root or hwnd
    except Exception:
        return 0


def make_clickthrough(widget) -> None:
    """Silk/laser overlays must never steal clicks or focus."""
    if os.name != "nt":
        return
    try:
        import ctypes
        hwnd = toplevel_hwnd(widget)
        if not hwnd:
            return
        user32 = ctypes.windll.user32
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(
            hwnd, GWL_EXSTYLE,
            style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
        )
    except Exception:
        pass


def attach_file_drop(widget, callback) -> dict:
    """Accept WM_DROPFILES. callback(path) is called with the first filename only.

    The hook never opens the file. It only asks the shell for the path string.
    """
    if os.name != "nt":
        return {"ok": False, "reason": "not-windows"}
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32
        hwnd = toplevel_hwnd(widget)
        if not hwnd:
            return {"ok": False, "reason": "no-hwnd"}
        shell32.DragAcceptFiles(hwnd, True)
        WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_long, wintypes.HWND, wintypes.UINT,
                                     wintypes.WPARAM, wintypes.LPARAM)
        prev = user32.GetWindowLongW(hwnd, -4)  # GWL_WNDPROC
        # 64-bit: GWLP_WNDPROC = -4, GetWindowLongPtrW
        try:
            get_lp = user32.GetWindowLongPtrW
            set_lp = user32.SetWindowLongPtrW
        except AttributeError:
            get_lp = user32.GetWindowLongW
            set_lp = user32.SetWindowLongW
        prev = get_lp(hwnd, -4)

        def _wndproc(h, msg, wparam, lparam):
            if msg == WM_DROPFILES:
                try:
                    count = int(shell32.DragQueryFileW(wparam, 0xFFFFFFFF, None, 0))
                    if count > 0:
                        buflen = int(shell32.DragQueryFileW(wparam, 0, None, 0)) + 1
                        buf = ctypes.create_unicode_buffer(buflen)
                        shell32.DragQueryFileW(wparam, 0, buf, buflen)
                        path = buf.value
                        try:
                            callback(path)
                        except Exception:
                            pass
                finally:
                    try:
                        shell32.DragFinish(wparam)
                    except Exception:
                        pass
                return 0
            return user32.CallWindowProcW(prev, h, msg, wparam, lparam)

        hook = WNDPROC(_wndproc)
        set_lp(hwnd, -4, ctypes.cast(hook, ctypes.c_void_p).value)
        # Keep a reference so the callback is not GC'd.
        widget._vex_drop_hook = hook
        widget._vex_drop_prev = prev
        return {"ok": True, "hwnd": hwnd}
    except Exception as exc:
        return {"ok": False, "reason": type(exc).__name__}
