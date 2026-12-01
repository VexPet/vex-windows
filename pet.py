#!/usr/bin/env python3
"""Vex — a borderless, transparent, always-on-top desktop pet.

Lives on the work-area floor (just above the taskbar), scuttles, hovers, sits, sleeps,
can be dragged, and opens a small care menu on click. No admin, no installs,
standard-library + Tkinter only.
"""
from __future__ import annotations

import math
import os
import random
import sys
import threading
import time
import traceback
from datetime import datetime
import webbrowser
from pathlib import Path

# Make the app folder importable when launched from a shortcut.
APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

try:
    import vex_memdiag
    vex_memdiag.maybe_start()
except Exception:
    pass

import tkinter as tk
from tkinter import simpledialog

import art
import dreams
import brain
import cloud
import state as st
import tools
import phone_link
from learn import Mind

TRANS = art.TRANS
WIN_W = art.SPRITE_W
BUBBLE_H = 58
WIN_H = art.SPRITE_H + BUBBLE_H


def _widget_exists(widget) -> bool:
    try:
        return bool(widget) and bool(widget.winfo_exists())
    except Exception:
        return False


_WorkRect = None


def _work_rect_cls():
    global _WorkRect
    if _WorkRect is None:
        import ctypes
        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]
        _WorkRect = RECT
    return _WorkRect


def work_area() -> tuple[int, int, int, int]:
    now = time.monotonic()
    cached = getattr(work_area, "_cache", None)
    if cached and (now - cached[0]) < 0.5:
        return cached[1]
    result = _work_area_uncached()
    work_area._cache = (now, result)
    return result


def _work_area_uncached() -> tuple[int, int, int, int]:
    if os.name == "nt":
        try:
            import ctypes
            rect = _work_rect_cls()()
            ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0)
            return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
        except Exception:
            pass
    # Fallback: assume a 40px taskbar.
    root_probe = getattr(work_area, "_probe", None)
    if root_probe is not None:
        return 0, 0, root_probe.winfo_screenwidth(), max(200, root_probe.winfo_screenheight() - 40)
    return 0, 0, 1920, 1040


def pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    except Exception:
        return False
    return True


def show_flag_path() -> Path:
    return st.save_dir() / "show.flag"


def request_show() -> None:
    """Signal the running instance to come forward and open the care menu."""
    try:
        show_flag_path().write_text(str(int(time.time())), encoding="utf-8")
    except OSError:
        pass


def consume_show_request() -> bool:
    path = show_flag_path()
    if not path.exists():
        return False
    try:
        path.unlink()
    except OSError:
        return False
    return True


def acquire_lock() -> bool:
    path = st.lock_path()
    if path.exists():
        try:
            old = int(path.read_text(encoding="utf-8").strip() or "0")
        except (OSError, ValueError):
            old = 0
        if pid_running(old) and old != os.getpid():
            request_show()
            return False
    path.write_text(str(os.getpid()), encoding="utf-8")
    return True


def release_lock() -> None:
    path = st.lock_path()
    try:
        if path.exists() and path.read_text(encoding="utf-8").strip() == str(os.getpid()):
            path.unlink()
    except OSError:
        pass


def startup_bat_path() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / r"Microsoft\Windows\Start Menu\Programs\Startup\VexPet.bat"


def launcher_path() -> Path:
    return APP_DIR / "launch.bat"



def crash_log_path() -> Path:
    return st.save_dir() / "crash.log"


def append_crash(kind: str, text: str) -> None:
    try:
        path = crash_log_path()
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"\n===== {kind} {datetime.now().isoformat(timespec='seconds')} pid={os.getpid()} =====\n")
            fh.write(text if text.endswith("\n") else text + "\n")
    except Exception:
        pass


def install_crash_log() -> None:
    """pythonw has no console; persist uncaught exceptions for later diagnosis."""
    prev = sys.excepthook

    def _hook(exc_type, exc, tb):
        append_crash("excepthook", "".join(traceback.format_exception(exc_type, exc, tb)))
        try:
            prev(exc_type, exc, tb)
        except Exception:
            pass

    sys.excepthook = _hook

    def _thread_hook(args):
        append_crash(
            "thread",
            "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)),
        )

    try:
        threading.excepthook = _thread_hook  # type: ignore[assignment]
    except Exception:
        pass


def bind_tk_crash_log(root) -> None:
    def _report(exc_type, exc, tb):
        append_crash("tk", "".join(traceback.format_exception(exc_type, exc, tb)))

    try:
        root.report_callback_exception = _report
    except Exception:
        pass


def quit_flag_path() -> Path:
    return st.save_dir() / "quit.flag"


def write_quit_flag() -> None:
    try:
        quit_flag_path().write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass


def clear_quit_flag() -> None:
    path = quit_flag_path()
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def watchdog_vbs_path() -> Path:
    return APP_DIR / "watchdog.vbs"


def install_startup() -> None:
    path = startup_bat_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    vbs = watchdog_vbs_path()
    # Startup must clear a stale quit.flag so a previous Quit does not
    # block the next login, then start the guardian (which launches pet.py).
    path.write_text(
        "@echo off\r\n"
        'if exist "%LOCALAPPDATA%\\Vex\\quit.flag" del "%LOCALAPPDATA%\\Vex\\quit.flag"\r\n'
        f'start "" /min wscript //nologo "{vbs}"\r\n',
        encoding="utf-8",
    )


def ensure_watchdog() -> None:
    """Start the guardian if this process was launched without it (launch.bat)."""
    if os.name != "nt":
        return
    vbs = watchdog_vbs_path()
    if not vbs.exists():
        return
    try:
        import subprocess
        flags = 0
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            flags |= subprocess.CREATE_NO_WINDOW
        flags |= getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        subprocess.Popen(
            ["wscript", "//nologo", str(vbs)],
            close_fds=True,
            creationflags=flags,
        )
    except Exception:
        pass


def uninstall_startup() -> None:
    path = startup_bat_path()
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def startup_enabled() -> bool:
    return startup_bat_path().exists()


def apply_no_activate(hwnd: int) -> None:
    if os.name != "nt" or not hwnd:
        return
    try:
        import ctypes
        GWL_EXSTYLE = -20
        WS_EX_NOACTIVATE = 0x08000000
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_TOPMOST = 0x00000008
        get = ctypes.windll.user32.GetWindowLongW
        set_ = ctypes.windll.user32.SetWindowLongW
        style = get(hwnd, GWL_EXSTYLE)
        set_(hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST)
        ctypes.windll.user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
    except Exception:
        pass


class Menu(tk.Toplevel):
    # Green-phosphor CRT wireframe. The pet sprite itself stays as-is.
    BG = "#000000"
    FG = "#33ff66"
    MUTED = "#147a38"
    ACCENT = "#33ff66"
    HOT = "#9affb5"
    BTN = "#000000"
    BAR_BG = "#001408"
    FONT = ("Consolas", 8)
    FONT_B = ("Consolas", 8, "bold")
    FONT_SM = ("Consolas", 7)
    FONT_TI = ("Consolas", 11, "bold")

    def __init__(self, app: "PetApp"):
        super().__init__(app.root)
        self.app = app
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(bg=self.BG, highlightthickness=1, highlightbackground=self.ACCENT)
        self._crt_after = None
        self._crt_phase = 0
        self.withdraw()
        self._build()

    def _wire_button(self, parent, text, command, width=7, size=8, bold=True, pad=None):
        """Green 1px wireframe around an unfilled black button. Hover brightens the outline."""
        font = ("Consolas", size, "bold") if bold else ("Consolas", size)
        wrap = tk.Frame(parent, bg=self.ACCENT, highlightthickness=0, bd=0)
        b = tk.Button(
            wrap, text=text, command=command,
            bg=self.BG, fg=self.ACCENT, activebackground=self.BG, activeforeground=self.HOT,
            relief="flat", bd=0, highlightthickness=0,
            font=font, width=width, cursor="hand2", padx=6, pady=3,
        )
        b.pack(padx=1, pady=1)
        def on_enter(_e, frm=wrap, btn=b):
            frm.configure(bg=self.HOT)
            btn.configure(fg=self.HOT)
        def on_leave(_e, frm=wrap, btn=b):
            frm.configure(bg=self.ACCENT)
            btn.configure(fg=self.ACCENT)
        b.bind("<Enter>", on_enter)
        b.bind("<Leave>", on_leave)
        wrap.bind("<Enter>", on_enter)
        wrap.bind("<Leave>", on_leave)
        return wrap

    def _build(self) -> None:
        # Tiny scanline header. Cheap, no overlay over the rest of the widgets.
        self.hdr = tk.Canvas(self, width=340, height=16, bg=self.BG, highlightthickness=0, bd=0)
        self.hdr.pack(fill="x")
        self._paint_header()

        self.lbl_title = tk.Label(self, text="VEX", bg=self.BG, fg=self.ACCENT,
                                  font=self.FONT_TI, anchor="w")
        self.lbl_title.pack(fill="x", padx=10, pady=(4, 0))
        self.lbl_stage = tk.Label(self, text="", bg=self.BG, fg=self.MUTED,
                                  font=self.FONT_SM, anchor="w")
        self.lbl_stage.pack(fill="x", padx=10)
        self.lbl_brain = tk.Label(self, text="BRAIN: OFFLINE", bg=self.BG, fg=self.MUTED,
                                  font=self.FONT_SM, anchor="w")
        self.lbl_brain.pack(fill="x", padx=10)
        self.lbl_health = tk.Label(
            self, text="CPU --  RAM --  DSK --  BAT --  UP --",
            bg=self.BG, fg=self.ACCENT, font=self.FONT_SM, anchor="w",
            justify="left", wraplength=320,
        )
        self.lbl_health.pack(fill="x", padx=10, pady=(0, 2))
        self.lbl_resume = tk.Label(
            self, text="", bg=self.BG, fg=self.MUTED, font=self.FONT_SM,
            anchor="w", justify="left", wraplength=320,
        )
        self.lbl_resume.pack(fill="x", padx=10)
        self.lbl_digest = tk.Label(
            self, text="", bg=self.BG, fg=self.MUTED, font=self.FONT_SM,
            anchor="w", justify="left", wraplength=320,
        )
        self.lbl_digest.pack(fill="x", padx=10)
        self.lbl_daily = tk.Label(
            self, text="", bg=self.BG, fg=self.MUTED, font=self.FONT_SM,
            anchor="w", justify="left", wraplength=320,
        )
        self.lbl_daily.pack(fill="x", padx=10)
        self.watchman_frame = tk.Frame(self, bg=self.BG)
        self.lbl_watchman = tk.Label(
            self.watchman_frame, text="", bg=self.BG, fg=self.ACCENT,
            font=self.FONT_SM, anchor="w", justify="left", wraplength=320,
        )
        self.lbl_watchman.pack(fill="x")
        wm_btns = tk.Frame(self.watchman_frame, bg=self.BG)
        wm_btns.pack(fill="x", pady=(2, 0))
        self.btn_watchman_close = self._wire_button(
            wm_btns, "APPROVE CLOSE", self._on_watchman_close, width=16, size=7)
        self.btn_watchman_close.pack(side="left", padx=(0, 4))
        self.btn_watchman_dismiss = self._wire_button(
            wm_btns, "DISMISS", self._on_watchman_dismiss, width=10, size=7)
        self.btn_watchman_dismiss.pack(side="left")

        chat_frame = tk.Frame(self, bg=self.BG, highlightthickness=1,
                              highlightbackground=self.MUTED)
        chat_frame.pack(fill="both", expand=True, padx=10, pady=(0, 4))
        self.transcript = tk.Text(
            chat_frame, height=9, width=42, wrap="word",
            bg="#000000", fg=self.FG, relief="flat", bd=0,
            font=self.FONT, state="disabled", highlightthickness=0,
            insertbackground=self.ACCENT, selectbackground="#0a3d18",
            selectforeground=self.HOT,
        )
        scroll = tk.Scrollbar(chat_frame, command=self.transcript.yview, width=12,
                              bg=self.BG, troughcolor="#000000",
                              activebackground=self.ACCENT, highlightthickness=0)
        self.transcript.configure(yscrollcommand=scroll.set)
        self.transcript.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.transcript.tag_configure("user", foreground=self.HOT, font=self.FONT)
        self.transcript.tag_configure("vex", foreground=self.ACCENT, font=self.FONT)
        self.transcript.tag_configure("meta", foreground=self.MUTED, font=self.FONT_SM)
        self._seed_transcript()

        self.bars = {}
        for key in ("hunger", "energy", "mood", "bond"):
            row = tk.Frame(self, bg=self.BG)
            row.pack(fill="x", padx=10, pady=0)
            lbl = tk.Label(row, text="", bg=self.BG, fg=self.ACCENT,
                           font=self.FONT_SM, anchor="w")
            lbl.pack(side="left", fill="x", expand=True)
            self.bars[key] = lbl

        btns = tk.Frame(self, bg=self.BG)
        btns.pack(fill="x", padx=8, pady=(8, 2))
        for i, action in enumerate(("feed", "play", "pet", "sleep")):
            b = self._wire_button(btns, action.upper(), lambda a=action: self.app.do_action(a), width=8)
            b.grid(row=0, column=i, padx=2, pady=2, sticky="ew")
        for i in range(4):
            btns.grid_columnconfigure(i, weight=1)

        extra = tk.Frame(self, bg=self.BG)
        extra.pack(fill="x", padx=8, pady=(0, 4))
        self._wire_button(extra, "DREAMS", self.app.open_dreams, width=10).pack(side="left", padx=2)
        self._wire_button(extra, "PHONE", self.app.open_phone_link, width=10).pack(side="left", padx=2)
        self._wire_button(extra, "PROPOSALS", self.app.open_proposals, width=10).pack(side="left", padx=2)
        self._wire_button(extra, "LASER", self.app.toggle_laser, width=8).pack(side="left", padx=2)
        self.btn_talk = self._wire_button(extra, "TALK", self.app.toggle_talk, width=8)
        self.btn_talk.pack(side="left", padx=2)
        self._wire_button(extra, "SALES", self.app.open_sales, width=8).pack(side="left", padx=2)
        self._wire_button(extra, "MEMORY", self.app.open_memory, width=8).pack(side="left", padx=2)
        self._wire_button(extra, "CORE", self.app.open_core, width=8).pack(side="left", padx=2)
        self._wire_button(extra, "PC", self.app.open_pc_routines, width=6).pack(side="left", padx=2)

        whisper = tk.Frame(self, bg=self.BG)
        whisper.pack(fill="x", padx=10, pady=(2, 4))
        self.entry = tk.Entry(whisper, bg="#000000", fg=self.FG, insertbackground=self.ACCENT,
                              relief="solid", bd=1, font=self.FONT,
                              highlightthickness=1, highlightbackground=self.MUTED,
                              highlightcolor=self.ACCENT)
        self.entry.pack(side="left", fill="x", expand=True, ipady=3)
        self.entry.bind("<Return>", self._on_whisper)
        self._wire_button(whisper, "SAY", self._on_whisper, width=5).pack(side="left", padx=(4, 0))

        foot = tk.Frame(self, bg=self.BG)
        foot.pack(fill="x", padx=8, pady=(2, 8))
        for text, cmd in (("RENAME", self.app.rename), ("STARTUP", self.app.toggle_startup),
                          ("FOLDER", self.app.open_save_folder), ("QUIT", self.app.quit_pet)):
            self._wire_button(foot, text, cmd, width=8, size=7, bold=False).pack(side="left", padx=2)
        self.lbl_start = tk.Label(foot, text="", bg=self.BG, fg=self.MUTED, font=self.FONT_SM)
        self.lbl_start.pack(side="right")
        try:
            import vex_plugins
            extra_items = vex_plugins.menu_items()
        except Exception:
            extra_items = []
        if extra_items:
            plug = tk.Frame(self, bg=self.BG)
            plug.pack(fill="x", padx=8, pady=(0, 6))
            for row in extra_items[:6]:
                handler = row.get("handler")

                def _plugin_click(fn=handler) -> None:
                    try:
                        result = fn() if fn else None
                    except Exception:
                        return
                    text = result if isinstance(result, str) else ""
                    if text:
                        try:
                            self.app.show_bubble(text)
                        except Exception:
                            try:
                                self.set_meta(text)
                            except Exception:
                                pass

                self._wire_button(plug, str(row.get("label") or "PLUGIN"), _plugin_click, width=10, size=7, bold=False).pack(side="left", padx=2)

    def _paint_header(self) -> None:
        self.hdr.delete("all")
        w = int(self.hdr.winfo_reqwidth() or 340)
        # Faint scanlines + a title rule.
        for y in range(0, 16, 2):
            self.hdr.create_line(0, y, w, y, fill="#052010")
        phase = self._crt_phase % 16
        self.hdr.create_line(0, phase, w, phase, fill="#0d3d1c")
        self.hdr.create_text(8, 8, text="┌─ VEX / PHOSPHOR ─", fill=self.ACCENT,
                             font=self.FONT_SM, anchor="w")

    def crt_step(self) -> None:
        """One phosphor flicker; driven from the pet's main tick while the menu is open."""
        if not self.winfo_ismapped():
            return
        self._crt_phase = (self._crt_phase + 1) % 16
        # Very cheap flicker: title and border dip one shade every other tick.
        hot = self._crt_phase % 2 == 0
        fg = self.HOT if hot else self.ACCENT
        self.configure(highlightbackground=fg)
        try:
            self.lbl_title.configure(fg=fg)
            self._paint_header()
        except tk.TclError:
            return

    def _crt_tick(self) -> None:
        # Kept for compatibility; the main tick now pumps crt_step when the menu is open.
        self._crt_after = None
        self.crt_step()

    def _on_whisper(self, _event=None) -> None:
        text = self.entry.get().strip()
        if not text:
            return
        self.entry.delete(0, "end")
        self.app.whisper(text)

    def _seed_transcript(self) -> None:
        try:
            hist = cloud._load_history()
        except Exception:
            hist = []
        if not hist:
            self.append_chat("meta", "Say something. Offline brain is always on; Groq is used if a user key is set.")
            return
        for msg in hist[-8:]:
            if msg.get("role") == "user":
                self.append_chat("you", msg.get("content") or "")
            else:
                self.append_chat("vex", msg.get("content") or "")

    def _transcript_at_bottom(self, slop: float = 0.05) -> bool:
        try:
            _first, last = self.transcript.yview()
        except tk.TclError:
            return True
        return last >= (1.0 - slop)

    def append_chat(self, who: str, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        stick = self._transcript_at_bottom()
        self.transcript.configure(state="normal")
        if who == "you":
            self.transcript.insert("end", "> ", "user")
            self.transcript.insert("end", text + "\n", "user")
        elif who == "meta":
            self.transcript.insert("end", text + "\n", "meta")
        else:
            name = (self.app.state.get("name") if self.app.state else None) or "Vex"
            self.transcript.insert("end", f"{name}: ", "vex")
            self.transcript.insert("end", text + "\n", "vex")
        if stick:
            self.transcript.see("end")
        self.transcript.configure(state="disabled")
        self.trim_transcript()

    def trim_transcript(self, max_lines: int = 200) -> None:
        """Drop oldest transcript lines so the widget cannot grow without bound."""
        try:
            cap = max(40, int(max_lines))
            end_idx = int(float(self.transcript.index("end-1c").split(".")[0]))
            if end_idx <= cap:
                return
            cut = end_idx - cap
            stick = self._transcript_at_bottom()
            self.transcript.configure(state="normal")
            self.transcript.delete("1.0", f"{cut + 1}.0")
            if stick:
                self.transcript.see("end")
            self.transcript.configure(state="disabled")
        except Exception:
            try:
                self.transcript.configure(state="disabled")
            except Exception:
                pass

    def set_meta(self, text: str) -> None:
        stick = self._transcript_at_bottom()
        self.transcript.configure(state="normal")
        try:
            last = self.transcript.get("end-2l", "end-1l")
        except tk.TclError:
            last = ""
        if last.strip().endswith("…") or last.startswith("thinking") or last.startswith("tool:") or last.startswith("using "):
            self.transcript.delete("end-2l", "end-1l")
        self.transcript.insert("end", (text or "") + "\n", "meta")
        if stick:
            self.transcript.see("end")
        self.transcript.configure(state="disabled")

    def replace_status_with_vex(self, text: str) -> None:
        self.transcript.configure(state="normal")
        try:
            last = self.transcript.get("end-2l", "end-1l")
        except tk.TclError:
            last = ""
        if last.strip().endswith("…") or last.startswith("thinking") or last.startswith("tool:") or last.startswith("using ") or last.startswith("cloud "):
            self.transcript.delete("end-2l", "end-1l")
        self.transcript.configure(state="disabled")
        self.append_chat("vex", text)

    def refresh(self) -> None:
        s = self.app.state
        name = (s.get("name") or "Vex").upper()
        stage = st.STAGE_LABELS.get(s.get("stage") or "kit", "Imp Kit")
        hours = st.age_hours(s)
        if hours < 24:
            age = f"{int(hours)}h"
        else:
            age = f"{int(hours / 24)}d"
        tag = "  [DREAMING]" if s.get("sleeping") else ""
        self.lbl_title.configure(text=f"{name}{tag}")
        pref = self.app.mind.preferred_action()
        self.lbl_stage.configure(text=f"{stage}  ·  {age}  ·  GEN {int(s.get('generation') or 1)}  ·  LIKES {pref}")
        self.lbl_brain.configure(text="BRAIN: " + cloud.brain_status().upper())
        self.refresh_ticker()
        for key, lbl in self.bars.items():
            val = max(0.0, min(100.0, float(s.get(key) or 0)))
            filled = int(round(16 * val / 100.0))
            bar = "[" + "#" * filled + "-" * (16 - filled) + "]"
            lbl.configure(text=f"{key[:3].upper()} {bar} {int(val):3d}")
        self.lbl_start.configure(text="STARTUP: ON" if startup_enabled() else "STARTUP: OFF")
        try:
            import vex_voice
            if hasattr(self, "btn_talk"):
                if not vex_voice.is_enabled(getattr(self.app, "memory_store", None)):
                    label = "VOICE"
                elif vex_voice.indicator() == "loading":
                    label = "LOAD"
                elif vex_voice.listening() or vex_voice.indicator() == "listening":
                    left = int(vex_voice.listen_remaining() + 0.49)
                    label = f"STOP {left:>2d}s" if left > 0 else "STOP"
                else:
                    label = "TALK"
                self.btn_talk.configure(text=label)
        except Exception:
            pass

    def refresh_ticker(self) -> None:
        try:
            text = tools.format_ticker(tools.cached_health())
        except Exception:
            text = "CPU --  RAM --  DSK --  BAT --  UP --"
        try:
            self.lbl_health.configure(text=text)
        except tk.TclError:
            pass
        self.refresh_desk_cards()

    def refresh_desk_cards(self) -> None:
        store = getattr(self.app, "memory_store", None)
        try:
            import vex_desk
            brief = vex_desk.build_brief(store, self.app)
            self.lbl_resume.configure(text=(brief.get("text") or "").strip())
        except Exception:
            try:
                self.lbl_resume.configure(text="")
            except tk.TclError:
                pass
        try:
            import vex_digest
            payload = vex_digest.payload(store)
            self.lbl_digest.configure(text=(payload.get("text") or "").strip())
        except Exception:
            try:
                self.lbl_digest.configure(text="")
            except tk.TclError:
                pass
        try:
            import vex_daily
            daily = (vex_daily.current_text(store) or "").strip()
            self.lbl_daily.configure(text=daily)
        except Exception:
            try:
                self.lbl_daily.configure(text="")
            except tk.TclError:
                pass
        try:
            import vex_watchman
            alert = vex_watchman.current_alert(queried=False)
            if alert and alert.get("text"):
                if not self.watchman_frame.winfo_ismapped():
                    self.watchman_frame.pack(fill="x", padx=10, pady=(0, 4), after=self.lbl_daily)
                self.lbl_watchman.configure(text="WATCHMAN: " + str(alert.get("text")))
                # Hide Approve Close when the process is protected (should already be filtered).
                try:
                    if alert.get("can_close"):
                        self.btn_watchman_close.pack(side="left", padx=(0, 4))
                    else:
                        self.btn_watchman_close.pack_forget()
                except tk.TclError:
                    pass
            else:
                if self.watchman_frame.winfo_ismapped():
                    self.watchman_frame.pack_forget()
                self.lbl_watchman.configure(text="")
        except Exception:
            try:
                self.watchman_frame.pack_forget()
            except tk.TclError:
                pass

    def _on_watchman_close(self) -> None:
        try:
            import vex_watchman
            alert = vex_watchman.current_alert(queried=True) or {}
            r = vex_watchman.approve_close(str(alert.get("id") or ""), actor="operator")
            if self.app:
                self.append_chat("meta", r.get("message") or r.get("reason") or "done")
        except Exception:
            pass
        self.refresh_desk_cards()

    def _on_watchman_dismiss(self) -> None:
        try:
            import vex_watchman
            alert = vex_watchman.current_alert(queried=True) or {}
            r = vex_watchman.dismiss(str(alert.get("id") or ""), actor="operator")
            if self.app:
                self.append_chat("meta", r.get("message") or r.get("reason") or "dismissed")
        except Exception:
            pass
        self.refresh_desk_cards()

    def place_near_pet(self) -> None:
        self.update_idletasks()
        mw = max(self.winfo_reqwidth() or 340, 340)
        mh = max(self.winfo_reqheight() or 500, 500)
        px, py = self.app.root.winfo_x(), self.app.root.winfo_y()
        left, top, right, bottom = work_area()
        x = px + WIN_W // 2 - mw // 2
        y = py - mh - 6
        if y < top:
            y = py + WIN_H + 6
        x = min(max(left + 4, x), right - mw - 4)
        y = min(max(top + 4, y), bottom - mh - 4)
        self.geometry(f"{mw}x{mh}+{int(x)}+{int(y)}")

    def show(self) -> None:
        self.refresh()
        self.place_near_pet()
        self.deiconify()
        self.attributes("-topmost", True)
        self.lift()
        try:
            self.app.nudge_health_poll()
        except Exception:
            pass

    def hide(self) -> None:
        if self._crt_after is not None:
            try:
                self.after_cancel(self._crt_after)
            except Exception:
                pass
            self._crt_after = None
        self.withdraw()


class PetApp:
    def __init__(self) -> None:
        self.state, repaired = st.load_state()
        self.mind = Mind()
        self.memory_store = None
        self.governor = None
        self._last_metric_at = 0.0
        try:
            import vex_memory
            import vex_governor
            self.memory_store = vex_memory.open_store()
            self.memory_store.migrate_legacy()
            try:
                import vex_movement
                vex_movement.load_persisted(self.memory_store)
            except Exception:
                pass
            vex_memory.ingest_once()
            vex_memory.checkpoint()
            self.governor = vex_governor.Governor(self.memory_store)
            self.governor.apply_to_mind(self.mind)
        except Exception:
            append_crash("memory-init", traceback.format_exc())
        self.mind.observe_habit("open")
        if "birth" in repaired:
            line = brain.pick("birth")
            self.state["last_line"] = line
            self.mind._remember("birth", line, 0.7, "birth")
            self.mind.save()
            st.persist(self.state)

        self.pose = "sleep" if self.state.get("sleeping") else "sit"
        self.facing = 1
        try:
            import vex_movement
            self.stalk = vex_movement.StalkMachine()
        except Exception:
            self.stalk = None
        self.t0 = time.time()
        self.blink_until = 0.0
        self.bubble_until = time.time() + 6
        self.behavior_until = time.time() + random.uniform(4, 10)
        self.vx = 0.0
        self.vy = 0.0
        self.dragging = False
        self.drag_moved = False
        self.drag_off = (0, 0)
        self._drag_samples: list = []
        self._stroke_samples: list = []
        self._stroke_cooldown = 0.0
        self._click_job = None
        self._talk_press = False
        self._sparkles: list = []
        self._silk_win = None
        self._laser_win = None
        self._play_body = None
        try:
            import vex_play
            self._play_body = vex_play.Body()
            self.laser = vex_play.Laser()
        except Exception:
            self.laser = None
        self.menu_open = False
        self._last_input_at = time.time()
        self._power_mode = "normal"
        self._skip_anim = False
        self._tick_after = None
        self._decay_after = None
        self._save_after = None
        self._chatter_after = None
        self._dream_after = None
        self._health_after = None
        self._health_busy = False
        self._health_seeded = False
        self._watchman_after = None
        self.last_frame_cmds = None
        self._photo = None
        self.play_until = 0.0
        self.eat_until = 0.0
        self.pet_until = 0.0
        self.talk_until = 0.0
        self.tools_until = 0.0
        self._chat_busy = False
        self._dream_busy = False
        self._dreaming_until = 0.0
        self._sleep_started_at = time.time() if self.state.get("sleeping") else 0.0

        self.root = tk.Tk()
        bind_tk_crash_log(self.root)
        work_area._probe = self.root
        self.root.title(self.state.get("name") or "Vex")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        try:
            self.root.attributes("-transparentcolor", TRANS)
        except tk.TclError:
            pass
        self.root.configure(bg=TRANS)
        self.root.geometry(f"{WIN_W}x{WIN_H}+0+0")
        self.canvas = tk.Canvas(self.root, width=WIN_W, height=WIN_H, bg=TRANS,
                                highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        art.prepare(self.root)
        try:
            import vex_plugins
            vex_plugins.load_plugins()
        except Exception:
            pass
        self.menu = Menu(self)

        self.canvas.bind("<ButtonPress-1>", self.on_press)
        self.canvas.bind("<B1-Motion>", self.on_drag)
        self.canvas.bind("<ButtonRelease-1>", self.on_release)
        self.canvas.bind("<Double-Button-1>", self.on_double)
        self.canvas.bind("<Motion>", self.on_hover)
        self.canvas.bind("<ButtonPress-3>", self.on_right)
        self.root.bind("<Escape>", lambda e: self.toggle_menu() if self.menu_open else None)
        self.root.protocol("WM_DELETE_WINDOW", self.quit_pet)

        self._place_initial()
        self.root.after(20, self._after_map)
        self.menu.withdraw()
        self.redraw(force=True)
        now = time.time()
        self._tick_t = now
        self._next_reminders = now + 1.0
        self._next_decay = now + 15.0
        self._next_save = now + 30.0
        self._next_chatter = now + random.uniform(20, 40)
        self._next_dream = now + 8.0
        self._next_health = now + 0.4
        self._next_watchman = now + 2.5
        self._next_checkpoint = now + 180.0
        self._next_trim = now + 60.0
        self._next_draft_pump = now + 8.0
        try:
            import vex_memdiag
            self._next_memdiag = now + (vex_memdiag.next_delay(first=True) if vex_memdiag.enabled() else 86400.0)
        except Exception:
            self._next_memdiag = now + 86400.0
        self._next_crt = now + 0.22
        self._next_clipboard = now + 2.0
        self._next_voice = now + 30.0
        self._next_b34 = now + 45.0
        self._next_ltm = now + 90.0
        self._ltm_busy = False
        self._next_plugins = now + 5.0
        self._next_backup = now + 60.0
        self._draft_pump_busy = False
        try:
            import vex_budget
            def _budget_line(text: str) -> None:
                line = (text or "").strip()
                if not line:
                    return
                try:
                    import cloud as _cloud
                    _cloud.append_notice(line)
                except Exception:
                    pass
                def post() -> None:
                    try:
                        if self.menu_open and hasattr(self, "menu"):
                            self.menu.append_chat("meta", line)
                    except Exception:
                        pass
                    try:
                        self.show_bubble(line)
                    except Exception:
                        pass
                try:
                    self.root.after(0, post)
                except Exception:
                    pass
            vex_budget.register_notifier(_budget_line)
        except Exception:
            pass
        try:
            import vex_voice
            vex_voice.attach(self)
        except Exception:
            pass
        self._schedule_tick()
        self.phone_server = phone_link.start(self)
        self.phone_tunnel = None
        self.tunnel_base = ""
        self.tunnel_status = "off"
        if self.phone_server:
            try:
                port = int(self.phone_server.server_address[1])
                if os.name == "nt":
                    self.phone_server.firewall_status = (
                        "present" if phone_link.firewall_rule_present(port) else "needs-approval"
                    )
                self.phone_tunnel = phone_link.start_tunnel(self, port)
            except Exception:
                self.tunnel_status = "error"
        if "--dream-now" in sys.argv:
            self.state["sleeping"] = True
            self.pose = "sleep"
            self._sleep_started_at = time.time() - 10
            self.root.after(900, self._start_dream)
        if "--show-menu" in sys.argv:
            self.root.after(600, self._force_show_menu)
        if self.state.get("last_line") and "--dream-now" not in sys.argv:
            self.show_bubble(self.state["last_line"])

    def _after_map(self) -> None:
        try:
            self.root.update_idletasks()
            hwnd = self.root.winfo_id()
            apply_no_activate(hwnd)
            self.root.attributes("-topmost", True)
            self.root.lift()
            self.menu.withdraw()
        except Exception:
            pass
        try:
            import vex_proposals
            vex_proposals.healthcheck_after_restart()
        except Exception:
            pass
        try:
            import vex_play
            if vex_play.play_enabled("file_feed"):
                vex_play.attach_file_drop(self.root, self._on_file_drop)
        except Exception:
            pass

    def _place_initial(self) -> None:
        left, top, right, bottom = work_area()
        ground = bottom - WIN_H
        x, y = self.state.get("pos_x"), self.state.get("pos_y")
        if x is None or y is None:
            x = right - WIN_W - 40
            y = ground
        x = min(max(left, int(x)), right - WIN_W)
        # Snap to the floor on launch unless they were clearly mid-drag last time.
        if y is None or abs(int(y) - ground) < 80:
            y = ground
        else:
            y = min(max(top, int(y)), ground)
        self.root.geometry(f"{WIN_W}x{WIN_H}+{int(x)}+{int(y)}")

    def ground_y(self) -> int:
        _l, _t, _r, bottom = work_area()
        return bottom - WIN_H

    def pos(self) -> tuple[int, int]:
        return self.root.winfo_x(), self.root.winfo_y()

    def move_to(self, x: int, y: int) -> None:
        left, top, right, bottom = work_area()
        x = min(max(left, int(x)), right - WIN_W)
        y = min(max(top, int(y)), bottom - WIN_H)
        self.root.geometry(f"{WIN_W}x{WIN_H}+{x}+{y}")
        self.state["pos_x"] = x
        self.state["pos_y"] = y

    def _batch34_tick(self) -> None:
        """Batch 34: cheap once-a-minute checks. Heavy work goes off-thread."""
        store = getattr(self, "memory_store", None)
        if store is None:
            return
        try:
            import vex_briefing
            vex_briefing.maybe_run(store)
        except Exception:
            pass
        try:
            import vex_routines
            for r in vex_routines.due_time_routines(store):
                out = vex_routines.run(self, r.get("id"))
                line = (out.get("message") or "")[:300]
                if line:
                    self.show_bubble(line)
        except Exception:
            pass

    def _batch34_maintenance(self) -> None:
        """Batch 34: memory-index sync + routine detection on a daemon thread."""
        store = getattr(self, "memory_store", None)
        if store is None or getattr(self, "_ltm_busy", False):
            return
        self._ltm_busy = True

        def work() -> None:
            try:
                import vex_ltm
                vex_ltm.sync(store)
                vex_ltm.warm_cache(store)
            except Exception:
                pass
            try:
                import vex_routines
                vex_routines.propose_from_log(store)
            except Exception:
                pass
            finally:
                self._ltm_busy = False

        threading.Thread(target=work, name="vex-ltm-sync", daemon=True).start()

    def show_bubble(self, text: str) -> None:
        self.state["last_line"] = text
        self.bubble_until = time.time() + 5.5
        if not self.state.get("sleeping") and not getattr(self, "_chat_busy", False):
            self.talk_until = time.time() + 2.4
        if self.menu_open:
            self.menu.refresh()
        self.redraw(force=True)

    def current_pose(self) -> str:
        now = time.time()
        if self.dragging and self.drag_moved:
            return "fall"
        if self.state.get("sleeping"):
            return "sleep"
        if now < float(getattr(self, "eat_until", 0) or 0):
            return "eat"
        if now < float(getattr(self, "pet_until", 0) or 0):
            return "pet"
        if now < float(getattr(self, "tools_until", 0) or 0):
            return "tools"
        if getattr(self, "_chat_busy", False):
            return "think"
        if now < float(getattr(self, "talk_until", 0) or 0):
            return "talk"
        try:
            import vex_voice
            if vex_voice.listening() or vex_voice.indicator() == "listening":
                return "talk"
        except Exception:
            pass
        if now < self.play_until:
            return "play"
        energy = float(self.state.get("energy") or 50)
        hunger = float(self.state.get("hunger") or 50)
        mood = float(self.state.get("mood") or 50)
        moving = self.pose in ("walk", "hover", "float", "crouch", "leap", "land")
        if self.pose in ("crouch", "leap", "land", "float"):
            return self.pose if self.pose in art.FRAME_COUNTS else ("hover" if self.pose == "float" else self.pose)
        try:
            import vex_movement
            if vex_movement.is_zero_g(getattr(self, "stalk", None)):
                return "float" if "float" in art.FRAME_COUNTS else "hover"
        except Exception:
            pass
        if energy < 16:
            return "tired"
        if hunger < 20:
            return "hungry"
        if mood < 26:
            return "threat"
        if mood > 84 and not moving:
            return "play"
        if moving:
            return self.pose if self.pose in ("walk", "hover", "float") else "walk"
        return self.pose if self.pose in art.FRAME_COUNTS else "sit"

    def redraw(self, force: bool = False) -> None:
        t = time.time() - self.t0
        pose = self.current_pose()
        blink = time.time() < self.blink_until
        # Occasional blinks while sitting / walking.
        if pose in ("sit", "walk", "hover", "tired", "think") and not blink and random.random() < 0.01:
            self.blink_until = time.time() + 0.14
            blink = True
        withered = st.is_withered(self.state)
        stage = self.state.get("stage") or "kit"
        # Skip a full redraw if nothing changed (frames are already blits).
        zz = pose == "sleep" or time.time() < self._dreaming_until
        zz_phase = (int(t * 3) % 5, int(t * 4) % 3) if zz else None
        sparkle_n = len(self._sparkles) if self._sparkles else 0
        tint = ""
        try:
            import vex_movement
            tint = vex_movement.eye_tint(sleeping=bool(self.state.get("sleeping")))
        except Exception:
            tint = ""
        voice_ind = ""
        listen_pulse = -1
        try:
            import vex_voice
            state = vex_voice.indicator()
            if state in {"loading", "listening"}:
                stt = vex_voice.listen_status()
                voice_ind = (stt.get("label") or vex_voice.indicator_label()
                             or ("loading voice…" if state == "loading" else "listening…"))
                if state == "listening":
                    listen_pulse = int(t * 8) % 8
        except Exception:
            voice_ind = ""
        sig = (pose, art.frame_index(pose, t), self.facing, blink, withered, stage,
               zz_phase, sparkle_n, tint or "", voice_ind, listen_pulse,
               self.state.get("last_line") if time.time() < self.bubble_until else "")
        if not force and sig == self.last_frame_cmds:
            return
        self.last_frame_cmds = sig
        self.canvas.delete("all")
        if time.time() < self.bubble_until and self.state.get("last_line"):
            self._draw_bubble(self.state["last_line"], dreaming=zz)
        self._photo = art.draw_pet(
            self.canvas, (0, BUBBLE_H),
            stage=stage, pose=pose, t=t, facing=self.facing,
            withered=withered, blink=blink, tag="fox", tint=tint,
        )
        if self._sparkles:
            self._draw_sparkles()
        if zz:
            self._draw_zz(t)
        if listen_pulse >= 0:
            self._draw_listen_pulse(t, tint)
        if voice_ind:
            self.canvas.create_text(
                WIN_W // 2, WIN_H - 10,
                text=voice_ind, fill="#ff3a2e",
                font=("Consolas", 7, "bold"), tags="voice",
            )

    def _draw_bubble(self, text: str, dreaming: bool = False) -> None:
        text = (text or "")[:90]
        if dreaming:
            fill, outline, fg = "#000000", "#33ff66", "#33ff66"
            font = ("Consolas", 7)
        else:
            # Waking speech stays on the pet's red accent; sprite art is unchanged.
            fill, outline, fg = "#120e18", "#ff3a2e", "#efe6f8"
            font = ("Segoe UI", 8)
        self.canvas.create_rectangle(8, 6, WIN_W - 8, BUBBLE_H - 6, fill=fill, outline=outline, width=1)
        self.canvas.create_text(
            WIN_W // 2, (BUBBLE_H - 4) // 2,
            text=text, fill=fg, font=font,
            width=WIN_W - 24, justify="center",
        )

    def _draw_listen_pulse(self, t: float, tint: str = "") -> None:
        """Cheap canvas ring over the eye cluster — no new sprite frames."""
        cx = WIN_W // 2
        cy = BUBBLE_H + 58
        phase = 0.5 + 0.5 * math.sin(t * 2.0 * math.pi * 1.35)
        rx = 30 + 6 * phase
        ry = 20 + 4 * phase
        color = "#ff3a2e" if tint else "#39FF6A"
        try:
            self.canvas.create_oval(
                cx - rx, cy - ry, cx + rx, cy + ry,
                outline=color, width=2, tags="listen-pulse",
            )
        except Exception:
            pass

    def _draw_zz(self, t: float) -> None:
        # Floating zZ over the sprite. Cheap canvas text, no extra frames.
        for i, ch in enumerate("zZz"):
            ox = 148 + i * 11 + 3.5 * (1 if i % 2 == 0 else -1) * (0.6 + 0.4 * ((int(t * 4) + i) % 3))
            oy = BUBBLE_H + 18 + i * 9 - (int(t * 3 + i) % 5)
            self.canvas.create_text(ox, oy, text=ch, fill="#33ff66",
                                    font=("Consolas", 8 + i, "bold"), tags="zz")

    def _schedule_tick(self) -> None:
        pose = self.current_pose()
        try:
            import vex_movement
            delay = vex_movement.base_tick_delay(pose, dragging=bool(self.dragging))
        except Exception:
            if pose in ("walk", "play", "fall", "eat", "think", "talk", "tools", "crouch", "leap", "land") or self.dragging:
                delay = 80
            elif pose in ("hover", "pet", "threat", "hungry"):
                delay = 160
            elif pose == "sleep":
                delay = 400
            else:
                delay = 250
        try:
            import vex_triggers
            import tools as _tools
            scale = vex_triggers.battery_intensity(_tools.cached_health()).get("tick_multiplier") or 1.0
            try:
                import vex_movement
                health = _tools.cached_health() or {}
                delay = vex_movement.scale_tick_delay(
                    delay,
                    getattr(getattr(self, "stalk", None), "state", "") or "",
                    scale,
                    erratic=vex_movement.is_erratic(),
                    cpu_high=vex_movement.cpu_is_high(health),
                    sleeping=bool(self.state.get("sleeping")),
                )
            except Exception:
                delay = int(delay * max(1.0, float(scale)))
        except Exception:
            pass
        try:
            import vex_power
            import tools as _pwr_tools
            flags = vex_power.window_flags(self.root)
            pose = self.current_pose()
            active = bool(self.dragging) or pose in (
                "walk", "play", "fall", "eat", "think", "talk", "tools",
                "crouch", "leap", "land",
            )
            decision = vex_power.decide(
                delay,
                hidden=flags["hidden"],
                minimised=flags["minimised"],
                health=_pwr_tools.cached_health(),
                last_input_at=getattr(self, "_last_input_at", None),
                menu_open=bool(self.menu_open),
                sleeping=bool(self.state.get("sleeping")),
                active=active,
            )
            delay = int(decision["delay_ms"])
            self._power_mode = decision["mode"]
            self._skip_anim = bool(decision["skip_anim"])
            try:
                import vex_corestats
                vex_corestats.open_stats(getattr(self, "memory_store", None)).set_power_mode(decision["mode"])
            except Exception:
                pass
        except Exception:
            self._skip_anim = False
        self._tick_after = self.root.after(delay, self._on_tick)

    def _bring_forward(self) -> None:
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.focus_force()
        except Exception:
            pass
        try:
            self._force_show_menu()
        except Exception:
            pass

    def _on_tick(self) -> None:
        self._tick_after = None
        now = time.time()
        prev = getattr(self, "_tick_t", None)
        self._tick_t = now
        # Use real elapsed time so a slower idle tick does not change gait speed.
        dt = 0.08 if prev is None else max(0.016, min(now - prev, 0.35))
        try:
            if consume_show_request():
                self._bring_forward()
            if getattr(self, "_skip_anim", False):
                try:
                    import vex_corestats
                    vex_corestats.open_stats(getattr(self, "memory_store", None)).note_skip(hidden=True)
                except Exception:
                    pass
                self._pump_scheduled(now)
            else:
                self._step_behavior(dt=dt)
                self.redraw()
                # Reassert so the pet stays above ordinary windows (and wins
                # back z-order if another topmost app briefly covered it).
                if int(now * 5) % 10 == 0:
                    try:
                        self.root.attributes("-topmost", True)
                    except Exception:
                        pass
                self._pump_scheduled(now)
        finally:
            self._schedule_tick()

    def _step_behavior(self, dt: float = 0.08) -> None:
        if self.dragging:
            return
        now = time.time()
        if self._step_play(now):
            return
        x, y = self.pos()
        ground = self.ground_y()
        stalk = getattr(self, "stalk", None)
        # Floor gravity is only a fallback when the swim controller is absent.
        # With stalking/swimming on, he floats in the work area instead of
        # being pulled back to the taskbar.
        if stalk is None and y < ground - 2 and now >= self.play_until:
            self.pose = "fall"
            self.vy = min(18, self.vy + 1.6)
            self.move_to(x, min(ground, y + int(self.vy)))
            if self.pos()[1] >= ground - 1:
                self.vy = 0
                self.pose = "sit"
                self.behavior_until = now + random.uniform(3, 8)
            return
        if y > ground:
            self.move_to(x, ground)
            y = ground

        self._maybe_auto_sleep(now)

        if now < self.play_until and stalk is None:
            self.move_to(x + int(3 * self.facing), ground)
            return

        self._step_stalk(now, x, ground, dt=dt)

    def _step_stalk(self, now: float, x: int, ground: int, dt: float = 0.08) -> None:
        """Weightless swim + Portia-like stalking. Never grabs the pointer; stays in the work area."""
        stalk = getattr(self, "stalk", None)
        if stalk is None:
            if now >= self.behavior_until:
                self._pick_next_behavior()
            return
        try:
            cx = int(self.root.winfo_pointerx())
            cy = int(self.root.winfo_pointery())
        except Exception:
            cx, cy = x + 80 * self.facing, ground
        left, top, right, bottom = work_area()
        intensity = 1.0
        cpu_high = False
        try:
            import vex_triggers
            import tools as _tools
            health = _tools.cached_health()
            intensity = float(vex_triggers.battery_intensity(health).get("tick_multiplier") or 1.0)
            try:
                import vex_movement
                cpu_high = vex_movement.cpu_is_high(health)
            except Exception:
                cpu_high = False
        except Exception:
            pass
        step = stalk.step(
            now=now, x=x, y=self.pos()[1], ground=ground,
            cursor=(cx, cy), bounds=(left, top, right, bottom),
            win_w=WIN_W, win_h=WIN_H, intensity=intensity, dt=dt,
            sleeping=bool(self.state.get("sleeping")),
            dragging=bool(self.dragging),
            energy=float(self.state.get("energy") or 50),
            cpu_high=cpu_high,
        )
        self.facing = step.facing or self.facing
        self.pose = step.pose
        # Jitter is visual-only inside the sprite; the window stays put except for real movement.
        self.move_to(step.x, step.y)

    def _pick_next_behavior(self) -> None:
        now = time.time()
        energy = float(self.state.get("energy") or 50)
        hunger = float(self.state.get("hunger") or 50)
        tone = self.mind.style_hint()
        # Tired or withered pets mostly sit.
        if energy < 18 or hunger < 12 or st.is_withered(self.state):
            self.pose = "sit"
            self.behavior_until = now + random.uniform(8, 16)
            return
        walk_p = 0.45 + 0.25 * tone.get("mischief", 0.5) + 0.15 * self.mind.data["traits"].get("novelty", 0.5)
        if energy < 35:
            walk_p -= 0.2
        if random.random() < walk_p:
            self.pose = "walk"
            if random.random() < 0.3:
                self.facing = -self.facing
            self.behavior_until = now + random.uniform(3.5, 10)
        elif random.random() < 0.28:
            self.pose = "hover"
            if random.random() < 0.25:
                self.facing = -self.facing
            self.behavior_until = now + random.uniform(5, 14)
        else:
            self.pose = "sit"
            self.behavior_until = now + random.uniform(5, 16)

    def on_press(self, event) -> None:
        self._last_input_at = time.time()
        try:
            import vex_voice
            if vex_voice.is_enabled(getattr(self, "memory_store", None)) and vex_voice.click_is_talk(event):
                self._talk_press = True
                self.dragging = False
                self.drag_moved = False
                result = vex_voice.start_listen(self, mode="ptt")
                if not result.get("ok") and result.get("message"):
                    self.show_bubble(result["message"])
                return
        except Exception:
            pass
        self._talk_press = False
        self.dragging = True
        self.drag_moved = False
        self.drag_off = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())
        self.vy = 0
        now = time.time()
        x, y = self.pos()
        self._drag_samples = [(now, x, y)]
        # A drag cancels silk/fling mid-flight.
        if self._play_body is not None:
            self._play_body.mode = "idle"
            self._hide_silk()

    def on_drag(self, event) -> None:
        if not self.dragging:
            return
        nx = event.x_root - self.drag_off[0]
        ny = event.y_root - self.drag_off[1]
        cx, cy = self.pos()
        if abs(nx - cx) + abs(ny - cy) > 6:
            self.drag_moved = True
        self.move_to(nx, ny)
        self._drag_samples.append((time.time(), *self.pos()))
        if len(self._drag_samples) > 24:
            self._drag_samples = self._drag_samples[-24:]
        if self.menu_open:
            self.menu.place_near_pet()

    def on_release(self, event) -> None:
        if getattr(self, "_talk_press", False):
            self._talk_press = False
            try:
                import vex_voice
                vex_voice.stop_listen()
            except Exception:
                pass
            return
        moved = self.drag_moved
        self.dragging = False
        self.drag_moved = False
        if moved:
            self._release_drag()
            return
        # Delay the menu so a double-click can boop instead.
        if self._click_job is not None:
            try:
                self.root.after_cancel(self._click_job)
            except Exception:
                pass
        self._click_job = self.root.after(230, self._lonely_click)

    def _lonely_click(self) -> None:
        self._click_job = None
        self.toggle_menu()

    def on_double(self, event) -> None:
        if self._click_job is not None:
            try:
                self.root.after_cancel(self._click_job)
            except Exception:
                pass
            self._click_job = None
        self._boop()

    def on_hover(self, event) -> None:
        if self.dragging or self.state.get("sleeping"):
            return
        try:
            import vex_play
            if not vex_play.play_enabled("petting"):
                return
        except Exception:
            return
        now = time.time()
        self._stroke_samples.append((now, event.x_root, event.y_root))
        cutoff = now - 0.8
        self._stroke_samples = [s for s in self._stroke_samples if s[0] >= cutoff]
        if now < self._stroke_cooldown:
            return
        kind = __import__("vex_play").classify_stroke(self._stroke_samples)
        if not kind:
            return
        self._stroke_cooldown = now + (1.8 if kind == "pet" else 1.2)
        self._stroke_samples = []
        if kind == "pet":
            self._purr()
        else:
            self._tickle()

    def on_right(self, event) -> None:
        # Right-click also opens the menu (same small panel, with Quit etc.).
        if not self.menu_open:
            self.toggle_menu()

    def _release_drag(self) -> None:
        import vex_play
        x, y = self.pos()
        vx, vy = vex_play.release_velocity(self._drag_samples)
        self._drag_samples = []
        self.mind.reinforce("drag", True, self.state)
        ground = self.ground_y()
        bounds = work_area()
        body = self._play_body
        if body is None:
            self.pose = "fall"
            if random.random() < 0.4:
                self.show_bubble(brain.pick("drag"))
            return
        body.x, body.y = float(x), float(y)
        body.vx, body.vy = vx, vy
        # Silk if dropped near the top, or occasionally after a long drop.
        if vex_play.play_enabled("silk") and (
            vex_play.near_top(y, bounds) or (y < ground - 80 and random.random() < 0.18)
        ):
            vex_play.start_silk(body, bounds, WIN_W, ground)
            self.pose = "hover"
            self.show_bubble(brain.pick("silk"))
            vex_play.apply_stat_boost(self.state, mood=2, energy=-1)
            return
        if vex_play.play_enabled("fling") and vex_play.should_fling(vx, vy):
            body.mode = "fling"
            self.pose = "leap" if vy < 0 else "fall"
            self.facing = 1 if vx >= 0 else -1
            self.show_bubble(brain.pick("fling"))
            vex_play.apply_stat_boost(self.state, mood=3, energy=-2)
            return
        self.pose = "fall"
        self.vy = max(self.vy, 2)
        if random.random() < 0.4:
            self.show_bubble(brain.pick("drag"))

    def _step_play(self, now: float) -> bool:
        """Run fling/silk/laser/window physics. True = skip the usual stalk tick."""
        try:
            import vex_play
        except Exception:
            return False
        body = self._play_body
        x, y = self.pos()
        ground = self.ground_y()
        bounds = work_area()
        dt = 0.08
        # Laser follow (click-through), even while stalking.
        if getattr(self, "laser", None) is not None and self.laser.active(now):
            self._laser_follow()
        else:
            self._laser_hide()
        if body is None:
            return False
        if body.mode == "fling" and vex_play.play_enabled("fling"):
            body.x, body.y = float(x), float(y)
            step = vex_play.fling_step(body, dt, bounds, WIN_W, WIN_H, ground)
            self.pose = step.pose
            if step.vx:
                self.facing = 1 if step.vx >= 0 else -1
            self.move_to(step.x, step.y)
            if step.landed:
                self.pose = "land"
                self.show_bubble(brain.pick("land"))
                vex_play.apply_stat_boost(self.state, mood=2, energy=-1)
            return True
        if body.mode in {"silk_swing", "silk_drop", "silk_climb"} and vex_play.play_enabled("silk"):
            body.x, body.y = float(x), float(y)
            step = vex_play.silk_step(body, dt, bounds, WIN_W, WIN_H, ground, now=now)
            self.pose = step.pose
            self.move_to(step.x, step.y)
            self._show_silk(step.silk)
            if step.done:
                self._hide_silk()
                self.pose = "sit"
            return True
        if body.mode == "land":
            self.pose = "land"
            if now >= (body.until or 0):
                body.mode = "idle"
                self.pose = "sit"
            return True
        if body.mode == "window" and vex_play.play_enabled("window_climb"):
            return self._step_window_climb(now, body, bounds, ground)
        self._hide_silk()
        # Occasional window perch when idle on the floor.
        last_perch = float(getattr(self, "_perch_check_at", 0) or 0)
        if (
            vex_play.play_enabled("window_climb")
            and not self.state.get("sleeping")
            and now >= self.behavior_until
            and y >= ground - 4
            and now - last_perch >= 2.5
            and random.random() < 0.08
        ):
            self._perch_check_at = now
            if self._try_window_perch(body):
                return True
        return False

    def _try_window_perch(self, body) -> bool:
        import vex_play
        exclude = {vex_play.toplevel_hwnd(self.root)}
        if getattr(self, "menu", None) is not None:
            try:
                exclude.add(vex_play.toplevel_hwnd(self.menu))
            except Exception:
                pass
        info = vex_play.foreground_top(exclude)
        if not info:
            return False
        body.mode = "window"
        body.window_hwnd = int(info["hwnd"])
        body.x = float((info["left"] + info["right"]) // 2 - WIN_W // 2)
        body.y = float(vex_play.perch_y(info, WIN_H))
        self.pose = "walk"
        self.move_to(int(body.x), int(body.y))
        self.show_bubble(brain.pick("window_climb"))
        vex_play.apply_stat_boost(self.state, mood=2, energy=-1)
        return True

    def _step_window_climb(self, now, body, bounds, ground) -> bool:
        import vex_play
        exclude = {vex_play.toplevel_hwnd(self.root)}
        info = vex_play.foreground_top(exclude)
        if not info or int(info.get("hwnd") or 0) != body.window_hwnd:
            body.mode = "fling"
            body.vx, body.vy = self.facing * 40.0, 80.0
            self.pose = "fall"
            return True
        target_y = vex_play.perch_y(info, WIN_H)
        # Walk along the top edge; fall off the ends.
        step = 2.2 * self.facing
        nx = int(self.pos()[0] + step)
        if nx < info["left"] - 10 or nx > info["right"] - WIN_W + 10:
            body.mode = "fling"
            body.vx, body.vy = self.facing * 60.0, 40.0
            self.pose = "fall"
            return True
        self.pose = "walk"
        self.move_to(nx, target_y)
        # Briefly hop off after a stroll.
        if now >= self.behavior_until + 8:
            self.behavior_until = now + random.uniform(6, 14)
            body.mode = "idle"
            body.mode = "fling"
            body.vx, body.vy = 0.0, 30.0
            self.pose = "fall"
        return True

    def _boop(self) -> None:
        try:
            import vex_play
            if not vex_play.play_enabled("petting"):
                return
            vex_play.apply_stat_boost(self.state, mood=3)
        except Exception:
            pass
        self.pose = "pet"
        self.pet_until = time.time() + 1.1
        self._add_sparkles(6)
        self.show_bubble(brain.pick("boop"))

    def _purr(self) -> None:
        try:
            import vex_play
            vex_play.apply_stat_boost(self.state, mood=4, energy=1)
        except Exception:
            pass
        self.pose = "pet"
        self.pet_until = time.time() + 1.6
        self._add_sparkles(10)
        self.show_bubble(brain.pick("purr"))

    def _tickle(self) -> None:
        try:
            import vex_play
            vex_play.apply_stat_boost(self.state, mood=3, energy=-1)
        except Exception:
            pass
        self.pose = "play"
        self.play_until = time.time() + 1.2
        self.show_bubble(brain.pick("tickle"))

    def _add_sparkles(self, n: int = 6) -> None:
        now = time.time()
        for _ in range(n):
            self._sparkles.append({
                "x": random.randint(50, WIN_W - 40),
                "y": random.randint(BUBBLE_H + 20, WIN_H - 30),
                "until": now + random.uniform(0.35, 0.8),
                "r": random.randint(1, 3),
            })
        # Keep the list tiny.
        if len(self._sparkles) > 24:
            self._sparkles = self._sparkles[-24:]

    def _draw_sparkles(self) -> None:
        now = time.time()
        keep = []
        for sp in self._sparkles:
            if sp["until"] < now:
                continue
            keep.append(sp)
            # Phosphor green, never the chromakey.
            self.canvas.create_oval(
                sp["x"], sp["y"], sp["x"] + sp["r"] * 2, sp["y"] + sp["r"] * 2,
                fill="#33ff66", outline="#9affb5", width=1, tags="sparkle",
            )
        self._sparkles = keep

    def _on_file_drop(self, path: str) -> None:
        try:
            import vex_play
            if not vex_play.play_enabled("file_feed"):
                return
            info = vex_play.describe_drop(path)
        except Exception:
            return
        # Log only the extension — never the name or contents.
        try:
            if self.memory_store is not None:
                self.memory_store.append_event("file_eat", {"ext": info.get("log") or ""})
        except Exception:
            pass
        try:
            import vex_audit
            vex_audit.append("file_eat", info.get("log") or "", ok=True, actor="operator")
        except Exception:
            pass
        try:
            import vex_play as vp
            vp.apply_stat_boost(self.state, mood=3, nutrient=float(info.get("boost") or 6), hunger=4)
        except Exception:
            pass
        self.pose = "eat"
        self.eat_until = time.time() + 1.8
        self.show_bubble(info.get("line") or brain.pick("file_eat"))
        try:
            self.root.after(0, lambda: self.redraw(force=True))
        except Exception:
            pass

    def toggle_laser(self) -> None:
        try:
            import vex_play
            if not vex_play.play_enabled("laser"):
                self.show_bubble("Laser play is off in the config.")
                return
        except Exception:
            pass
        if getattr(self, "laser", None) is None:
            import vex_play
            self.laser = vex_play.Laser()
        on = self.laser.toggle()
        if on:
            self._laser_show()
            self.show_bubble(brain.pick("laser"))
        else:
            self._laser_hide()
            self.show_bubble(brain.pick("laser_off"))

    def toggle_talk(self) -> None:
        """Menu / PWA TALK: start or stop a 30s listen window. PTT is unchanged."""
        try:
            import vex_voice
            store = getattr(self, "memory_store", None)
            if not vex_voice.is_enabled(store):
                self.show_bubble(vex_voice.status_line(store))
                return
            result = vex_voice.toggle_talk_window(self)
            if not result.get("ok") and result.get("message"):
                self.show_bubble(result["message"])
        except Exception:
            self.show_bubble("I couldn't listen just then.")


    def _laser_show(self) -> None:
        import vex_play
        if self._laser_win is None or not _widget_exists(self._laser_win):
            win = tk.Toplevel(self.root)
            self._laser_win = win
            win.overrideredirect(True)
            win.attributes("-topmost", True)
            try:
                win.attributes("-transparentcolor", TRANS)
            except tk.TclError:
                pass
            win.configure(bg=TRANS, highlightthickness=0)
            cv = tk.Canvas(win, width=16, height=16, bg=TRANS, highlightthickness=0, bd=0)
            cv.pack()
            # Red core, phosphor ring — never #00FF01.
            cv.create_oval(3, 3, 13, 13, fill="#33ff66", outline="#9affb5", width=1)
            cv.create_oval(6, 6, 10, 10, fill="#ff3a2e", outline="#ff3a2e")
            win.update_idletasks()
            vex_play.make_clickthrough(win)
        self._laser_follow()

    def _laser_follow(self) -> None:
        win = self._laser_win
        if win is None or not _widget_exists(win):
            return
        try:
            px = int(self.root.winfo_pointerx())
            py = int(self.root.winfo_pointery())
            win.geometry(f"16x16+{px - 8}+{py - 8}")
            win.attributes("-topmost", True)
        except Exception:
            pass

    def _laser_hide(self) -> None:
        win = self._laser_win
        if win is None:
            return
        try:
            if _widget_exists(win):
                win.withdraw()
                win.destroy()
        except Exception:
            pass
        self._laser_win = None

    def _show_silk(self, ends) -> None:
        if not ends:
            self._hide_silk()
            return
        import vex_play
        x0, y0, x1, y1 = ends
        pad = 10
        left = int(min(x0, x1) - pad)
        top = int(min(y0, y1) - pad)
        w = max(8, int(abs(x1 - x0) + pad * 2))
        h = max(8, int(abs(y1 - y0) + pad * 2))
        win = self._silk_win
        if win is None or not _widget_exists(win):
            win = tk.Toplevel(self.root)
            self._silk_win = win
            win.overrideredirect(True)
            win.attributes("-topmost", True)
            try:
                win.attributes("-transparentcolor", TRANS)
            except tk.TclError:
                pass
            win.configure(bg=TRANS, highlightthickness=0)
        win.geometry(f"{w}x{h}+{left}+{top}")
        cv = getattr(win, "_cv", None)
        if cv is None or not _widget_exists(cv):
            cv = tk.Canvas(win, width=w, height=h, bg=TRANS, highlightthickness=0, bd=0)
            cv.pack(fill="both", expand=True)
            win._cv = cv
        else:
            cv.config(width=w, height=h)
        cv.delete("all")
        cv.create_line(x0 - left, y0 - top, x1 - left, y1 - top,
                       fill="#9affb5", width=1)
        try:
            win.update_idletasks()
            vex_play.make_clickthrough(win)
            win.attributes("-topmost", True)
        except Exception:
            pass

    def _hide_silk(self) -> None:
        win = self._silk_win
        if win is None:
            return
        try:
            if _widget_exists(win):
                win.destroy()
        except Exception:
            pass
        self._silk_win = None

    def toggle_menu(self) -> None:
        self._last_input_at = time.time()
        self.menu_open = not self.menu_open
        if self.menu_open:
            self.menu.show()
        else:
            self.menu.hide()

    def do_action(self, action: str) -> None:
        before = self.state.get("stage")
        sleeping_before = bool(self.state.get("sleeping"))
        ok, reason = st.apply_action(self.state, action)
        self.mind.reinforce(action if ok or reason in ("too_tired", "full") else action, ok, self.state)
        if not ok:
            try:
                if action == "feed" and self.memory_store is not None:
                    self.memory_store.log_failed_feed(reason or "full", self.state)
                if self.governor is not None:
                    self.governor.observe("feed_fail" if action == "feed" else "ignore")
            except Exception:
                pass
            self.show_bubble(brain.line_for_state(self.state, reason, self.mind))
            st.persist(self.state)
            self.mind.save()
            self.menu.refresh()
            self.redraw(force=True)
            return ok, reason
        after = self.state.get("stage")
        if after != before:
            self.show_bubble(brain.pick(f"evolve_{after}"))
            self.mind._remember(f"evolve_{after}", f"Evolved into {st.STAGE_LABELS.get(after, after)}.", 0.9, "evolve")
        elif action == "sleep":
            now_sleeping = bool(self.state.get("sleeping"))
            self.show_bubble(brain.pick("sleep" if now_sleeping else "wake"))
            self.pose = "sleep" if now_sleeping else "sit"
            if now_sleeping:
                self._sleep_started_at = time.time()
            else:
                self.state["last_woken_at"] = time.time()
        elif action == "play":
            if sleeping_before:
                self.state["sleeping"] = False
                self.state["last_woken_at"] = time.time()
            self.play_until = time.time() + 3.2
            self.pose = "play"
            self.show_bubble(brain.line_for_state(self.state, "play", self.mind))
        elif action == "feed":
            self.eat_until = time.time() + 2.8
            self.show_bubble(brain.line_for_state(self.state, action, self.mind))
        elif action == "pet":
            self.pet_until = time.time() + 2.6
            self.show_bubble(brain.line_for_state(self.state, action, self.mind))
        else:
            self.show_bubble(brain.line_for_state(self.state, action, self.mind))
        try:
            if self.governor is not None:
                if action == "feed":
                    self.governor.observe("feed_ok")
                self.governor.apply_to_mind(self.mind)
        except Exception:
            pass
        try:
            import vex_intel
            vex_intel.note_action(action, ok=True, store=self.memory_store, governor=self.governor)
        except Exception:
            pass
        st.persist(self.state)
        self.mind.save()
        self.menu.refresh()
        self.redraw(force=True)
        return True, reason if action == "sleep" else action

    def whisper(self, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        self._last_input_at = time.time()
        try:
            import vex_commands
            handled = vex_commands.respond(self, text)
        except Exception:
            handled = None
        if handled:
            line = (handled.get("text") or "").strip()
            shown = text
            try:
                import vex_money
                shown = vex_money.redact_secrets(text)
            except Exception:
                shown = text
            self.menu.append_chat("you", shown)
            if line:
                self.show_bubble(line)
                self.menu.append_chat("vex", line)
            self.talk_until = time.time() + 2.6
            try:
                if self.governor:
                    self.governor.apply_to_mind(self.mind)
            except Exception:
                pass
            if handled.get("needs_confirm"):
                self.confirm_pc_action()
            self.menu.refresh()
            return
        if self._chat_busy:
            self.menu.append_chat("meta", "One moment — still thinking.")
            return
        self._chat_busy = True
        self.menu.append_chat("you", text)
        self.menu.append_chat("meta", "thinking…")
        self.menu.refresh()

        def work() -> None:
            def status(msg: str) -> None:
                self.root.after(0, lambda m=msg: self.menu.set_meta(m))
            last_partial = [0.0]

            def partial(so_far: str) -> None:
                # Batch 35: stream the first words into the bubble (<= 2 updates/s, Tk thread).
                now_p = time.time()
                if now_p - last_partial[0] < 0.5 or not (so_far or "").strip():
                    return
                last_partial[0] = now_p
                self.root.after(0, lambda t=so_far: self._show_partial(t))
            try:
                result = cloud.converse(text, self.state, self.mind, on_status=status, on_partial=partial)
            except Exception:
                result = {
                    "text": brain.reply(text, self.state, allow_network=False, mind=self.mind),
                    "source": "offline-fallback",
                    "model": None,
                    "tools_used": [],
                    "extracted": 0,
                }
            self.root.after(0, lambda: self._on_chat_result(text, result))

        threading.Thread(target=work, daemon=True, name="vex-chat").start()

    def _show_partial(self, so_far: str) -> None:
        if not getattr(self, "_chat_busy", False):
            return
        line = " ".join((so_far or "").split())
        if len(line) > 220:
            line = line[:220]
        self.state["last_line"] = line + " …"
        self.bubble_until = time.time() + 6.0
        self.redraw(force=True)

    def _on_chat_result(self, text: str, result: dict) -> None:
        self._chat_busy = False
        line = (result or {}).get("text") or brain.pick("uncertainty")
        source = (result or {}).get("source") or "offline"
        try:
            self.mind.reinforce("whisper", True, self.state, note=text)
        except Exception:
            pass
        try:
            if self.governor is not None:
                self.governor.observe("reply")
                self.governor.apply_to_mind(self.mind)
        except Exception:
            pass
        self.show_bubble(line)
        self.menu.replace_status_with_vex(line)
        used = (result or {}).get("tools_used") or []
        if used:
            self.tools_until = time.time() + 2.8
        self.talk_until = time.time() + 2.6
        if (result or {}).get("rate_limited") or (result or {}).get("rate_status"):
            meta = (result or {}).get("rate_status") or ""
            if not meta:
                try:
                    import vex_budget
                    meta = vex_budget.status_line()
                except Exception:
                    meta = ""
            if meta:
                self.menu.append_chat("meta", meta)
        elif source in ("offline", "offline-fallback") and not cloud.groq_available():
            pass
        elif source == "offline-fallback":
            self.menu.append_chat("meta", "Cloud hiccup — used the offline brain.")
        if (result or {}).get("open_window") == "pc_routines":
            try:
                self.open_pc_routines()
            except Exception:
                pass
        if (result or {}).get("needs_confirm"):
            try:
                self.confirm_pc_action()
            except Exception:
                pass
        self.menu.refresh()
        try:
            st.persist(self.state)
            self.mind.save()
        except Exception:
            pass

    def toast(self, title: str, body: str) -> None:
        """Small always-on-top notice; also used for reminders and timers."""
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg="#120e18", highlightthickness=1, highlightbackground="#c58cff")
        tk.Label(win, text=title, bg="#120e18", fg="#c58cff",
                 font=("Segoe UI", 8, "bold"), anchor="w").pack(fill="x", padx=10, pady=(6, 0))
        tk.Label(win, text=body, bg="#120e18", fg="#efe6f8", wraplength=260,
                 justify="left", font=("Segoe UI", 9), anchor="w").pack(fill="x", padx=10, pady=(2, 8))
        win.update_idletasks()
        left, top, right, bottom = work_area()
        ww, wh = win.winfo_reqwidth(), win.winfo_reqheight()
        win.geometry(f"{ww}x{wh}+{right - ww - 16}+{bottom - wh - 16}")
        win.after(8000, win.destroy)

    def _on_reminders(self) -> None:
        try:
            for item in tools.due_reminders():
                kind = item.get("kind") or "reminder"
                text = item.get("text") or "Time."
                prefix = "Timer" if kind == "timer" else "Reminder"
                line = f"{prefix}: {text}"
                self.show_bubble(line)
                self.toast("Vex", line)
                if self.menu_open:
                    self.menu.append_chat("meta", line)
        except Exception:
            pass

    def rename(self) -> None:
        current = self.state.get("name") or "Vex"
        name = simpledialog.askstring("Rename", "New name for your desktop pet:",
                                      initialvalue=current, parent=self.menu)
        if not name:
            return
        name = name.strip()[:24]
        if not name:
            return
        self.state["name"] = name
        self.mind.data["identity"] = name
        self.show_bubble(f"{name}, then. I'll try to answer to that.")
        self.mind._remember("name", f"Operator named me {name}.", 0.8, "rename")
        st.persist(self.state)
        self.mind.save()
        self.menu.refresh()

    def toggle_startup(self) -> None:
        if startup_enabled():
            uninstall_startup()
        else:
            install_startup()
        self.menu.refresh()

    def open_save_folder(self) -> None:
        folder = st.save_dir()
        folder.mkdir(parents=True, exist_ok=True)
        path = str(folder)
        if os.name == "nt":
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            webbrowser.open(Path(path).as_uri())

    def _on_decay(self) -> None:
        st.apply_elapsed(self.state)
        evolved = st.maybe_evolve(self.state)
        if evolved:
            self.show_bubble(brain.pick(f"evolve_{evolved}"))
            self.mind._remember(f"evolve_{evolved}", f"Evolved into {st.STAGE_LABELS.get(evolved, evolved)}.", 0.9, "evolve")
        self.mind.neglect_tick(self.state)
        if self.menu_open:
            self.menu.refresh()
        self.redraw(force=True)

    def _on_save(self) -> None:
        try:
            x, y = self.pos()
            self.state["pos_x"] = x
            self.state["pos_y"] = y
            st.persist(self.state)
            self.mind.save()
            if self.governor is not None:
                self.governor.step()
                self.governor.apply_to_mind(self.mind)
        finally:
            pass

    def _on_chatter(self) -> None:
        # Unprompted line, capped in spirit of max 6/hour by using a long interval.
        if not self.state.get("sleeping") and time.time() >= self.bubble_until:
            suggested = None
            try:
                import vex_intel
                vex_intel.maybe_mark_ignored(self.memory_store, self.governor)
                suggested = vex_intel.propose_suggestion(self.state, self.governor, self.memory_store)
            except Exception:
                suggested = None
            if suggested and suggested.get("text"):
                self.show_bubble(suggested["text"])
            else:
                bucket = "walk" if self.pose == "walk" else "idle"
                self.show_bubble(brain.line_for_state(self.state, bucket, self.mind))
            self.mind.form_from_signal("idle tick at the desk edge", self.state, source="self_initiated")
        try:
            import vex_forage
            vex_forage.maybe_autonomous(self, getattr(self, "memory_store", None))
        except Exception:
            pass
        interval = random.uniform(50, 90)
        try:
            if self.governor is not None:
                mid = float(self.governor.nag_cadence())
                interval = random.uniform(max(30.0, mid * 0.7), mid * 1.2)
        except Exception:
            pass
        self._next_chatter = time.time() + float(interval)

    def _pump_scheduled(self, now: float) -> None:
        """Run due slow tasks from the main tick instead of many after() timers."""
        try:
            if self.menu_open and now >= getattr(self, "_next_crt", 0):
                self._next_crt = now + 0.22
                try:
                    self.menu.crt_step()
                except Exception:
                    pass
        except Exception:
            pass
        if now >= getattr(self, "_next_reminders", 0):
            self._next_reminders = now + 1.0
            try:
                self._on_reminders()
            except Exception:
                pass
        if now >= getattr(self, "_next_clipboard", 0):
            self._next_clipboard = now + 2.0
            try:
                import vex_clipboard
                vex_clipboard.poll(getattr(self, "memory_store", None), now=now)
            except Exception:
                pass
        if now >= getattr(self, "_next_voice", 0):
            self._next_voice = now + 30.0
            try:
                import vex_voice
                vex_voice.maybe_unload(now=now)
            except Exception:
                pass
        if now >= getattr(self, "_next_b34", 0):
            self._next_b34 = now + 60.0
            self._batch34_tick()
        if now >= getattr(self, "_next_ltm", 0):
            self._next_ltm = now + 600.0
            self._batch34_maintenance()
        if now >= getattr(self, "_next_decay", 0):
            self._next_decay = now + 15.0
            try:
                self._on_decay()
            except Exception:
                pass
        if now >= getattr(self, "_next_save", 0):
            self._next_save = now + 30.0
            try:
                self._on_save()
            except Exception:
                pass
        if now >= getattr(self, "_next_chatter", 0):
            # _on_chatter sets _next_chatter itself
            self._next_chatter = now + 60.0
            try:
                self._on_chatter()
            except Exception:
                self._next_chatter = now + 60.0
        if now >= getattr(self, "_next_dream", 0):
            self._next_dream = now + 20.0
            try:
                self._on_dream()
            except Exception:
                pass
        if now >= getattr(self, "_next_health", 0):
            # _health_polled sets the next delay
            self._next_health = now + 60.0
            try:
                self._on_health_poll()
            except Exception:
                pass
        if now >= getattr(self, "_next_watchman", 0):
            self._next_watchman = now + 15.0
            try:
                self._on_watchman_tick()
            except Exception:
                pass
        if now >= getattr(self, "_next_checkpoint", 0):
            self._next_checkpoint = now + 180.0
            try:
                store = getattr(self, "memory_store", None)
                if store is not None and hasattr(store, "checkpoint"):
                    store.checkpoint("TRUNCATE")
            except Exception:
                pass
        if now >= getattr(self, "_next_trim", 0):
            self._next_trim = now + 60.0
            try:
                import vex_perf
                vex_perf.maybe_trim_caches(self)
            except Exception:
                pass
        if now >= getattr(self, "_next_draft_pump", 0):
            self._next_draft_pump = now + 5.0
            try:
                import vex_budget
                if (vex_budget.queued_tasks() or vex_budget.queued_drafts()) and not vex_budget.is_blocked():
                    self._start_draft_pump()
            except Exception:
                pass
        if now >= getattr(self, "_next_memdiag", 0):
            try:
                import vex_memdiag
                if vex_memdiag.enabled():
                    self._next_memdiag = now + vex_memdiag.next_delay(first=False)
                    vex_memdiag.maybe_snapshot(self)
                else:
                    self._next_memdiag = now + 86400.0
            except Exception:
                self._next_memdiag = now + 120.0
        if now >= getattr(self, "_next_plugins", 0):
            self._next_plugins = now + 5.0
            try:
                import vex_plugins
                vex_plugins.tick(now)
            except Exception:
                pass
            try:
                import vex_ollama
                vex_ollama.maybe_unload(now=now)
            except Exception:
                pass
        if now >= getattr(self, "_next_backup", 0):
            self._next_backup = now + 600.0
            try:
                import vex_backup
                vex_backup.maybe_nightly(getattr(self, "memory_store", None), now=now)
            except Exception:
                pass
            try:
                import vex_config
                import vex_update
                cfg = (vex_config.load().get("update") or {})
                if bool(cfg.get("auto_apply")) and vex_update.pending_zips():
                    result = vex_update.apply_update()
                    if result.get("ok") and result.get("restart"):
                        try:
                            import vex_commands
                            vex_commands._schedule_restart(self)
                        except Exception:
                            pass
            except Exception:
                pass

    def _start_draft_pump(self) -> None:
        if getattr(self, "_draft_pump_busy", False):
            return
        self._draft_pump_busy = True
        store = getattr(self, "memory_store", None)

        def work() -> None:
            try:
                import vex_budget
                if hasattr(vex_budget, "pump_queue"):
                    vex_budget.pump_queue(store)
                else:
                    vex_budget.pump_drafts(store)
            except Exception:
                pass
            finally:
                def clear() -> None:
                    self._draft_pump_busy = False
                try:
                    self.root.after(0, clear)
                except Exception:
                    self._draft_pump_busy = False

        threading.Thread(target=work, daemon=True, name="vex-draft-pump").start()

    def _schedule_watchman(self, delay_ms: int = 15000) -> None:
        self._next_watchman = time.time() + max(0.2, float(delay_ms) / 1000.0)

    def _on_watchman_tick(self) -> None:
        self._watchman_after = None

        def work() -> None:
            try:
                import vex_watchman
                vex_watchman.maybe_sample(queried=False)
            except Exception:
                pass
            try:
                import vex_digest
                vex_digest.maybe_daily(getattr(self, "memory_store", None), self)
            except Exception:
                pass
            try:
                import vex_focus
                vex_focus.sample(getattr(self, "memory_store", None))
            except Exception:
                pass
            nudge = None
            celebrate = None
            try:
                import vex_focus
                sleeping = bool((getattr(self, "state", None) or {}).get("sleeping"))
                nudge = vex_focus.maybe_nudge(getattr(self, "memory_store", None), sleeping=sleeping)
            except Exception:
                nudge = None
            try:
                import vex_money
                pulse = vex_money.maybe_daily(getattr(self, "memory_store", None))
                if pulse and pulse.get("celebrate") and pulse.get("celebrate_text"):
                    celebrate = pulse.get("celebrate_text")
            except Exception:
                pulse = None
                celebrate = None
            try:
                import vex_sales
                import vex_money as _vm
                vex_sales.maybe_autodraft(
                    getattr(self, "memory_store", None),
                    pulse=pulse or _vm.last_pulse(getattr(self, "memory_store", None)),
                )
            except Exception:
                pass
            try:
                import vex_daily
                vex_daily.maybe_emit(getattr(self, "memory_store", None), self)
            except Exception:
                pass
            try:
                import vex_desk
                vex_desk.maybe_refresh_on_return(getattr(self, "memory_store", None), self)
            except Exception:
                pass
            def _after_watchman(nudge=nudge, celebrate=celebrate):
                try:
                    if nudge and nudge.get("text"):
                        self.show_bubble(nudge["text"])
                except Exception:
                    pass
                try:
                    if celebrate:
                        self.show_bubble(celebrate)
                except Exception:
                    pass
                self._watchman_polled()
            try:
                self.root.after(0, _after_watchman)
            except Exception:
                pass

        threading.Thread(target=work, daemon=True, name="vex-watchman").start()
        self._next_watchman = time.time() + 15.0

    def _watchman_polled(self) -> None:
        try:
            if self.menu_open:
                self.menu.refresh_desk_cards()
        except Exception:
            pass

    def _schedule_health(self, delay_ms: int) -> None:
        self._next_health = time.time() + max(0.05, float(delay_ms) / 1000.0)

    def nudge_health_poll(self) -> None:
        """Menu just opened: sample soon, then every few seconds while it stays open."""
        if self._health_busy:
            return
        self._schedule_health(80)

    def _on_health_poll(self) -> None:
        self._health_after = None
        if self._health_busy:
            self._schedule_health(1000)
            return
        self._health_busy = True
        wait_cpu = not self._health_seeded

        def work() -> None:
            try:
                tools.refresh_health_cache(wait_cpu=wait_cpu)
            except Exception:
                pass
            try:
                self.root.after(0, self._health_polled)
            except Exception:
                self._health_busy = False

        threading.Thread(target=work, daemon=True, name="vex-health").start()

    def _health_polled(self) -> None:
        self._health_busy = False
        self._health_seeded = True
        try:
            if self.menu_open:
                self.menu.refresh_ticker()
        except Exception:
            pass
        try:
            import vex_commands
            line = vex_commands.maybe_proactive(self, tools.cached_health())
            if line and not self.state.get("sleeping"):
                self.show_bubble(line)
                if self.menu_open:
                    self.menu.append_chat("meta", line)
        except Exception:
            pass
        delay = int(tools.HEALTH_MENU_INTERVAL * 1000) if self.menu_open else int(tools.HEALTH_IDLE_INTERVAL * 1000)
        try:
            if self.governor is not None and not self.menu_open:
                delay = int(max(8.0, float(self.governor.poll_interval())) * 1000)
                try:
                    import vex_triggers
                    import tools as _tools
                    bi = vex_triggers.battery_intensity(_tools.cached_health())
                    delay = int(delay * max(1.0, float(bi.get("poll_multiplier") or 1.0)))
                    evs = vex_triggers.evaluate(_tools.cached_health())
                    for ev in evs:
                        if vex_triggers.should_surface(ev):
                            self.show_bubble("Heads-up: " + (ev.get("detail") or ev.get("kind") or "system"))
                            break
                except Exception:
                    pass
        except Exception:
            pass
        self._schedule_health(delay)

    def _maybe_auto_sleep(self, now: float) -> None:
        if self.state.get("sleeping") or now < self.play_until:
            return
        energy = float(self.state.get("energy") or 50)
        woken = float(self.state.get("last_woken_at") or 0)
        recently_woken = (now - woken) < 25 * 60 if woken else False
        tired = energy < 14
        night = False
        try:
            night = bool(self.mind.is_quiet_hour())
        except Exception:
            night = False
        if tired or (night and energy < 50 and not recently_woken):
            self.state["sleeping"] = True
            self.pose = "sleep"
            self._sleep_started_at = now
            self.show_bubble(brain.pick("sleep"))
            st.persist(self.state)

    def _should_dream(self) -> bool:
        if not self.state.get("sleeping") or self._dream_busy:
            return False
        now = time.time()
        last = float(self.state.get("last_dream_at") or 0)
        started = float(self._sleep_started_at or 0)
        # A restart mid-sleep must not immediately fire another dream.
        if last > 0 and (now - last) < 150:
            return False
        if last < started:
            return (now - started) >= 8
        return (now - last) >= 150

    def _on_dream(self) -> None:
        try:
            try:
                import vex_budget
                if vex_budget.is_blocked():
                    return
            except Exception:
                pass
            if self._should_dream():
                self._start_dream()
        finally:
            self._next_dream = time.time() + 20.0

    def _start_dream(self) -> None:
        if self._dream_busy:
            return
        if not self.state.get("sleeping"):
            return
        self._dream_busy = True
        # Snapshot fragments on the UI thread; Groq happens in the background.
        state_snap = dict(self.state)

        def work() -> None:
            source = "local"
            text = None
            try:
                text = cloud.compose_dream(state_snap, self.mind)
                if text:
                    source = "groq"
            except Exception:
                text = None
            if not text:
                text = dreams.offline_dream(self.mind)
                source = "local"
            self.root.after(0, lambda: self._finish_dream(text, source))

        threading.Thread(target=work, daemon=True, name="vex-dream").start()

    def _finish_dream(self, text: str, source: str, force: bool = False) -> None:
        self._dream_busy = False
        if not force and not self.state.get("sleeping"):
            return
        text = (text or "").strip() or dreams.offline_dream(self.mind)
        try:
            self.mind.dream(self.state)
        except Exception:
            pass
        try:
            import vex_intel
            vex_intel.on_dream(self.memory_store)
        except Exception:
            pass
        recent = dreams.count_recent(hours=10)
        pot = dreams.potency(recent)
        gains = dreams.nutrients_for(self.state, pot)
        dreams.apply_nutrients(self.state, gains)
        row = dreams.log_dream(text, source, gains)
        try:
            self.mind._remember("dream", text, 0.55, "dream")
            self.mind.save()
        except Exception:
            pass
        st.persist(self.state)
        self._dreaming_until = time.time() + 14
        self.show_bubble(text)
        self.bubble_until = time.time() + 14
        if self.menu_open:
            try:
                self.menu.append_chat("meta", "dream:")
                self.menu.append_chat("vex", text)
                self.menu.refresh()
            except Exception:
                pass
        self.redraw(force=True)
        # Keep a path so a test harness can read the last dream.
        self._last_dream = row

    def _force_show_menu(self) -> None:
        self.menu_open = True
        self.menu.show()

    def open_dreams(self) -> None:
        """CRT list of recent dreams."""
        win = getattr(self, "_dreams_win", None)
        if win is not None:
            try:
                if win.winfo_exists():
                    win.lift()
                    win.attributes("-topmost", True)
                    return
            except tk.TclError:
                pass
        win = tk.Toplevel(self.root)
        self._dreams_win = win
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        bg, fg, muted = "#000000", "#33ff66", "#147a38"
        win.configure(bg=bg, highlightthickness=1, highlightbackground=fg)
        tk.Label(win, text="┌─ DREAM LOG ─", bg=bg, fg=fg, font=("Consolas", 9, "bold"),
                 anchor="w").pack(fill="x", padx=8, pady=(8, 2))
        box = tk.Text(win, width=44, height=14, bg=bg, fg=fg, relief="flat", bd=0,
                      font=("Consolas", 8), wrap="word", highlightthickness=0)
        box.pack(fill="both", expand=True, padx=8, pady=4)
        rows = dreams.recent_dreams(12)
        if not rows:
            box.insert("end", "No dreams yet. Put Vex to sleep.\n")
        else:
            for row in rows:
                at = float(row.get("at") or 0)
                try:
                    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(at))
                except Exception:
                    stamp = "?"
                src = (row.get("source") or "local").upper()
                box.insert("end", f"[{stamp}  {src}]\n", )
                box.insert("end", (row.get("text") or "") + "\n")
                pot = row.get("potency")
                box.insert("end", f"  nutrients +h{row.get('hunger', 0)} +e{row.get('energy', 0)}  pot={pot}\n\n")
        box.configure(state="disabled")
        def close():
            win.destroy()
            self._dreams_win = None
        btn = tk.Button(win, text="CLOSE", command=close, bg=bg, fg=fg, activebackground=bg,
                        activeforeground="#9affb5", relief="solid", bd=1, font=("Consolas", 8),
                        cursor="hand2")
        btn.pack(pady=(0, 8))
        # Place next to the care menu if it's open, else near the pet.
        win.update_idletasks()
        mw, mh = max(win.winfo_reqwidth(), 320), max(win.winfo_reqheight(), 280)
        left, top, right, bottom = work_area()
        if self.menu_open:
            x = self.menu.winfo_x() + self.menu.winfo_width() + 6
            y = self.menu.winfo_y()
        else:
            x = self.root.winfo_x() + WIN_W + 6
            y = self.root.winfo_y()
        x = min(max(left + 4, x), right - mw - 4)
        y = min(max(top + 4, y), bottom - mh - 4)
        win.geometry(f"{mw}x{mh}+{int(x)}+{int(y)}")

    def _place_crt(self, win, mw: int = 360, mh: int = 320) -> None:
        try:
            win.update_idletasks()
            mw = max(win.winfo_reqwidth(), mw)
            mh = max(win.winfo_reqheight(), mh)
            left, top, right, bottom = work_area()
            if self.menu_open:
                x = self.menu.winfo_x() + self.menu.winfo_width() + 6
                y = self.menu.winfo_y()
            else:
                x = self.root.winfo_x() + WIN_W + 6
                y = self.root.winfo_y()
            x = min(max(left + 4, x), right - mw - 4)
            y = min(max(top + 4, y), bottom - mh - 4)
            win.geometry(f"{mw}x{mh}+{int(x)}+{int(y)}")
        except Exception:
            pass

    def open_memory(self) -> None:
        """CRT long-term memory cabinet: view, add, edit, delete. Never logs contents."""
        win = getattr(self, "_memory_win", None)
        if win is not None:
            try:
                if win.winfo_exists():
                    win.lift()
                    win.attributes("-topmost", True)
                    return
            except tk.TclError:
                pass
        import vex_factstore
        store = getattr(self, "memory_store", None)
        fs = vex_factstore.open_store(store)
        win = tk.Toplevel(self.root)
        self._memory_win = win
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        bg, fg, muted = "#000000", "#33ff66", "#147a38"
        win.configure(bg=bg, highlightthickness=1, highlightbackground=fg)
        tk.Label(win, text="┌─ MEMORY ─", bg=bg, fg=fg, font=("Consolas", 9, "bold"),
                 anchor="w").pack(fill="x", padx=8, pady=(8, 2))
        status = tk.Label(win, text="", bg=bg, fg=muted, font=("Consolas", 8), anchor="w")
        status.pack(fill="x", padx=8)
        box = tk.Listbox(win, width=52, height=12, bg=bg, fg=fg, relief="solid", bd=1,
                         font=("Consolas", 8), highlightthickness=0, selectbackground="#0b3a18",
                         selectforeground="#9affb5", activestyle="none")
        box.pack(fill="both", expand=True, padx=8, pady=4)
        entry = tk.Entry(win, bg="#000000", fg=fg, insertbackground=fg, relief="solid", bd=1,
                         font=("Consolas", 8), highlightthickness=1, highlightbackground=muted,
                         highlightcolor=fg)
        entry.pack(fill="x", padx=8, pady=(0, 4))
        shown: list = []

        def refresh(_n=None):
            items = fs.all()
            shown.clear()
            shown.extend(items)
            box.delete(0, "end")
            if not items:
                box.insert("end", "(empty — type a fact below and tap ADD)")
            else:
                for m in items[::-1]:
                    tag = "FACT" if m.kind == "fact" else "NOTE"
                    box.insert("end", f"{tag}  {m.text[:90]}")
            status.configure(text=f"{len(items)} stored. Add, edit or delete here. I never log these.")

        def current():
            if not shown:
                return None
            try:
                idx = int(box.curselection()[0])
            except Exception:
                return None
            # list is reversed
            real = len(shown) - 1 - idx
            if 0 <= real < len(shown):
                return shown[real]
            return None

        def on_select(_e=None):
            m = current()
            if m is None:
                return
            entry.delete(0, "end")
            entry.insert(0, m.text)

        def do_add():
            mem = fs.add_fact(entry.get())
            if mem is None:
                status.configure(text="Need a short fact with no links.")
                return
            entry.delete(0, "end")
            refresh()

        def do_edit():
            m = current()
            if m is None:
                status.configure(text="Select a memory first.")
                return
            if fs.edit(m.id, entry.get()) is None:
                status.configure(text="Couldn't save that edit.")
                return
            entry.delete(0, "end")
            refresh()

        def do_delete():
            m = current()
            if m is None:
                status.configure(text="Select a memory first.")
                return
            fs.remove(m.id)
            entry.delete(0, "end")
            refresh()

        def close():
            win.destroy()
            self._memory_win = None

        box.bind("<<ListboxSelect>>", on_select)
        entry.bind("<Return>", lambda e: do_add())
        btns = tk.Frame(win, bg=bg)
        btns.pack(fill="x", padx=8, pady=(0, 8))
        style = dict(bg=bg, fg=fg, activebackground=bg, activeforeground="#9affb5",
                     relief="solid", bd=1, font=("Consolas", 8), cursor="hand2")
        for label, cmd in (("ADD", do_add), ("EDIT", do_edit), ("DELETE", do_delete), ("CLOSE", close)):
            tk.Button(btns, text=label, command=cmd, **style).pack(side="left", padx=2)
        refresh()
        self._place_crt(win, 420, 340)

    def open_core(self) -> None:
        """VEX CORE card: real numbers only."""
        win = getattr(self, "_core_win", None)
        if win is not None:
            try:
                if win.winfo_exists():
                    win.lift()
                    win.attributes("-topmost", True)
                    return
            except tk.TclError:
                pass
        import vex_corestats
        import vex_factstore
        win = tk.Toplevel(self.root)
        self._core_win = win
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        bg, fg, muted = "#000000", "#33ff66", "#147a38"
        win.configure(bg=bg, highlightthickness=1, highlightbackground=fg)
        tk.Label(win, text="┌─ VEX CORE ─", bg=bg, fg=fg, font=("Consolas", 9, "bold"),
                 anchor="w").pack(fill="x", padx=8, pady=(8, 2))
        box = tk.Text(win, width=52, height=10, bg=bg, fg=fg, relief="flat", bd=0,
                      font=("Consolas", 8), wrap="word", highlightthickness=0)
        box.pack(fill="both", expand=True, padx=8, pady=4)

        def refresh():
            store = getattr(self, "memory_store", None)
            n = 0
            try:
                n = vex_factstore.open_store(store).size
            except Exception:
                n = 0
            stats = vex_corestats.open_stats(store)
            text = stats.snapshot(n, power_mode=getattr(self, "_power_mode", None))
            box.configure(state="normal")
            box.delete("1.0", "end")
            box.insert("end", text)
            box.configure(state="disabled")

        def close():
            win.destroy()
            self._core_win = None

        btns = tk.Frame(win, bg=bg)
        btns.pack(fill="x", padx=8, pady=(0, 8))
        style = dict(bg=bg, fg=fg, activebackground=bg, activeforeground="#9affb5",
                     relief="solid", bd=1, font=("Consolas", 8), cursor="hand2")
        tk.Button(btns, text="REFRESH", command=refresh, **style).pack(side="left", padx=2)
        tk.Button(btns, text="CLOSE", command=close, **style).pack(side="left", padx=2)
        refresh()
        self._place_crt(win, 420, 260)


    def open_pc_routines(self) -> None:
        """CRT PC ROUTINES: toggle control, add/edit/delete/run saved macros."""
        win = getattr(self, "_pc_routines_win", None)
        if win is not None:
            try:
                if win.winfo_exists():
                    win.lift()
                    win.attributes("-topmost", True)
                    return
            except tk.TclError:
                pass
        import vex_pccontrol
        ctl = vex_pccontrol.open_controller()
        win = tk.Toplevel(self.root)
        self._pc_routines_win = win
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        bg, fg, muted = "#000000", "#33ff66", "#147a38"
        win.configure(bg=bg, highlightthickness=1, highlightbackground=fg)
        tk.Label(win, text="┌─ PC ROUTINES ─", bg=bg, fg=fg, font=("Consolas", 9, "bold"),
                 anchor="w").pack(fill="x", padx=8, pady=(8, 2))
        status = tk.Label(win, text="", bg=bg, fg=muted, font=("Consolas", 8),
                          anchor="w", wraplength=420, justify="left")
        status.pack(fill="x", padx=8)
        toggle_row = tk.Frame(win, bg=bg)
        toggle_row.pack(fill="x", padx=8, pady=(2, 2))
        style = dict(bg=bg, fg=fg, activebackground=bg, activeforeground="#9affb5",
                     relief="solid", bd=1, font=("Consolas", 8), cursor="hand2")
        btn_toggle = tk.Button(toggle_row, text="", **style)
        btn_toggle.pack(side="left")
        box = tk.Listbox(win, width=54, height=8, bg=bg, fg=fg, relief="solid", bd=1,
                         font=("Consolas", 8), highlightthickness=0, selectbackground="#0b3a18",
                         selectforeground="#9affb5", activestyle="none")
        box.pack(fill="both", expand=True, padx=8, pady=4)
        tk.Label(win, text="Name", bg=bg, fg=muted, font=("Consolas", 8), anchor="w").pack(fill="x", padx=8)
        name_ent = tk.Entry(win, bg="#000000", fg=fg, insertbackground=fg, relief="solid", bd=1,
                            font=("Consolas", 8), highlightthickness=1, highlightbackground=muted,
                            highlightcolor=fg)
        name_ent.pack(fill="x", padx=8, pady=(0, 4))
        tk.Label(win, text="Steps  (e.g. open chrome, open vs code, set volume 30)",
                 bg=bg, fg=muted, font=("Consolas", 8), anchor="w").pack(fill="x", padx=8)
        steps_ent = tk.Entry(win, bg="#000000", fg=fg, insertbackground=fg, relief="solid", bd=1,
                             font=("Consolas", 8), highlightthickness=1, highlightbackground=muted,
                             highlightcolor=fg)
        steps_ent.pack(fill="x", padx=8, pady=(0, 4))
        shown: list = []

        def _toggle_label():
            btn_toggle.configure(text="PC CONTROL  ON" if ctl.enabled else "PC CONTROL  OFF")

        def refresh(_n=None):
            ctl._load()
            shown.clear()
            shown.extend(ctl.routines)
            box.delete(0, "end")
            if not shown:
                box.insert("end", "(none yet — name it, type steps, tap ADD)")
            else:
                for r in shown:
                    box.insert("end", f"{r['name']}  ({len(r.get('steps') or [])} steps)")
            _toggle_label()
            on = "ON" if ctl.enabled else "OFF"
            status.configure(text=f"PC control is {on}. Macros are saved in the save folder (backups include them).")

        def current():
            if not shown:
                return None
            try:
                idx = int(box.curselection()[0])
            except Exception:
                return None
            if 0 <= idx < len(shown):
                return shown[idx]
            return None

        def on_select(_e=None):
            r = current()
            if r is None:
                return
            name_ent.delete(0, "end")
            name_ent.insert(0, r.get("name") or "")
            parts = []
            for st_ in r.get("steps") or []:
                typ = st_.get("type") or ""
                if typ == "open_app":
                    parts.append("open " + (st_.get("query") or ""))
                elif typ == "open_url":
                    parts.append("open " + (st_.get("url") or "page"))
                elif typ == "open_folder":
                    parts.append("open " + (st_.get("folder") or "folder"))
                elif typ == "volume_set":
                    parts.append("set volume " + str(st_.get("percent")))
                elif typ == "volume_up":
                    parts.append("volume up")
                elif typ == "volume_down":
                    parts.append("volume down")
                elif typ == "volume_mute":
                    parts.append("mute")
                elif typ == "volume_unmute":
                    parts.append("unmute")
                elif typ == "lock":
                    parts.append("lock the pc")
                elif typ in ("sleep", "restart", "shutdown"):
                    parts.append(typ + " the pc")
            steps_ent.delete(0, "end")
            steps_ent.insert(0, ", ".join(parts))

        def _tell(msg: str):
            status.configure(text=msg)
            try:
                self.show_bubble(msg)
            except Exception:
                pass

        def do_toggle():
            ctl.set_enabled(not ctl.enabled)
            refresh()
            _tell("PC control is " + ("on" if ctl.enabled else "off") + ".")

        def do_add():
            steps = vex_pccontrol.parse_steps(steps_ent.get())
            if not steps:
                status.configure(text="Need allowlisted steps, e.g. open chrome, set volume 30.")
                return
            result = ctl._add_routine(name_ent.get().strip(), [vex_pccontrol._step_dict(x) for x in steps])
            _tell(result.get("text") or "")
            refresh()

        def do_edit():
            r = current()
            if r is None:
                status.configure(text="Select a routine first.")
                return
            steps = vex_pccontrol.parse_steps(steps_ent.get())
            if not steps:
                status.configure(text="Need allowlisted steps, e.g. open chrome, set volume 30.")
                return
            new_name = name_ent.get().strip() or r["name"]
            result = ctl._edit_routine(r["name"], [vex_pccontrol._step_dict(x) for x in steps])
            if new_name and new_name != r["name"] and "Updated" in (result.get("text") or ""):
                # rename if the name field changed
                rec = ctl.find_routine(r["name"]) or ctl.find_routine(new_name)
                if rec is not None and vex_pccontrol.parse_routine_name_ok(new_name):
                    rec["name"] = new_name
                    ctl.save()
            _tell(result.get("text") or "")
            refresh()

        def do_delete():
            r = current()
            if r is None:
                status.configure(text="Select a routine first.")
                return
            result = ctl._delete_routine(r["name"])
            name_ent.delete(0, "end")
            steps_ent.delete(0, "end")
            _tell(result.get("text") or "")
            refresh()

        def do_run():
            r = current()
            if r is None:
                status.configure(text="Select a routine first.")
                return
            result = ctl._run_routine(r["name"])
            _tell(result.get("text") or "")
            if result.get("needs_confirm"):
                self.confirm_pc_action()

        def close():
            win.destroy()
            self._pc_routines_win = None

        btn_toggle.configure(command=do_toggle)
        box.bind("<<ListboxSelect>>", on_select)
        btns = tk.Frame(win, bg=bg)
        btns.pack(fill="x", padx=8, pady=(0, 8))
        for label, cmd in (("ADD", do_add), ("EDIT", do_edit), ("DELETE", do_delete),
                           ("RUN", do_run), ("CLOSE", close)):
            tk.Button(btns, text=label, command=cmd, **style).pack(side="left", padx=2)
        refresh()
        self._place_crt(win, 460, 400)

    def confirm_pc_action(self) -> None:
        """YES first (10s auto-cancel), then a 10-second CANCEL countdown."""
        import vex_pccontrol
        ctl = vex_pccontrol.open_controller()
        if ctl.confirm is None:
            return
        existing = getattr(self, "_pc_confirm_win", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.destroy()
            except tk.TclError:
                pass
            self._pc_confirm_win = None
        win = tk.Toplevel(self.root)
        self._pc_confirm_win = win
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        bg, fg, muted, warn = "#000000", "#33ff66", "#147a38", "#ffcc33"
        win.configure(bg=bg, highlightthickness=1, highlightbackground=warn)
        title = tk.Label(win, text="┌─ CONFIRM ─", bg=bg, fg=warn, font=("Consolas", 9, "bold"),
                         anchor="w")
        title.pack(fill="x", padx=8, pady=(8, 2))
        body = tk.Label(win, text="", bg=bg, fg=fg, font=("Consolas", 8),
                        anchor="w", justify="left", wraplength=340)
        body.pack(fill="x", padx=8, pady=4)
        btns = tk.Frame(win, bg=bg)
        btns.pack(fill="x", padx=8, pady=(0, 8))
        style = dict(bg=bg, fg=fg, activebackground=bg, activeforeground="#9affb5",
                     relief="solid", bd=1, font=("Consolas", 8), cursor="hand2")
        btn_yes = tk.Button(btns, text="YES", **style)
        btn_cancel = tk.Button(btns, text="CANCEL", **style)
        btn_yes.pack(side="left", padx=2)
        btn_cancel.pack(side="left", padx=2)
        tick_id = {"id": None}

        def _close():
            if tick_id["id"] is not None:
                try:
                    win.after_cancel(tick_id["id"])
                except Exception:
                    pass
            try:
                win.destroy()
            except Exception:
                pass
            self._pc_confirm_win = None

        def _show():
            sess = ctl.confirm
            if sess is None:
                _close()
                return
            left = ctl.seconds_left()
            if sess.phase == "ask":
                body.configure(text=(f"{vex_pccontrol._power_label(sess.action.type)} this PC?\n"
                                     f"Tap YES to confirm. Auto-cancels in {left}s."))
                btn_yes.pack(side="left", padx=2)
            else:
                body.configure(text=(f"{vex_pccontrol._power_label(sess.action.type)}ing in {left} seconds.\n"
                                     "Tap CANCEL to stop."))
                try:
                    btn_yes.pack_forget()
                except Exception:
                    pass

        def on_yes():
            result = ctl.confirm_yes()
            try:
                self.show_bubble(result.get("text") or "")
            except Exception:
                pass
            _show()

        def on_cancel():
            result = ctl.confirm_cancel()
            try:
                self.show_bubble(result.get("text") or "")
            except Exception:
                pass
            _close()

        def tick():
            result = ctl.confirm_tick()
            if result is not None:
                try:
                    self.show_bubble(result.get("text") or "")
                except Exception:
                    pass
                if result.get("needs_confirm"):
                    _show()
                    tick_id["id"] = win.after(400, tick)
                    return
                _close()
                return
            if ctl.confirm is None:
                _close()
                return
            _show()
            try:
                tick_id["id"] = win.after(400, tick)
            except Exception:
                pass

        btn_yes.configure(command=on_yes)
        btn_cancel.configure(command=on_cancel)
        win.protocol("WM_DELETE_WINDOW", on_cancel)
        _show()
        self._place_crt(win, 360, 160)
        tick_id["id"] = win.after(400, tick)

    def open_sales(self) -> None:

        """Sales desk. Approval is a user click; there is no Approve All."""
        win = getattr(self, "_sales_win", None)
        if win is not None:
            try:
                if win.winfo_exists():
                    win.lift()
                    win.attributes("-topmost", True)
                    return
            except tk.TclError:
                pass
        import vex_sales
        win = tk.Toplevel(self.root)
        self._sales_win = win
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        bg, fg, muted = "#000000", "#33ff66", "#147a38"
        win.configure(bg=bg, highlightthickness=1, highlightbackground=fg)
        tk.Label(win, text="┌─ SALES DESK ─", bg=bg, fg=fg, font=("Consolas", 9, "bold"),
                 anchor="w").pack(fill="x", padx=8, pady=(8, 2))
        box = tk.Text(win, width=48, height=16, bg=bg, fg=fg, relief="flat", bd=0,
                      font=("Consolas", 8), wrap="word", highlightthickness=0,
                      cursor="arrow", insertwidth=0)
        box.pack(fill="both", expand=True, padx=8, pady=4)
        box.tag_configure("meta", foreground=muted)
        box.tag_configure("sel", background="#0b3a18", foreground="#9affb5")
        status = tk.Label(win, text="Tap one item, then APPROVE or DENY. No Approve All.",
                          bg=bg, fg=muted, font=("Consolas", 8), anchor="w",
                          wraplength=340, justify="left")
        status.pack(fill="x", padx=8, pady=(0, 4))
        selected = {"id": None}

        def _highlight():
            box.tag_remove("sel", "1.0", "end")
            sid = selected["id"]
            if sid:
                tag = "s:" + str(sid)
                try:
                    ranges = box.tag_ranges(tag)
                except tk.TclError:
                    ranges = ()
                if ranges:
                    box.tag_add("sel", ranges[0], ranges[-1])

        def render():
            box.configure(state="normal")
            box.delete("1.0", "end")
            items = vex_sales.load_queue(getattr(self, "memory_store", None))
            if not items:
                box.insert("end", "No sales ideas yet. Say “Vex, sales idea” or “Vex, draft post about …”.\n")
            for item in items[-12:]:
                sid = str(item.get("id") or "")
                tag = "s:" + sid
                start = box.index("end-1c")
                title = f"#{sid} [{item.get('status')}] {item.get('title') or item.get('kind')}\n"
                box.insert("end", title, tag)
                box.insert("end", (item.get("rationale") or "") + "\n", ("meta", tag))
                body = (item.get("text") or "").strip()
                if body:
                    box.insert("end", body + "\n", ("meta", tag))
                url = (item.get("payment_url") or "").strip()
                if url:
                    box.insert("end", "link: " + url + "\n", ("meta", tag))
                box.insert("end", "\n", tag)
                box.tag_add(tag, start, "end-1c")
            box.configure(state="disabled")
            current = vex_sales.current_item(getattr(self, "memory_store", None))
            if not selected["id"] and current:
                selected["id"] = str(current.get("id") or "")
            _highlight()

        def on_click(event):
            try:
                index = box.index(f"@{event.x},{event.y}")
                tags = box.tag_names(index)
            except tk.TclError:
                return
            sid = None
            for tag in tags:
                if tag.startswith("s:"):
                    sid = tag[2:]
                    break
            if not sid:
                return
            selected["id"] = sid
            _highlight()
            status.configure(text=f"Selected #{sid}.", fg=fg)

        def _run(kind: str) -> None:
            sid = selected["id"]
            if not sid:
                current = vex_sales.current_item(getattr(self, "memory_store", None))
                sid = str((current or {}).get("id") or "")
                selected["id"] = sid or None
            if not sid:
                status.configure(text="Select a sales item first.", fg=fg)
                return
            store = getattr(self, "memory_store", None)
            if kind == "approve":
                r = vex_sales.approve(store, sid, actor="operator")
            elif kind == "deny":
                r = vex_sales.deny(store, sid, actor="operator")
            else:
                r = vex_sales.mark_copied(store, sid, actor="operator")
            msg = r.get("message") or ("Done." if r.get("ok") else "That didn't take.")
            text = r.get("copy_text") or ""
            if kind in {"approve", "copy"} and text:
                try:
                    win.clipboard_clear()
                    win.clipboard_append(text)
                    win.update()
                    if kind == "copy" or r.get("ok"):
                        msg = (msg + " Copied to the clipboard.").strip()
                except Exception:
                    pass
            status.configure(text=msg, fg=fg)
            render()

        def close():
            win.destroy()
            self._sales_win = None

        box.bind("<Button-1>", on_click)
        btns = tk.Frame(win, bg=bg)
        btns.pack(fill="x", padx=8, pady=(0, 8))
        for label, cmd in (("APPROVE", lambda: _run("approve")),
                           ("DENY", lambda: _run("deny")),
                           ("COPY", lambda: _run("copy")),
                           ("CLOSE", close)):
            tk.Button(btns, text=label, command=cmd, bg=bg, fg=fg, activebackground=bg,
                      activeforeground="#9affb5", relief="solid", bd=1, font=("Consolas", 8),
                      cursor="hand2").pack(side="left", padx=2)
        render()
        win.update_idletasks()
        mw, mh = max(win.winfo_reqwidth(), 360), max(win.winfo_reqheight(), 320)
        left, top, right, bottom = work_area()
        if self.menu_open:
            x = self.menu.winfo_x() + self.menu.winfo_width() + 6
            y = self.menu.winfo_y()
        else:
            x, y = self.pos()
            x = x + 20
            y = y + 20
        x = min(max(left + 4, x), right - mw - 4)
        y = min(max(top + 4, y), bottom - mh - 4)
        win.geometry(f"{mw}x{mh}+{int(x)}+{int(y)}")
        win.protocol("WM_DELETE_WINDOW", close)

    def open_proposals(self) -> None:
        """CRT suggestions box. Approval is a user click; Vex cannot drive this panel."""
        win = getattr(self, "_proposals_win", None)
        if win is not None:
            try:
                if win.winfo_exists():
                    win.lift()
                    win.attributes("-topmost", True)
                    return
            except tk.TclError:
                pass
        import threading
        import vex_proposals
        win = tk.Toplevel(self.root)
        self._proposals_win = win
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        bg, fg, muted = "#000000", "#33ff66", "#147a38"
        win.configure(bg=bg, highlightthickness=1, highlightbackground=fg)
        tk.Label(win, text="┌─ PROPOSALS ─", bg=bg, fg=fg, font=("Consolas", 9, "bold"),
                 anchor="w").pack(fill="x", padx=8, pady=(8, 2))
        box = tk.Text(win, width=48, height=16, bg=bg, fg=fg, relief="flat", bd=0,
                      font=("Consolas", 8), wrap="word", highlightthickness=0,
                      cursor="arrow", insertwidth=0)
        box.pack(fill="both", expand=True, padx=8, pady=4)
        box.tag_configure("meta", foreground=muted)
        box.tag_configure("sel", background="#0b3a18", foreground="#9affb5")
        status = tk.Label(win, text="Click a proposal to select it.", bg=bg, fg=muted,
                          font=("Consolas", 8), anchor="w", wraplength=340, justify="left")
        status.pack(fill="x", padx=8, pady=(0, 4))
        selected = {"id": None}
        show_failed = {"on": False}

        def _highlight():
            box.tag_remove("sel", "1.0", "end")
            pid = selected["id"]
            if pid:
                tag = "p:" + str(pid)
                try:
                    ranges = box.tag_ranges(tag)
                except tk.TclError:
                    ranges = ()
                if ranges:
                    box.tag_add("sel", ranges[0], ranges[-1])

        def render():
            box.configure(state="normal")
            box.delete("1.0", "end")
            items = vex_proposals.list_proposals(include_failed=show_failed["on"])
            hidden = 0 if show_failed["on"] else vex_proposals.failed_count()
            if not items:
                msg = "No open proposals. I can draft them; only you can approve.\n"
                if hidden:
                    msg = (
                        f"No open proposals. {hidden} failed are hidden "
                        "— toggle FAILED to see them.\n"
                    )
                box.insert("end", msg)
            for item in items[-12:]:
                pid = str(item.get("id") or "")
                tag = "p:" + pid
                start = box.index("end-1c")
                box.insert("end", vex_proposals.summary_text(item) + "\n", tag)
                box.insert("end", (item.get("rationale") or "") + "\n", ("meta", tag))
                note = (item.get("note") or "").strip()
                if note:
                    box.insert("end", "reason: " + note + "\n", ("meta", tag))
                if item.get("diff") and item.get("status") != "failed":
                    box.insert("end", (item.get("diff") or "")[:800] + "\n", ("meta", tag))
                box.insert("end", "\n", tag)
                box.tag_add(tag, start, "end-1c")
            box.configure(state="disabled")
            _highlight()
            if hidden and not selected["id"]:
                status.configure(
                    text=f"Click a proposal to select it. {hidden} failed hidden.",
                    fg=muted,
                )

        def on_click(event):
            try:
                index = box.index(f"@{event.x},{event.y}")
                tags = box.tag_names(index)
            except tk.TclError:
                return
            pid = None
            for tag in tags:
                if tag.startswith("p:"):
                    pid = tag[2:]
                    break
            if not pid:
                return
            selected["id"] = pid
            _highlight()
            status.configure(text=f"Selected #{pid}.", fg=fg)

        def _run_action(kind: str) -> None:
            pid = selected["id"]
            if not pid:
                status.configure(text="Select a proposal first.", fg=fg)
                return
            status.configure(text="Working…", fg=fg)

            def work():
                def progress(msg: str) -> None:
                    try:
                        win.after(0, lambda m=msg: status.configure(text=m, fg=fg))
                    except Exception:
                        pass

                try:
                    if kind == "approve":
                        r = vex_proposals.handle_approve(
                            pid, actor="operator", apply_now=True, restart=False,
                            on_progress=progress,
                        )
                    else:
                        r = vex_proposals.handle_deny(pid, actor="operator")
                    msg = r.get("message") or r.get("reason") or (
                        "Done." if r.get("ok") else "That didn't take."
                    )
                except Exception:
                    msg = "Something went sideways while I was working on that."

                def done():
                    try:
                        status.configure(text=msg, fg=fg)
                        render()
                    except Exception:
                        pass

                try:
                    win.after(0, done)
                except Exception:
                    pass

            threading.Thread(target=work, daemon=True).start()

        def on_approve():
            _run_action("approve")

        def on_deny():
            _run_action("deny")

        def on_approve_all():
            items = vex_proposals.pending_proposals()
            n = len(items)
            if not n:
                status.configure(text="No pending proposals to approve.", fg=fg)
                return
            try:
                from tkinter import messagebox
                ok = messagebox.askyesno(
                    "Approve All",
                    vex_proposals.approve_all_prompt(n),
                    parent=win,
                )
            except Exception:
                ok = False
            if not ok:
                return
            status.configure(text="Working…", fg=fg)

            def work():
                def progress(msg: str) -> None:
                    try:
                        win.after(0, lambda m=msg: status.configure(text=m, fg=fg))
                    except Exception:
                        pass
                try:
                    r = vex_proposals.handle_approve_all(
                        actor="operator", apply_now=True, restart=False,
                        on_progress=progress,
                    )
                    msg = r.get("message") or "Done."
                except Exception:
                    msg = "Something went sideways while I was working on those."

                def done():
                    try:
                        status.configure(text=msg, fg=fg)
                        render()
                    except Exception:
                        pass
                try:
                    win.after(0, done)
                except Exception:
                    pass

            threading.Thread(target=work, daemon=True).start()

        def on_toggle_failed():
            show_failed["on"] = not show_failed["on"]
            failed_btn.configure(text=("HIDE FAILED" if show_failed["on"] else "FAILED"))
            selected["id"] = None
            render()
            hidden = 0 if show_failed["on"] else vex_proposals.failed_count()
            if show_failed["on"]:
                status.configure(text="Showing failed proposals, with the reason for each.", fg=fg)
            elif hidden:
                status.configure(text=f"Click a proposal to select it. {hidden} failed hidden.", fg=muted)

        def close():
            win.destroy()
            self._proposals_win = None

        box.bind("<Button-1>", on_click)
        btns = tk.Frame(win, bg=bg)
        btns.pack(fill="x", padx=8, pady=(0, 8))
        for label, cmd in (("APPROVE", on_approve), ("APPROVE ALL", on_approve_all),
                           ("DENY", on_deny), ("CLOSE", close)):
            tk.Button(btns, text=label, command=cmd, bg=bg, fg=fg, activebackground=bg,
                      activeforeground="#9affb5", relief="solid", bd=1, font=("Consolas", 8),
                      cursor="hand2").pack(side="left", padx=2)
        failed_btn = tk.Button(btns, text="FAILED", command=on_toggle_failed, bg=bg, fg=fg,
                               activebackground=bg, activeforeground="#9affb5", relief="solid",
                               bd=1, font=("Consolas", 8), cursor="hand2")
        failed_btn.pack(side="left", padx=2)
        render()
        win.update_idletasks()
        mw, mh = max(win.winfo_reqwidth(), 360), max(win.winfo_reqheight(), 320)
        left, top, right, bottom = work_area()
        if self.menu_open:
            x = self.menu.winfo_x() + self.menu.winfo_width() + 6
            y = self.menu.winfo_y()
        else:
            x = self.root.winfo_x() + WIN_W + 6
            y = self.root.winfo_y()
        x = min(max(left + 4, x), right - mw - 4)
        y = min(max(top + 4, y), bottom - mh - 4)
        win.geometry(f"{mw}x{mh}+{int(x)}+{int(y)}")

    def open_phone_link(self) -> None:
        phone_link.open_phone_window(self)

    def phone_action(self, action: str) -> dict:
        ok, reason = self.do_action(action)
        return {
            "ok": bool(ok),
            "reason": reason,
            "line": self.state.get("last_line") or "",
            "status": phone_link.snapshot(self),
        }

    def phone_chat(self, text: str) -> dict:
        text = (text or "").strip()
        try:
            import vex_commands
            handled = vex_commands.respond(self, text)
        except Exception:
            handled = None
        if handled:
            line = (handled.get("text") or "").strip()

            def _show() -> None:
                if line:
                    self.show_bubble(line)
                    if self.menu_open:
                        shown = text
                        try:
                            import vex_money
                            shown = vex_money.redact_secrets(text)
                        except Exception:
                            shown = text
                        self.menu.append_chat("you", shown)
                        self.menu.append_chat("vex", line)
                self.talk_until = time.time() + 2.6

            try:
                self.root.after(0, _show)
            except Exception:
                pass
            return handled
        if self._chat_busy:
            return {"text": "One moment — still thinking.", "source": "busy"}
        done = threading.Event()
        box: dict = {}
        self._chat_busy = True

        def work() -> None:
            try:
                result = cloud.converse(text, self.state, self.mind)
            except Exception:
                result = {
                    "text": brain.reply(text, self.state, allow_network=False, mind=self.mind),
                    "source": "offline-fallback",
                    "model": None,
                    "tools_used": [],
                    "extracted": 0,
                }

            def finish() -> None:
                try:
                    self._on_chat_result(text, result)
                except Exception:
                    self._chat_busy = False
                box["result"] = result
                done.set()

            try:
                self.root.after(0, finish)
            except Exception:
                self._chat_busy = False
                box["result"] = result
                done.set()

        threading.Thread(target=work, daemon=True, name="vex-phone-chat").start()
        if not done.wait(45):
            return {"text": "Still thinking — try again in a moment.", "source": "timeout"}
        return box.get("result") or {}

    def phone_dream(self, kind: str) -> dict:
        kind = "deep" if (kind or "").lower() == "deep" else "short"
        now = time.time()
        last = float(self.state.get("last_dream_at") or 0)
        if last and (now - last) < 20:
            return {"ok": False, "error": "Too soon — let that last dream settle.", "text": ""}
        if self._dream_busy:
            return {"ok": False, "error": "Already dreaming.", "text": ""}
        done = threading.Event()
        box: dict = {}
        self._dream_busy = True

        def work() -> None:
            text = ""
            source = "local"
            try:
                if kind == "deep":
                    health = None
                    try:
                        health = tools.cached_health()
                    except Exception:
                        health = None
                    result = dreams.run_deep_cycle(self.state, self.mind, health)
                    text = (result or {}).get("text") or ""
                    source = (result or {}).get("source") or "local"
                else:
                    try:
                        text = cloud.compose_dream(dict(self.state), self.mind) or ""
                        if text:
                            source = "groq"
                    except Exception:
                        text = ""
                    if not text:
                        text = dreams.offline_dream(self.mind)
                        source = "local"
            except Exception:
                text, source = "", "local"

            def finish() -> None:
                try:
                    if kind == "deep":
                        self._dream_busy = False
                        try:
                            st.persist(self.state)
                            self.mind.save()
                        except Exception:
                            pass
                        if text:
                            self._dreaming_until = time.time() + 14
                            self.show_bubble(text)
                            if self.menu_open:
                                self.menu.append_chat("meta", "deep dream:")
                                self.menu.append_chat("vex", text)
                                self.menu.refresh()
                            self.redraw(force=True)
                    else:
                        self._finish_dream(text, source, force=True)
                except Exception:
                    self._dream_busy = False
                box["result"] = {"ok": bool(text), "text": text, "source": source, "kind": kind}
                done.set()

            try:
                self.root.after(0, finish)
            except Exception:
                self._dream_busy = False
                box["result"] = {"ok": bool(text), "text": text, "source": source, "kind": kind}
                done.set()

        threading.Thread(target=work, daemon=True, name="vex-phone-dream").start()
        timeout = 60 if kind == "deep" else 40
        if not done.wait(timeout):
            return {"ok": False, "error": "Dream timed out. Try again.", "text": ""}
        return box.get("result") or {"ok": False, "error": "dream failed", "text": ""}

    def quit_pet(self) -> None:
        try:
            import vex_voice
            vex_voice.detach()
        except Exception:
            pass
        try:
            if self.governor is not None:
                self.governor.observe("quit")
        except Exception:
            pass
        write_quit_flag()
        try:
            x, y = self.pos()
            self.state["pos_x"] = x
            self.state["pos_y"] = y
            st.persist(self.state)
            self.mind.save()
        except Exception:
            pass
        release_lock()
        try:
            phone_link.stop_tunnel(getattr(self, "phone_tunnel", None))
        except Exception:
            pass
        try:
            phone_link.stop(getattr(self, "phone_server", None))
        except Exception:
            pass
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def main() -> int:
    install_crash_log()
    if not acquire_lock():
        # Already living on this desktop.
        return 0
    clear_quit_flag()
    try:
        import vex_perf
        vex_perf.rotate_crash_log(crash_log_path())
    except Exception:
        pass
    append_crash("start", "pet.py started")
    try:
        ensure_watchdog()
        PetApp().run()
    except Exception:
        append_crash("main", traceback.format_exc())
        raise
    finally:
        release_lock()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
