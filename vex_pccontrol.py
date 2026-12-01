"""Batch 37 — local PC control.

Natural-language commands are handled on this machine first. Only allowlisted
action types run; there is no arbitrary shell and no user-supplied process
arguments. No new paid cloud calls. The audit log records action types only,
never app names, URLs, paths or other contents.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

ASK_SECONDS = 10
COUNTDOWN_SECONDS = 10

ACTION_TYPES = frozenset({
    "open_app", "open_url", "open_folder",
    "volume_up", "volume_down", "volume_mute", "volume_unmute", "volume_set",
    "lock", "sleep", "restart", "shutdown",
    "run_routine", "add_routine", "edit_routine", "delete_routine", "list_routines",
    "pc_control_on", "pc_control_off", "pc_control_status", "open_routines_window",
    "add_folder_alias", "delete_folder_alias",
})

CONFIRM_TYPES = frozenset({"sleep", "restart", "shutdown"})

# Shortcut display names (and stems) we will not launch from chat.
# Opening these is too close to shell / admin tools.
_BLOCKED_SHORTCUTS = frozenset({
    "command prompt", "windows powershell", "windows powershell (x86)",
    "powershell", "powershell ise", "windows powershell ise",
    "git bash", "git cmd", "git bash / cmd",
    "registry editor", "regedit", "run", "services", "services.msc",
    "task scheduler", "system configuration", "msconfig",
    "windows memory diagnostic", "resource monitor",
    "computer management", "event viewer", "component services",
    "iscsi initiator", "odbc data sources (32-bit)", "odbc data sources (64-bit)",
    "odbc data sources", "windows defender firewall with advanced security",
    "recovery drive", "create a system image", "create a system repair disc",
    "windows powershell (x86) ise",
})

_BLOCKED_NAME_PARTS = ("uninstall", "format")

RESERVED_OPEN = frozenset({
    "memory", "memories", "sales", "phone", "proposals", "dreams", "dream",
    "core", "vex core", "laser", "talk", "settings", "menu", "help",
    "save folder", "folder",
})

RESERVED_SEARCH = frozenset({"memory", "memories", "notes"})

DEFAULT_APP_ALIASES = {
    "chrome": "Google Chrome",
    "google chrome": "Google Chrome",
    "edge": "Microsoft Edge",
    "microsoft edge": "Microsoft Edge",
    "vs code": "Visual Studio Code",
    "vscode": "Visual Studio Code",
    "visual studio code": "Visual Studio Code",
    "notepad": "Notepad",
    "explorer": "File Explorer",
    "file explorer": "File Explorer",
    "paint": "Paint",
    "snip": "Snipping Tool",
    "snipping tool": "Snipping Tool",
    "wordpad": "WordPad",
    "word pad": "WordPad",
    "ollama": "Ollama",
    "discord": "Discord",
    "spotify": "Spotify",
    "firefox": "Firefox",
    "steam": "Steam",
    "slack": "Slack",
    "calculator": "Calculator",
    "calc": "Calculator",
    "onedrive": "OneDrive",
    "replit": "Replit",
    "grok bot": "Grok Bot",
    "vex": "Vex",
}

SITE_ALIASES = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "reddit": "https://www.reddit.com",
    "twitter": "https://x.com",
    "facebook": "https://www.facebook.com",
    "netflix": "https://www.netflix.com",
    "twitch": "https://www.twitch.tv",
    "wikipedia": "https://en.wikipedia.org",
    "outlook": "https://outlook.live.com",
    "maps": "https://maps.google.com",
    "drive": "https://drive.google.com",
    "youtube.com": "https://www.youtube.com",
    "google.com": "https://www.google.com",
}

_FOLDER_KEYS = {
    "downloads": "downloads",
    "download": "downloads",
    "my downloads": "downloads",
    "documents": "documents",
    "document": "documents",
    "docs": "documents",
    "my documents": "documents",
    "my docs": "documents",
    "desktop": "desktop",
    "my desktop": "desktop",
    "pictures": "pictures",
    "photos": "pictures",
    "music": "music",
    "videos": "videos",
    "vex": "vex",
    "vex folder": "vex",
    "the vex folder": "vex",
    "vex app": "vex",
    "vex save": "vex_save",
    "vex save folder": "vex_save",
    "save folder": "vex_save",
    "vex data": "vex_save",
}

_UNSAFE_APP = re.compile(r"[;&|`$<>\r\n()\[\]{}\\]|&&|\|\||\.\.")
_PC = r"(?:the\s+|this\s+|my\s+)?(?:pc|computer|machine|laptop|windows)"

_VOL_SET = re.compile(
    r"^(?:(?:set|change|turn)\s+(?:the\s+)?volume(?:\s+to)?|"
    r"volume(?:\s+to)?|vol(?:ume)?)\s+(\d{1,3})\s*%?$",
    re.I,
)
_VOL_UP = re.compile(
    r"^(?:(?:turn|put)\s+(?:the\s+)?volume\s+up|turn\s+up\s+(?:the\s+)?volume|"
    r"volume\s+up|vol(?:ume)?\s+up|louder)$",
    re.I,
)
_VOL_DOWN = re.compile(
    r"^(?:(?:turn|put)\s+(?:the\s+)?volume\s+down|turn\s+down\s+(?:the\s+)?volume|"
    r"volume\s+down|vol(?:ume)?\s+down|quieter)$",
    re.I,
)
_VOL_MUTE = re.compile(r"^(?:mute(?:\s+(?:the\s+)?(?:volume|pc|computer|sound|audio))?)$", re.I)
_VOL_UNMUTE = re.compile(r"^(?:unmute(?:\s+(?:the\s+)?(?:volume|pc|computer|sound|audio))?)$", re.I)

_LOCK = re.compile(rf"^(?:lock(?:\s+{_PC}|\s+workstation)?)$", re.I)
_SLEEP = re.compile(
    rf"^(?:(?:put|send)\s+{_PC}\s+to\s+sleep|sleep\s+{_PC}|{_PC}\s+sleep)$",
    re.I,
)
_RESTART = re.compile(
    rf"^(?:restart(?:\s+{_PC})?|reboot(?:\s+{_PC})?|restart\s+windows)$",
    re.I,
)
_SHUTDOWN = re.compile(
    rf"^(?:shut\s*down(?:\s+{_PC})?|(?:power\s+off|turn\s+off)\s+{_PC})$",
    re.I,
)

_OPEN = re.compile(r"^(?:open|launch|start)\s+(.+)$", re.I)
_GOOGLE = re.compile(
    r"^(?:search\s+google\s+for|google\s+search(?:\s+for)?|google\s+for)\s+(.+)$",
    re.I,
)
_YOUTUBE = re.compile(
    r"^(?:search\s+youtube\s+for|youtube\s+search(?:\s+for)?|search\s+yt\s+for)\s+(.+)$",
    re.I,
)
_SEARCH = re.compile(r"^(?:search\s+(?:the\s+web\s+)?for|search)\s+(.+)$", re.I)

_ADD_ROUTINE = re.compile(r"^add\s+pc\s+routine\s+([^:]+):\s*(.+)$", re.I)
_EDIT_ROUTINE = re.compile(r"^edit\s+pc\s+routine\s+([^:]+):\s*(.+)$", re.I)
_DEL_ROUTINE = re.compile(r"^(?:delete|drop|remove)\s+pc\s+routine\s+(.+)$", re.I)
_RUN_PC_ROUTINE = re.compile(r"^run\s+pc\s+routine\s+(.+)$", re.I)
_RUN_NAMED = re.compile(r"^run\s+(.+)$", re.I)
_FOLDER_ALIAS = re.compile(
    r"^(?:alias|add)\s+folder\s+(\S+)\s+(?:as|to|at|=)\s+(.+)$", re.I,
)
_DEL_FOLDER_ALIAS = re.compile(
    r"^(?:delete|drop|remove)\s+folder\s+alias\s+(.+)$", re.I,
)

_YES = frozenset({"yes", "y", "confirm", "do it", "yeah", "yep"})
_NO = frozenset({"no", "n", "cancel", "stop", "abort", "don't", "dont", "nope"})


@dataclass(frozen=True)
class Shortcut:
    name: str
    path: str


@dataclass
class Action:
    type: str
    query: str = ""
    url: str = ""
    folder: str = ""
    percent: int | None = None
    name: str = ""
    steps: list[dict[str, Any]] = field(default_factory=list)
    path: str = ""


@dataclass
class ConfirmSession:
    action: Action
    phase: str  # "ask" | "countdown"
    ask_deadline: float
    exec_deadline: float = 0.0
    follow_on: list[Action] = field(default_factory=list)


class Hooks:
    """Injectable OS operations so tests never touch the real machine."""

    def __init__(self, **kw: Any) -> None:
        self.startfile: Callable[[str], None] | None = kw.get("startfile")
        self.open_url: Callable[[str], None] | None = kw.get("open_url")
        self.open_folder: Callable[[str], None] | None = kw.get("open_folder")
        self.volume: Callable[..., Any] | None = kw.get("volume")
        self.lock: Callable[[], None] | None = kw.get("lock")
        self.sleep: Callable[[], None] | None = kw.get("sleep")
        self.restart: Callable[[], None] | None = kw.get("restart")
        self.shutdown: Callable[[], None] | None = kw.get("shutdown")
        self.list_shortcuts: Callable[[], list[Shortcut]] | None = kw.get("list_shortcuts")
        self.known_folders: Callable[[], dict[str, str]] | None = kw.get("known_folders")
        self.is_dir: Callable[[str], bool] | None = kw.get("is_dir")
        self.clock: Callable[[], float] | None = kw.get("clock")


# ---------------------------------------------------------------------------
# Paths and persistence
# ---------------------------------------------------------------------------

_CTL: Controller | None = None
_PATH_OVERRIDE: Path | None = None


def reset_for_tests() -> None:
    global _CTL, _PATH_OVERRIDE
    _CTL = None
    _PATH_OVERRIDE = None


def _save_dir() -> Path:
    try:
        import state as st
        return st.save_dir()
    except Exception:
        return Path(os.environ.get("VEX_SAVE_DIR") or Path.cwd())


def default_path() -> Path:
    if _PATH_OVERRIDE is not None:
        return Path(_PATH_OVERRIDE)
    env = os.environ.get("VEX_PCCONTROL")
    if env:
        return Path(env)
    return _save_dir() / "pc_control.json"


def audit_path() -> Path:
    env = os.environ.get("VEX_PCCONTROL_AUDIT")
    if env:
        return Path(env)
    return default_path().with_name("pc_control_audit.jsonl")


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _now(hooks: Hooks | None = None) -> float:
    if hooks and hooks.clock:
        return float(hooks.clock())
    return time.time()


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

def shortcut_dirs() -> list[Path]:
    dirs: list[Path] = []
    appdata = os.environ.get("APPDATA") or ""
    progdata = os.environ.get("PROGRAMDATA") or r"C:\ProgramData"
    userprofile = os.environ.get("USERPROFILE") or str(Path.home())
    public = os.environ.get("PUBLIC") or r"C:\Users\Public"
    candidates = [
        Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" if appdata else None,
        Path(progdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(userprofile) / "Desktop",
        Path(public) / "Desktop",
    ]
    for p in candidates:
        if p is not None:
            dirs.append(p)
    return dirs


def discover_shortcuts() -> list[Shortcut]:
    found: list[Shortcut] = []
    seen: set[str] = set()
    for root in shortcut_dirs():
        if not root.is_dir():
            continue
        try:
            for p in root.rglob("*.lnk"):
                name = p.stem
                key = name.lower()
                if key in seen:
                    continue
                seen.add(key)
                found.append(Shortcut(name=name, path=str(p)))
        except OSError:
            continue
    return found


def default_known_folders() -> dict[str, str]:
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    return {
        "downloads": str(home / "Downloads"),
        "documents": str(home / "Documents"),
        "desktop": str(home / "Desktop"),
        "pictures": str(home / "Pictures"),
        "music": str(home / "Music"),
        "videos": str(home / "Videos"),
        "vex": str(Path(__file__).resolve().parent),
        "vex_save": str(_save_dir()),
    }


def is_blocked_shortcut(name: str) -> bool:
    n = _norm(name)
    if n in _BLOCKED_SHORTCUTS:
        return True
    for part in _BLOCKED_NAME_PARTS:
        if part in n:
            return True
    return False


def _norm(s: str) -> str:
    s = (s or "").strip().lower()
    s = s.replace(".lnk", "")
    s = re.sub(r"\s+", " ", s)
    return s


def _safe_http_url(url: str) -> str | None:
    """Allow only public http(s). No DNS lookup (box/offline safe); no credentials."""
    import ipaddress
    raw = (url or "").strip()
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    if parts.username or parts.password:
        return None
    host = (parts.hostname or "").strip().strip("[]").lower()
    if not host or host == "localhost" or host.endswith(".local"):
        return None
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            return None
    except ValueError:
        if "." not in host or ".." in host:
            return None
    return urllib.parse.urlunsplit(parts)


def _looks_like_url(text: str) -> str | None:
    raw = (text or "").strip()
    if re.match(r"^https?://", raw, re.I):
        return _safe_http_url(raw)
    if re.match(r"^[a-z0-9-]+(\.[a-z0-9-]+)+(/.*)?$", raw, re.I):
        return _safe_http_url("https://" + raw)
    return None


def _clean_app_query(q: str) -> str | None:
    q = (q or "").strip().strip(" .\"'")
    q = re.sub(r"^(the\s+|my\s+|app\s+)", "", q, flags=re.I)
    q = re.sub(r"\s+(app|application)$", "", q, flags=re.I).strip()
    if not q or _UNSAFE_APP.search(q):
        return None
    if "/" in q or "\\" in q or ":" in q:
        return None
    if len(q) > 80:
        return None
    return q


# ---------------------------------------------------------------------------
# Windows OS hooks (never used in tests)
# ---------------------------------------------------------------------------

def _win_startfile(path: str) -> None:
    os.startfile(path)  # type: ignore[attr-defined]


def _win_open_url(url: str) -> None:
    import webbrowser
    webbrowser.open(url)


def _win_open_folder(path: str) -> None:
    os.startfile(path)  # type: ignore[attr-defined]


def _win_volume(op: str, percent: int | None = None) -> int | None:
    """Set or nudge volume. Prefer pycaw if already installed, then COM, then keys."""
    if os.name != "nt":
        raise RuntimeError("volume is only available on Windows")
    got = _volume_pycaw(op, percent)
    if got is not None:
        return got
    got = _volume_com(op, percent)
    if got is not None:
        return got
    return _volume_keys(op, percent)


def _volume_pycaw(op: str, percent: int | None) -> int | None:
    try:
        from ctypes import cast, POINTER
        from comtypes import CLSCTX_ALL  # type: ignore
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume  # type: ignore
        devices = AudioUtilities.GetSpeakers()
        interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        vol = cast(interface, POINTER(IAudioEndpointVolume))
        if op == "get":
            return int(round(float(vol.GetMasterVolumeLevelScalar()) * 100))
        if op == "mute":
            vol.SetMute(1, None)
            return 0
        if op == "unmute":
            vol.SetMute(0, None)
            return int(round(float(vol.GetMasterVolumeLevelScalar()) * 100))
        if op == "set" and percent is not None:
            vol.SetMasterVolumeLevelScalar(max(0, min(100, percent)) / 100.0, None)
            vol.SetMute(0, None)
            return max(0, min(100, percent))
        if op == "up":
            cur = float(vol.GetMasterVolumeLevelScalar())
            nxt = min(1.0, cur + 0.06)
            vol.SetMasterVolumeLevelScalar(nxt, None)
            vol.SetMute(0, None)
            return int(round(nxt * 100))
        if op == "down":
            cur = float(vol.GetMasterVolumeLevelScalar())
            nxt = max(0.0, cur - 0.06)
            vol.SetMasterVolumeLevelScalar(nxt, None)
            return int(round(nxt * 100))
    except Exception:
        return None
    return None


def _volume_com(op: str, percent: int | None) -> int | None:
    try:
        import ctypes
        from ctypes import POINTER, HRESULT, c_float, c_int, c_void_p, POINTER as P
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", wintypes.BYTE * 8),
            ]

            def __init__(self, s: str) -> None:
                s = s.strip("{}")
                p = s.split("-")
                self.Data1 = int(p[0], 16)
                self.Data2 = int(p[1], 16)
                self.Data3 = int(p[2], 16)
                b = bytes.fromhex(p[3] + p[4])
                for i in range(8):
                    self.Data4[i] = b[i]

        class IUnknownVtbl(ctypes.Structure):
            _fields_ = [
                ("QueryInterface", ctypes.c_void_p),
                ("AddRef", ctypes.c_void_p),
                ("Release", ctypes.c_void_p),
            ]

        ole32 = ctypes.windll.ole32
        ole32.CoInitialize(None)

        CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
        IID_IMMDeviceEnumerator = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        IID_IAudioEndpointVolume = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")

        enumerator = c_void_p()
        hr = ole32.CoCreateInstance(
            ctypes.byref(CLSID_MMDeviceEnumerator),
            None,
            1,  # CLSCTX_INPROC_SERVER
            ctypes.byref(IID_IMMDeviceEnumerator),
            ctypes.byref(enumerator),
        )
        if hr != 0 or not enumerator:
            return None

        # IMMDeviceEnumerator vtable: 3=EnumAudioEndpoints, 4=GetDefaultAudioEndpoint
        class ENUMERATOR(ctypes.Structure):
            _fields_ = [("lpVtbl", ctypes.POINTER(ctypes.c_void_p))]

        enum = ctypes.cast(enumerator, ctypes.POINTER(ENUMERATOR))
        vtbl = enum.contents.lpVtbl
        GetDefaultAudioEndpoint = ctypes.WINFUNCTYPE(
            HRESULT, c_void_p, c_int, c_int, ctypes.POINTER(c_void_p)
        )(vtbl[4])
        device = c_void_p()
        hr = GetDefaultAudioEndpoint(enum, 0, 1, ctypes.byref(device))  # eRender, eMultimedia
        if hr != 0 or not device:
            return None

        class DEVICE(ctypes.Structure):
            _fields_ = [("lpVtbl", ctypes.POINTER(ctypes.c_void_p))]

        dev = ctypes.cast(device, ctypes.POINTER(DEVICE))
        Activate = ctypes.WINFUNCTYPE(
            HRESULT, c_void_p, ctypes.POINTER(GUID), wintypes.DWORD, c_void_p, ctypes.POINTER(c_void_p)
        )(dev.contents.lpVtbl[3])
        endpoint = c_void_p()
        hr = Activate(dev, ctypes.byref(IID_IAudioEndpointVolume), 1, None, ctypes.byref(endpoint))
        if hr != 0 or not endpoint:
            return None

        class ENDPOINT(ctypes.Structure):
            _fields_ = [("lpVtbl", ctypes.POINTER(ctypes.c_void_p))]

        ep = ctypes.cast(endpoint, ctypes.POINTER(ENDPOINT))
        vt = ep.contents.lpVtbl
        # IAudioEndpointVolume: 7 SetMasterVolumeLevelScalar, 9 GetMasterVolumeLevelScalar, 14 SetMute
        SetScalar = ctypes.WINFUNCTYPE(HRESULT, c_void_p, c_float, c_void_p)(vt[7])
        GetScalar = ctypes.WINFUNCTYPE(HRESULT, c_void_p, ctypes.POINTER(c_float))(vt[9])
        SetMute = ctypes.WINFUNCTYPE(HRESULT, c_void_p, c_int, c_void_p)(vt[14])
        GetMute = ctypes.WINFUNCTYPE(HRESULT, c_void_p, ctypes.POINTER(c_int))(vt[15])

        def _get() -> int:
            val = c_float()
            GetScalar(ep, ctypes.byref(val))
            return int(round(max(0.0, min(1.0, val.value)) * 100))

        if op == "get":
            return _get()
        if op == "mute":
            SetMute(ep, 1, None)
            return 0
        if op == "unmute":
            SetMute(ep, 0, None)
            return _get()
        if op == "set" and percent is not None:
            pct = max(0, min(100, int(percent)))
            SetScalar(ep, c_float(pct / 100.0), None)
            SetMute(ep, 0, None)
            return pct
        if op == "up":
            nxt = min(100, _get() + 6)
            SetScalar(ep, c_float(nxt / 100.0), None)
            SetMute(ep, 0, None)
            return nxt
        if op == "down":
            nxt = max(0, _get() - 6)
            SetScalar(ep, c_float(nxt / 100.0), None)
            return nxt
        return _get()
    except Exception:
        return None


def _volume_keys(op: str, percent: int | None) -> int | None:
    import ctypes
    VK_MUTE, VK_DOWN, VK_UP = 0xAD, 0xAE, 0xAF
    KEYUP = 0x0002

    def tap(vk: int, n: int = 1) -> None:
        for _ in range(max(0, n)):
            ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
            ctypes.windll.user32.keybd_event(vk, 0, KEYUP, 0)

    if op == "mute":
        tap(VK_MUTE)
        return 0
    if op == "unmute":
        tap(VK_MUTE)
        tap(VK_UP)
        tap(VK_DOWN)
        return None
    if op == "up":
        tap(VK_UP)
        return None
    if op == "down":
        tap(VK_DOWN)
        return None
    if op == "set" and percent is not None:
        pct = max(0, min(100, int(percent)))
        # Typical step is 2%. Drive to 0, then back up.
        tap(VK_DOWN, 60)
        tap(VK_UP, int(round(pct / 2)))
        return pct
    return None


def _win_lock() -> None:
    import ctypes
    ctypes.windll.user32.LockWorkStation()


def _win_sleep() -> None:
    import ctypes
    # SetSuspendState(hibernate=False, forceCritical=False, disableWakeEvent=False)
    ctypes.windll.powrprof.SetSuspendState(0, 0, 0)


def _win_exit_windows(flag: int) -> None:
    """Restart or shut down via ExitWindowsEx after enabling SeShutdownPrivilege."""
    import ctypes
    from ctypes import wintypes

    adv = ctypes.windll.advapi32
    kernel = ctypes.windll.kernel32
    user32 = ctypes.windll.user32

    TOKEN_ADJUST_PRIVILEGES = 0x0020
    TOKEN_QUERY = 0x0008
    SE_PRIVILEGE_ENABLED = 0x00000002

    class LUID(ctypes.Structure):
        _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

    class LUID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Luid", LUID), ("Attributes", wintypes.DWORD)]

    class TOKEN_PRIVILEGES(ctypes.Structure):
        _fields_ = [("PrivilegeCount", wintypes.DWORD),
                    ("Privileges", LUID_AND_ATTRIBUTES * 1)]

    h_token = wintypes.HANDLE()
    if not adv.OpenProcessToken(kernel.GetCurrentProcess(),
                                TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY,
                                ctypes.byref(h_token)):
        raise OSError("could not open process token")
    luid = LUID()
    if not adv.LookupPrivilegeValueW(None, "SeShutdownPrivilege", ctypes.byref(luid)):
        raise OSError("could not lookup shutdown privilege")
    tp = TOKEN_PRIVILEGES()
    tp.PrivilegeCount = 1
    tp.Privileges[0].Luid = luid
    tp.Privileges[0].Attributes = SE_PRIVILEGE_ENABLED
    adv.AdjustTokenPrivileges(h_token, False, ctypes.byref(tp), 0, None, None)
    EWX_FORCEIFHUNG = 0x00000010
    SHTDN_REASON_MAJOR_OTHER = 0x00000000
    SHTDN_REASON_FLAG_PLANNED = 0x80000000
    reason = SHTDN_REASON_MAJOR_OTHER | SHTDN_REASON_FLAG_PLANNED
    if not user32.ExitWindowsEx(flag | EWX_FORCEIFHUNG, reason):
        raise OSError("ExitWindowsEx failed")


def _win_restart() -> None:
    _win_exit_windows(0x00000002)  # EWX_REBOOT


def _win_shutdown() -> None:
    _win_exit_windows(0x00000008)  # EWX_POWEROFF


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def parse_intent(text: str) -> Action | None:
    """Return a single allowlisted action, or None if this is not a PC command."""
    raw = (text or "").strip()
    if not raw:
        return None
    raw = re.sub(r"^vex[,\s:]+", "", raw, flags=re.I).strip()
    raw = raw.rstrip(".!?")
    low = raw.lower().strip()
    if not low:
        return None

    # Leave Batch 34 learned-routine commands alone.
    if re.match(r"^run\s+routine\s+\d+", low):
        return None
    if re.match(r"^(?:approve|drop|delete)\s+routine\s+\d+", low):
        return None
    if low in {"routines", "show routines", "list routines"}:
        return None

    if low in {"pc control on", "enable pc control", "turn on pc control"}:
        return Action("pc_control_on")
    if low in {"pc control off", "disable pc control", "turn off pc control"}:
        return Action("pc_control_off")
    if low in {"pc control", "pc control status"}:
        return Action("pc_control_status")
    if low in {"pc routines", "open pc routines", "open pc control",
               "pc control window", "show pc routines", "open routines window"}:
        return Action("open_routines_window")

    if _LOCK.fullmatch(low):
        return Action("lock")
    if _SLEEP.fullmatch(low):
        return Action("sleep")
    if _RESTART.fullmatch(low):
        return Action("restart")
    if _SHUTDOWN.fullmatch(low):
        return Action("shutdown")

    if _VOL_SET.fullmatch(low):
        m = _VOL_SET.fullmatch(low)
        n = int(m.group(1))
        if n > 100:
            return None
        return Action("volume_set", percent=n)
    if _VOL_UP.fullmatch(low):
        return Action("volume_up")
    if _VOL_DOWN.fullmatch(low):
        return Action("volume_down")
    if _VOL_MUTE.fullmatch(low):
        return Action("volume_mute")
    if _VOL_UNMUTE.fullmatch(low):
        return Action("volume_unmute")

    m = _ADD_ROUTINE.fullmatch(raw)
    if m:
        steps = parse_steps(m.group(2))
        if not steps:
            return None
        return Action("add_routine", name=m.group(1).strip(), steps=[_step_dict(s) for s in steps])
    m = _EDIT_ROUTINE.fullmatch(raw)
    if m:
        steps = parse_steps(m.group(2))
        if not steps:
            return None
        return Action("edit_routine", name=m.group(1).strip(), steps=[_step_dict(s) for s in steps])
    m = _DEL_ROUTINE.fullmatch(raw)
    if m:
        return Action("delete_routine", name=m.group(1).strip())
    m = _RUN_PC_ROUTINE.fullmatch(raw)
    if m:
        return Action("run_routine", name=m.group(1).strip())
    if low in {"list pc routines", "show pc routines list"}:
        return Action("list_routines")
    # Generic "run NAME" is resolved later against saved routines only.

    m = _FOLDER_ALIAS.fullmatch(raw)
    if m:
        return Action("add_folder_alias", name=m.group(1).strip(), path=m.group(2).strip().strip('"'))
    m = _DEL_FOLDER_ALIAS.fullmatch(raw)
    if m:
        return Action("delete_folder_alias", name=m.group(1).strip())

    m = _GOOGLE.fullmatch(raw)
    if m:
        return _search_action("google", m.group(1))
    m = _YOUTUBE.fullmatch(raw)
    if m:
        return _search_action("youtube", m.group(1))
    m = _SEARCH.fullmatch(raw)
    if m:
        q = m.group(1).strip()
        if _norm(q) in RESERVED_SEARCH:
            return None
        return _search_action("google", q)

    m = _OPEN.fullmatch(raw)
    if m:
        return _parse_open(m.group(1).strip())

    return None


def _step_dict(action: Action) -> dict[str, Any]:
    d: dict[str, Any] = {"type": action.type}
    if action.query:
        d["query"] = action.query
    if action.url:
        d["url"] = action.url
    if action.folder:
        d["folder"] = action.folder
    if action.percent is not None:
        d["percent"] = action.percent
    if action.name:
        d["name"] = action.name
    if action.path:
        d["path"] = action.path
    return d


def action_from_step(step: dict[str, Any]) -> Action | None:
    typ = str(step.get("type") or "")
    if typ not in ACTION_TYPES or typ in {
        "run_routine", "add_routine", "edit_routine", "delete_routine",
        "list_routines", "pc_control_on", "pc_control_off", "pc_control_status",
        "open_routines_window", "add_folder_alias", "delete_folder_alias",
    }:
        return None
    return Action(
        typ,
        query=str(step.get("query") or ""),
        url=str(step.get("url") or ""),
        folder=str(step.get("folder") or ""),
        percent=step.get("percent"),
        name=str(step.get("name") or ""),
        path=str(step.get("path") or ""),
    )


def parse_steps(text: str) -> list[Action] | None:
    chunks = re.split(r"\s*(?:,|;| then )\s*", (text or "").strip(), flags=re.I)
    steps: list[Action] = []
    for chunk in chunks:
        chunk = chunk.strip()
        if not chunk:
            continue
        act = parse_intent(chunk)
        if act is None or act.type in {
            "add_routine", "edit_routine", "delete_routine", "run_routine",
            "list_routines", "pc_control_on", "pc_control_off", "pc_control_status",
            "open_routines_window", "add_folder_alias", "delete_folder_alias",
        }:
            return None
        steps.append(act)
    if not steps or len(steps) > 12:
        return None
    return steps


def _search_action(engine: str, query: str) -> Action | None:
    q = (query or "").strip()
    if not q or _UNSAFE_APP.search(q):
        # Search queries may contain punctuation; only reject shell metacharacters.
        if re.search(r"[;&|`$<>\r\n]|&&|\|\|", q):
            return None
    if not q or len(q) > 200:
        return None
    if engine == "youtube":
        url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(q)
    else:
        url = "https://www.google.com/search?q=" + urllib.parse.quote_plus(q)
    safe = _safe_http_url(url)
    if not safe:
        return None
    return Action("open_url", url=safe)


def _parse_open(target: str) -> Action | None:
    t = (target or "").strip()
    t = re.sub(r"^(the\s+|my\s+)", "", t, flags=re.I).strip()
    t = re.sub(r"\s+folder$", "", t, flags=re.I).strip() if _norm(t) not in {"vex folder", "save folder", "vex save folder"} else t
    # Re-strip "folder" only after known-folder lookup prep.
    key_try = _norm(t)
    key_nofolder = _norm(re.sub(r"\s+folder$", "", t, flags=re.I))
    if key_try in RESERVED_OPEN or key_nofolder in RESERVED_OPEN:
        return None

    url = _looks_like_url(t)
    if url:
        return Action("open_url", url=url)
    alias = SITE_ALIASES.get(key_try) or SITE_ALIASES.get(key_nofolder)
    if alias:
        safe = _safe_http_url(alias)
        if safe:
            return Action("open_url", url=safe)

    folder_key = _FOLDER_KEYS.get(key_try) or _FOLDER_KEYS.get(key_nofolder)
    if folder_key:
        return Action("open_folder", folder=folder_key)

    q = _clean_app_query(t)
    if not q:
        return None
    if _norm(q) in RESERVED_OPEN:
        return None
    return Action("open_app", query=q)


# ---------------------------------------------------------------------------
# Controller
# ---------------------------------------------------------------------------

class Controller:
    def __init__(self, path: Path | None = None, hooks: Hooks | None = None) -> None:
        self.path = Path(path) if path is not None else default_path()
        self.hooks = hooks or Hooks()
        self.confirm: ConfirmSession | None = None
        self._shortcuts: list[Shortcut] | None = None
        self.enabled = False
        self.app_aliases: dict[str, str] = dict(DEFAULT_APP_ALIASES)
        self.folder_aliases: dict[str, str] = {}
        self.routines: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        try:
            if not self.path.is_file():
                return
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(data, dict):
            return
        self.enabled = bool(data.get("enabled", False))
        aliases = data.get("app_aliases") or {}
        if isinstance(aliases, dict):
            for k, v in aliases.items():
                if isinstance(k, str) and isinstance(v, str) and _clean_app_query(k) and v:
                    self.app_aliases[_norm(k)] = v
        folders = data.get("folder_aliases") or {}
        if isinstance(folders, dict):
            for k, v in folders.items():
                if isinstance(k, str) and isinstance(v, str) and k and v:
                    self.folder_aliases[_norm(k)] = v
        routines = data.get("routines") or []
        if isinstance(routines, list):
            cleaned = []
            for r in routines:
                if not isinstance(r, dict):
                    continue
                name = str(r.get("name") or "").strip()
                steps = r.get("steps") or []
                if not name or not isinstance(steps, list):
                    continue
                ok_steps = []
                for s in steps:
                    if isinstance(s, dict) and action_from_step(s) is not None:
                        ok_steps.append(s)
                if ok_steps:
                    cleaned.append({
                        "id": str(r.get("id") or _new_id()),
                        "name": name[:40],
                        "steps": ok_steps[:12],
                    })
            self.routines = cleaned

    def save(self) -> None:
        payload = {
            "version": 1,
            "enabled": self.enabled,
            "app_aliases": {k: v for k, v in self.app_aliases.items()
                            if k not in DEFAULT_APP_ALIASES or v != DEFAULT_APP_ALIASES.get(k)},
            "folder_aliases": dict(self.folder_aliases),
            "routines": self.routines,
        }
        _atomic_write(self.path, json.dumps(payload, indent=2, ensure_ascii=False))

    def log(self, typ: str, ok: bool) -> None:
        typ = typ if typ in ACTION_TYPES else "unknown"
        rec = {"ts": int(time.time()), "type": typ, "ok": bool(ok)}
        try:
            p = audit_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, separators=(",", ":")) + "\n")
        except Exception:
            pass
        try:
            import vex_audit
            vex_audit.append("config", "pc:" + typ, ok=bool(ok), detail="")
        except Exception:
            pass

    def read_audit(self) -> list[dict[str, Any]]:
        p = audit_path()
        if not p.is_file():
            return []
        out = []
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                rec = json.loads(line)
                if isinstance(rec, dict):
                    out.append({"ts": rec.get("ts"), "type": rec.get("type"), "ok": rec.get("ok")})
        except Exception:
            return out
        return out

    def shortcuts(self) -> list[Shortcut]:
        if self._shortcuts is None:
            hook = self.hooks.list_shortcuts
            self._shortcuts = list(hook()) if hook else discover_shortcuts()
        return self._shortcuts

    def refresh_shortcuts(self) -> list[Shortcut]:
        self._shortcuts = None
        return self.shortcuts()

    def known_folders(self) -> dict[str, str]:
        hook = self.hooks.known_folders
        base = dict(hook()) if hook else default_known_folders()
        base.update(self.folder_aliases)
        return base

    def is_dir(self, path: str) -> bool:
        hook = self.hooks.is_dir
        if hook:
            return bool(hook(path))
        try:
            return Path(path).is_dir()
        except Exception:
            return False

    def resolve_app(self, query: str) -> Shortcut | None:
        q = _clean_app_query(query)
        if not q:
            return None
        nq = _norm(q)
        aliases = self.app_aliases
        preferred = aliases.get(nq)
        items = self.shortcuts()
        if preferred:
            target = _norm(preferred)
            for sc in items:
                if _norm(sc.name) == target and not is_blocked_shortcut(sc.name):
                    return sc
        exact = [sc for sc in items if _norm(sc.name) == nq]
        if len(exact) == 1:
            return exact[0]
        starts = [sc for sc in items if _norm(sc.name).startswith(nq)]
        if len(starts) == 1:
            return starts[0]
        contains = [sc for sc in items if nq in _norm(sc.name)]
        if len(contains) == 1:
            return contains[0]
        return None

    def resolve_folder(self, key: str) -> str | None:
        folders = self.known_folders()
        k = _norm(key)
        k = _FOLDER_KEYS.get(k, k)
        path = folders.get(k) or self.folder_aliases.get(k)
        if not path:
            return None
        if not self.is_dir(path):
            return None
        return path

    def find_routine(self, name: str) -> dict[str, Any] | None:
        n = _norm(name)
        hits = [r for r in self.routines if _norm(r.get("name") or "") == n]
        if len(hits) == 1:
            return hits[0]
        return None

    def set_enabled(self, on: bool) -> None:
        self.enabled = bool(on)
        self.save()

    # -- confirm ----------------------------------------------------------

    def begin_confirm(self, action: Action, follow_on: list[Action] | None = None) -> dict[str, Any]:
        now = _now(self.hooks)
        self.confirm = ConfirmSession(
            action=action,
            phase="ask",
            ask_deadline=now + ASK_SECONDS,
            follow_on=list(follow_on or []),
        )
        label = _power_label(action.type)
        return {
            "text": f"{label} this PC? Tap YES to confirm. Auto-cancels in {ASK_SECONDS} seconds.",
            "source": "pc-control",
            "tools_used": [action.type],
            "extracted": 0,
            "needs_confirm": True,
            "action_type": action.type,
            "confirm_phase": "ask",
        }

    def confirm_yes(self) -> dict[str, Any]:
        sess = self.confirm
        if sess is None:
            return _msg("Nothing waiting to confirm.")
        if sess.phase != "ask":
            return _msg("Already confirmed — tap CANCEL to stop.")
        now = _now(self.hooks)
        sess.phase = "countdown"
        sess.exec_deadline = now + COUNTDOWN_SECONDS
        label = _power_label(sess.action.type)
        return {
            "text": f"{label}ing in {COUNTDOWN_SECONDS} seconds. Tap CANCEL to stop.",
            "source": "pc-control",
            "tools_used": [sess.action.type],
            "extracted": 0,
            "needs_confirm": True,
            "action_type": sess.action.type,
            "confirm_phase": "countdown",
        }

    def confirm_cancel(self) -> dict[str, Any]:
        typ = self.confirm.action.type if self.confirm else "cancel"
        self.confirm = None
        return _msg(f"{_power_label(typ)} cancelled.")

    def confirm_tick(self, now: float | None = None) -> dict[str, Any] | None:
        sess = self.confirm
        if sess is None:
            return None
        t = _now(self.hooks) if now is None else now
        if sess.phase == "ask" and t >= sess.ask_deadline:
            typ = sess.action.type
            self.confirm = None
            return _msg(f"{_power_label(typ)} cancelled — no YES.")
        if sess.phase == "countdown" and t >= sess.exec_deadline:
            action = sess.action
            follow = list(sess.follow_on)
            self.confirm = None
            result = self._perform(action)
            for nxt in follow:
                extra = self.execute(nxt, confirmed=True)
                if extra.get("needs_confirm"):
                    # Another power step; surface it.
                    return extra
            return result
        return None

    def seconds_left(self, now: float | None = None) -> int:
        sess = self.confirm
        if sess is None:
            return 0
        t = _now(self.hooks) if now is None else now
        if sess.phase == "ask":
            return max(0, int(round(sess.ask_deadline - t)))
        if sess.phase == "countdown":
            return max(0, int(round(sess.exec_deadline - t)))
        return 0

    # -- execute ----------------------------------------------------------

    def try_handle(self, text: str) -> dict[str, Any] | None:
        raw = (text or "").strip()
        if not raw:
            return None
        low = re.sub(r"^vex[,\s:]+", "", raw, flags=re.I).strip().lower().rstrip(".!?")
        if self.confirm is not None:
            if low in _YES:
                return self.confirm_yes()
            if low in _NO:
                return self.confirm_cancel()
        # Named routine as a bare phrase ("work mode") after known commands.
        action = parse_intent(raw)
        if action is None:
            candidate = low
            m = re.match(r"^run\s+(.+)$", low)
            if m:
                candidate = m.group(1).strip()
                if re.match(r"^routine\s+\d+", candidate):
                    return None
            hit = self.find_routine(candidate)
            if hit:
                action = Action("run_routine", name=hit["name"])
            else:
                return None
        return self.execute(action)

    def execute(self, action: Action, confirmed: bool = False) -> dict[str, Any]:
        typ = action.type
        if typ not in ACTION_TYPES:
            return _msg("I can only run allowlisted PC actions.")

        # These work even when PC control is off, so the operator can re-enable it.
        if typ == "pc_control_on":
            self.set_enabled(True)
            self.log(typ, True)
            return _msg("PC control is on.")
        if typ == "pc_control_off":
            self.set_enabled(False)
            self.log(typ, True)
            return _msg("PC control is off. I will not open apps, sites, folders, or change volume or power.")
        if typ == "pc_control_status":
            return _msg("PC control is " + ("on" if self.enabled else "off") + ".")
        if typ == "open_routines_window":
            return {
                "text": "Opening PC routines.",
                "source": "pc-control",
                "tools_used": [typ],
                "extracted": 0,
                "open_window": "pc_routines",
                "action_type": typ,
            }

        if not self.enabled:
            return _msg("PC control is off. Turn it on in the PC ROUTINES window or say “Vex, pc control on”.")

        if typ in CONFIRM_TYPES and not confirmed:
            return self.begin_confirm(action)

        try:
            return self._dispatch(action)
        except Exception:
            self.log(typ, False)
            return _msg("I couldn't complete that PC action.")

    def _dispatch(self, action: Action) -> dict[str, Any]:
        typ = action.type
        if typ == "open_app":
            # Operator-defined folder aliases win over a Start Menu lookup.
            if action.query and self.resolve_folder(action.query):
                return self._open_folder(action.query)
            return self._open_app(action.query)
        if typ == "open_url":
            return self._open_url(action.url)
        if typ == "open_folder":
            return self._open_folder(action.folder or action.path or action.query)
        if typ.startswith("volume_"):
            return self._volume(typ, action.percent)
        if typ == "lock":
            return self._perform(action)
        if typ in CONFIRM_TYPES:
            return self._perform(action)
        if typ == "add_routine":
            return self._add_routine(action.name, action.steps)
        if typ == "edit_routine":
            return self._edit_routine(action.name, action.steps)
        if typ == "delete_routine":
            return self._delete_routine(action.name)
        if typ == "list_routines":
            return self._list_routines()
        if typ == "run_routine":
            return self._run_routine(action.name)
        if typ == "add_folder_alias":
            return self._add_folder_alias(action.name, action.path)
        if typ == "delete_folder_alias":
            return self._delete_folder_alias(action.name)
        return _msg("I can only run allowlisted PC actions.")

    def _open_app(self, query: str) -> dict[str, Any]:
        sc = self.resolve_app(query)
        if sc is None:
            self.log("open_app", False)
            return _msg("I couldn't find that app in the Start Menu.")
        if is_blocked_shortcut(sc.name):
            self.log("open_app", False)
            return _msg("I won't launch that from chat.")
        hook = self.hooks.startfile or (_win_startfile if os.name == "nt" else None)
        if hook is None:
            self.log("open_app", False)
            return _msg("I can only open apps on Windows.")
        hook(sc.path)
        self.log("open_app", True)
        return _msg(f"Opening {sc.name}.")

    def _open_url(self, url: str) -> dict[str, Any]:
        safe = _safe_http_url(url)
        if not safe:
            self.log("open_url", False)
            return _msg("I can only open public http or https pages.")
        hook = self.hooks.open_url or _win_open_url
        hook(safe)
        self.log("open_url", True)
        return _msg("Opening that page in your browser.")

    def _open_folder(self, key: str) -> dict[str, Any]:
        path = self.resolve_folder(key)
        if path is None:
            # Custom alias by the raw key, already in known_folders.
            self.log("open_folder", False)
            return _msg("I couldn't find that folder.")
        hook = self.hooks.open_folder or (_win_open_folder if os.name == "nt" else None)
        if hook is None:
            self.log("open_folder", False)
            return _msg("I can only open folders on Windows.")
        hook(path)
        self.log("open_folder", True)
        pretty = {
            "downloads": "Downloads", "documents": "Documents", "desktop": "Desktop",
            "pictures": "Pictures", "music": "Music", "videos": "Videos",
            "vex": "the Vex folder", "vex_save": "the Vex save folder",
        }.get(_FOLDER_KEYS.get(_norm(key), _norm(key)), "that folder")
        return _msg(f"Opening {pretty}.")

    def _volume(self, typ: str, percent: int | None) -> dict[str, Any]:
        op = typ.replace("volume_", "")
        hook = self.hooks.volume or (_win_volume if os.name == "nt" else None)
        if hook is None:
            self.log(typ, False)
            return _msg("I can only change volume on Windows.")
        if typ == "volume_set":
            if percent is None or percent < 0 or percent > 100:
                self.log(typ, False)
                return _msg("Volume has to be between 0 and 100%.")
        got = hook(op, percent)
        self.log(typ, True)
        if typ == "volume_set":
            return _msg(f"Volume set to {int(percent)}%.")
        if typ == "volume_up":
            return _msg("Volume up." + (f" ({int(got)}%)" if isinstance(got, int) else ""))
        if typ == "volume_down":
            return _msg("Volume down." + (f" ({int(got)}%)" if isinstance(got, int) else ""))
        if typ == "volume_mute":
            return _msg("Muted.")
        return _msg("Unmuted.")

    def _perform(self, action: Action) -> dict[str, Any]:
        typ = action.type
        hook = None
        if typ == "lock":
            hook = self.hooks.lock or (_win_lock if os.name == "nt" else None)
        elif typ == "sleep":
            hook = self.hooks.sleep or (_win_sleep if os.name == "nt" else None)
        elif typ == "restart":
            hook = self.hooks.restart or (_win_restart if os.name == "nt" else None)
        elif typ == "shutdown":
            hook = self.hooks.shutdown or (_win_shutdown if os.name == "nt" else None)
        if hook is None:
            self.log(typ, False)
            return _msg("I can only do that on Windows.")
        hook()
        self.log(typ, True)
        if typ == "lock":
            return _msg("Locking the PC.")
        return _msg(f"{_power_label(typ)} now.")

    def _add_routine(self, name: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
        name = (name or "").strip()[:40]
        if not name or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 \-']{0,39}", name):
            return _msg("Routine names can use letters, numbers, spaces and hyphens.")
        if not steps:
            return _msg("That routine needs at least one allowlisted step.")
        if self.find_routine(name):
            return _msg("There's already a PC routine with that name. Edit or delete it first.")
        self.routines.append({"id": _new_id(), "name": name, "steps": steps[:12]})
        self.save()
        self.log("add_routine", True)
        return _msg(f"Saved PC routine “{name}” ({len(steps[:12])} steps).")

    def _edit_routine(self, name: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
        rec = self.find_routine(name)
        if rec is None:
            return _msg("I couldn't find that PC routine.")
        if not steps:
            return _msg("That routine needs at least one allowlisted step.")
        rec["steps"] = steps[:12]
        self.save()
        self.log("edit_routine", True)
        return _msg(f"Updated PC routine “{rec['name']}”.")

    def _delete_routine(self, name: str) -> dict[str, Any]:
        rec = self.find_routine(name)
        if rec is None:
            return _msg("I couldn't find that PC routine.")
        self.routines = [r for r in self.routines if r.get("id") != rec["id"]]
        self.save()
        self.log("delete_routine", True)
        return _msg(f"Deleted PC routine “{rec['name']}”.")

    def _list_routines(self) -> dict[str, Any]:
        if not self.routines:
            return _msg("No PC routines yet. Add one in the PC ROUTINES window.")
        lines = ["PC routines:"]
        for r in self.routines:
            lines.append(f"- {r['name']} ({len(r.get('steps') or [])} steps)")
        return _msg("\n".join(lines))

    def _run_routine(self, name: str) -> dict[str, Any]:
        rec = self.find_routine(name)
        if rec is None:
            return _msg("I couldn't find that PC routine.")
        steps = [action_from_step(s) for s in rec.get("steps") or []]
        steps = [s for s in steps if s is not None]
        if not steps:
            return _msg("That routine has no usable steps.")
        ran = 0
        last = _msg(f"Running “{rec['name']}”.")
        pending: list[Action] = []
        started_pending = False
        for step in steps:
            if started_pending:
                pending.append(step)
                continue
            if step.type in CONFIRM_TYPES:
                started_pending = True
                pending.append(step)
                continue
            last = self.execute(step)
            ran += 1
        if pending:
            first, rest = pending[0], pending[1:]
            result = self.begin_confirm(first, follow_on=rest)
            prefix = f"Ran {ran} step(s) of “{rec['name']}”. " if ran else f"“{rec['name']}”: "
            result["text"] = prefix + result["text"]
            return result
        self.log("run_routine", True)
        last["text"] = f"Finished “{rec['name']}”. " + (last.get("text") or "")
        return last

    def _add_folder_alias(self, name: str, path: str) -> dict[str, Any]:
        key = _norm(name)
        if not key or not re.fullmatch(r"[a-z0-9][a-z0-9 \-]{0,39}", key):
            return _msg("Folder alias names can use letters, numbers, spaces and hyphens.")
        p = (path or "").strip().strip('"')
        try:
            raw_path = Path(p).expanduser()
            try:
                resolved = str(raw_path.resolve())
            except Exception:
                resolved = str(raw_path)
        except Exception:
            return _msg("That doesn't look like a folder path.")
        if not os.path.isabs(resolved):
            return _msg("Folder aliases have to be an absolute directory path.")
        if not self.is_dir(resolved):
            self.log("add_folder_alias", False)
            return _msg("That path isn't a folder I can open.")
        self.folder_aliases[key] = resolved
        self.save()
        self.log("add_folder_alias", True)
        return _msg(f"I'll open “{name}” as that folder.")

    def _delete_folder_alias(self, name: str) -> dict[str, Any]:
        key = _norm(name)
        if key not in self.folder_aliases:
            return _msg("I couldn't find that folder alias.")
        del self.folder_aliases[key]
        self.save()
        self.log("delete_folder_alias", True)
        return _msg("Removed that folder alias.")


def _new_id() -> str:
    import uuid
    return uuid.uuid4().hex[:10]


def _power_label(typ: str) -> str:
    return {"sleep": "Sleep", "restart": "Restart", "shutdown": "Shut down"}.get(typ, typ.capitalize())


def _msg(text: str) -> dict[str, Any]:
    return {"text": text, "source": "pc-control", "tools_used": ["pc-control"], "extracted": 0}


def open_controller(store: Any = None, hooks: Hooks | None = None, path: Path | None = None) -> Controller:
    """Return the process-wide controller, or a fresh one when a path/hooks is given."""
    global _CTL
    if path is not None or hooks is not None:
        return Controller(path=path or default_path(), hooks=hooks)
    if _CTL is None:
        _CTL = Controller()
    return _CTL


def try_handle(text: str, store: Any = None, hooks: Hooks | None = None) -> dict[str, Any] | None:
    ctl = open_controller(store=store, hooks=hooks) if hooks is not None else open_controller(store)
    return ctl.try_handle(text)


def parse_routine_name_ok(name: str) -> bool:
    name = (name or "").strip()
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 \-']{0,39}", name))
