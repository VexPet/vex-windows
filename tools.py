"""Allow-listed tools for Vex. Safe by construction.

No deleting, no arbitrary shell, no account or credential access,
and no sending of messages. Open is open-only. Guardrails stay on.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable

from state import atomic_write_json, now_ts, save_dir

USER_AGENT = "VexDesktopPet/1.0 (desktop companion; +local)"
FETCH_MAX = 200_000
FETCH_TIMEOUT = 8
SEARCH_TIMEOUT = 8

# Apps Vex may launch. Names are matched case-insensitively to a basename
# or a well-known Windows alias. Nothing else is started.
APP_ALIASES: dict[str, tuple[str, ...]] = {
    "notepad": ("notepad.exe",),
    "calculator": ("calc.exe", "calculator.exe"),
    "calc": ("calc.exe", "calculator.exe"),
    "explorer": ("explorer.exe",),
    "files": ("explorer.exe",),
    "paint": ("mspaint.exe",),
    "mspaint": ("mspaint.exe",),
    "wordpad": ("write.exe", "wordpad.exe"),
    "write": ("write.exe",),
    "edge": ("msedge.exe",),
    "msedge": ("msedge.exe",),
    "chrome": ("chrome.exe",),
    "firefox": ("firefox.exe",),
    "spotify": ("spotify.exe",),
    "vscode": ("code.exe",),
    "code": ("code.exe",),
    "sticky": ("StikyNot.exe",),
    "snippingtool": ("SnippingTool.exe", "ScreenSketch.exe"),
    "settings": ("ms-settings:",),
}

BLOCKED_BINARIES = {
    "cmd.exe", "powershell.exe", "pwsh.exe", "wscript.exe", "cscript.exe",
    "mshta.exe", "reg.exe", "regedit.exe", "regedt32.exe", "taskkill.exe",
    "net.exe", "netsh.exe", "bitsadmin.exe", "certutil.exe", "rundll32.exe",
    "mmc.exe", "wmic.exe", "schtasks.exe", "ftp.exe", "curl.exe", "wget.exe",
    "bash.exe", "sh.exe", "python.exe", "pythonw.exe", "py.exe",
}

# Documents/media Vex may open with the default handler.
OPEN_SUFFIXES = {
    ".txt", ".md", ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp",
    ".svg", ".mp3", ".wav", ".mp4", ".webm", ".csv", ".json", ".log",
    ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".rtf", ".html", ".htm",
}

PRIVATE_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "set_reminder",
            "description": "Set a reminder for the operator at a local time or after a delay. Shows a desktop bubble when due.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "What to remind them about."},
                    "minutes": {"type": "number", "description": "Delay in minutes from now. Use this or iso_time."},
                    "iso_time": {"type": "string", "description": "Local ISO datetime, e.g. 2026-11-17T15:30:00."},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_timer",
            "description": "Start a countdown timer in seconds or minutes. Notifies when it rings.",
            "parameters": {
                "type": "object",
                "properties": {
                    "seconds": {"type": "number", "description": "Duration in seconds."},
                    "minutes": {"type": "number", "description": "Duration in minutes (used if seconds omitted)."},
                    "label": {"type": "string", "description": "Optional label, e.g. 'tea'."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_reminders",
            "description": "List pending reminders and timers.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_reminder",
            "description": "Cancel a pending reminder or timer by its id from list_reminders.",
            "parameters": {
                "type": "object",
                "properties": {"id": {"type": "integer"}},
                "required": ["id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_note",
            "description": "Save a short note for later. Notes live in notes.json and can be searched.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "body": {"type": "string"},
                },
                "required": ["body"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_notes",
            "description": "List saved notes (titles and dates).",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_notes",
            "description": "Search saved notes by a keyword.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the public web via DuckDuckGo and return a few titles, links and snippets.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "count": {"type": "integer", "description": "How many results, 1-5. Default 3."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_page",
            "description": "Fetch a public http(s) page and return a short text summary. Blocks local and private addresses.",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_app",
            "description": "Open a whitelisted local app (notepad, calc, explorer, paint, edge, chrome, firefox, spotify, vscode, wordpad, settings, snippingtool). No arbitrary programs.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_url",
            "description": "Open a public http(s) URL in the default browser. No file, javascript, or local URLs.",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_file",
            "description": "Open an existing document or media file with the default app. Open only — never deletes or modifies. Executables and scripts are refused unless the name is a whitelisted app.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "laptop_health",
            "description": "Read-only laptop health: CPU, RAM, disk, battery and uptime.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_datetime",
            "description": "Current local date, time, weekday and timezone offset.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_source",
            "description": (
                "Read the current text of a file in the Vex app folder, with line numbers. "
                "Use this before draft_proposal when writing a unified diff, so context "
                "matches the live file. Rejects unknown, missing, or non-source paths. "
                "Does not approve or apply anything."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Filename in the app folder, e.g. vex_config.py."},
                    "start": {"type": "integer", "description": "Optional 1-based start line."},
                    "end": {"type": "integer", "description": "Optional 1-based end line."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "draft_proposal",
            "description": (
                "File a pending item in the PROPOSALS panel (not Notes). "
                "Use this when asked to propose, send ideas to proposals, or draft a code change. "
                "Prefer search/replace blocks plus the target file (path, search, replace), "
                "or pass a unified diff. The wrapper converts edits against the live files, "
                "dry-runs them, and only then files a pending proposal. "
                "A diff that does not apply cleanly is rejected and is not filed as approvable. "
                "If you cannot write a safe diff, omit search/replace and diff to file an idea. "
                "This does not approve or apply anything. On success, quote the returned id."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Short proposal title."},
                    "rationale": {"type": "string", "description": "Why, and what should change."},
                    "path": {"type": "string", "description": "Target app-folder file, e.g. vex_config.py."},
                    "search": {"type": "string", "description": "Exact old snippet from the live file."},
                    "replace": {"type": "string", "description": "Replacement snippet."},
                    "edits": {"type": "string", "description": "Optional FILE:/SEARCH/REPLACE blocks for one or more files."},
                    "diff": {"type": "string", "description": "Optional unified diff. Prefer search/replace when possible."},
                    "risk": {"type": "string", "description": "low, medium, or high."},
                    "test_plan": {"type": "string"},
                },
                "required": ["title", "rationale"],
            },
        },
    },
]


def reminders_path() -> Path:
    return save_dir() / "reminders.json"


def notes_path() -> Path:
    return save_dir() / "notes.json"


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _dump_json(path: Path, value: Any) -> None:
    atomic_write_json(path, value)


def _ok(message: str, **extra: Any) -> dict[str, Any]:
    out = {"ok": True, "message": message}
    out.update(extra)
    return out


def _err(message: str) -> dict[str, Any]:
    return {"ok": False, "message": message}


# ---- reminders / timers -------------------------------------------------


def _reminders() -> list[dict[str, Any]]:
    data = _load_json(reminders_path(), {"next_id": 1, "items": []})
    if not isinstance(data, dict):
        data = {"next_id": 1, "items": []}
    data.setdefault("items", [])
    data.setdefault("next_id", 1)
    return data  # type: ignore[return-value]


def set_reminder(text: str, minutes: float | None = None, iso_time: str | None = None) -> dict[str, Any]:
    text = (text or "").strip()[:240]
    if not text:
        return _err("Reminder text is empty.")
    due: float | None = None
    if iso_time:
        raw = iso_time.strip()
        try:
            parsed = datetime.fromisoformat(raw)
            if parsed.tzinfo is None:
                parsed = parsed.astimezone().replace(tzinfo=None)
                # treat as local naive
                due = parsed.timestamp()
            else:
                due = parsed.timestamp()
        except ValueError:
            return _err("I could not parse that time. Try an ISO datetime or a minute delay.")
    elif minutes is not None:
        try:
            due = now_ts() + max(0.1, float(minutes)) * 60.0
        except (TypeError, ValueError):
            return _err("Minutes must be a number.")
    else:
        due = now_ts() + 5 * 60
    if due <= now_ts() - 1:
        return _err("That time is already in the past.")
    data = _reminders()
    item = {
        "id": int(data["next_id"]),
        "kind": "reminder",
        "text": text,
        "due": due,
        "created_at": now_ts(),
        "fired": False,
    }
    data["next_id"] = int(data["next_id"]) + 1
    data["items"].append(item)
    _dump_json(reminders_path(), data)
    when = datetime.fromtimestamp(due).strftime("%Y-%m-%d %H:%M")
    return _ok(f"Reminder set for {when}: {text}", id=item["id"], due=due)


def set_timer(seconds: float | None = None, minutes: float | None = None, label: str = "") -> dict[str, Any]:
    try:
        if seconds is not None:
            dur = float(seconds)
        elif minutes is not None:
            dur = float(minutes) * 60.0
        else:
            dur = 60.0
    except (TypeError, ValueError):
        return _err("Timer duration must be a number.")
    dur = max(1.0, min(dur, 24 * 3600))
    text = (label or "timer").strip()[:80]
    data = _reminders()
    item = {
        "id": int(data["next_id"]),
        "kind": "timer",
        "text": text,
        "due": now_ts() + dur,
        "created_at": now_ts(),
        "fired": False,
    }
    data["next_id"] = int(data["next_id"]) + 1
    data["items"].append(item)
    _dump_json(reminders_path(), data)
    return _ok(f"Timer '{text}' set for {int(dur)} seconds.", id=item["id"], due=item["due"])


def list_reminders() -> dict[str, Any]:
    data = _reminders()
    pending = [i for i in data["items"] if not i.get("fired")]
    view = []
    for i in pending:
        view.append({
            "id": i["id"],
            "kind": i.get("kind") or "reminder",
            "text": i.get("text"),
            "due_local": datetime.fromtimestamp(float(i["due"])).strftime("%Y-%m-%d %H:%M:%S"),
        })
    return _ok(f"{len(view)} pending.", items=view)


def cancel_reminder(id: int) -> dict[str, Any]:  # noqa: A003
    data = _reminders()
    try:
        target = int(id)
    except (TypeError, ValueError):
        return _err("Need a numeric reminder id.")
    for item in data["items"]:
        if int(item.get("id") or 0) == target and not item.get("fired"):
            item["fired"] = True
            item["cancelled"] = True
            _dump_json(reminders_path(), data)
            return _ok(f"Cancelled #{target}: {item.get('text')}")
    return _err(f"No pending reminder with id {target}.")


def due_reminders() -> list[dict[str, Any]]:
    """Mark and return reminders that have come due. Called from the UI loop."""
    data = _reminders()
    now = now_ts()
    fired: list[dict[str, Any]] = []
    changed = False
    for item in data["items"]:
        if item.get("fired"):
            continue
        if float(item.get("due") or 0) <= now:
            item["fired"] = True
            item["fired_at"] = now
            fired.append(dict(item))
            changed = True
    if changed:
        # Keep a short tail so the file cannot grow forever.
        data["items"] = [i for i in data["items"] if not i.get("fired")] + [
            i for i in data["items"] if i.get("fired")
        ][-40:]
        _dump_json(reminders_path(), data)
    return fired


# ---- notes --------------------------------------------------------------


def _notes() -> dict[str, Any]:
    data = _load_json(notes_path(), {"next_id": 1, "items": []})
    if not isinstance(data, dict):
        data = {"next_id": 1, "items": []}
    data.setdefault("items", [])
    data.setdefault("next_id", 1)
    return data


def add_note(body: str, title: str = "") -> dict[str, Any]:
    body = (body or "").strip()[:2000]
    if not body:
        return _err("Note body is empty.")
    title = (title or body.splitlines()[0][:60]).strip()[:80]
    data = _notes()
    item = {
        "id": int(data["next_id"]),
        "title": title,
        "body": body,
        "created_at": now_ts(),
    }
    data["next_id"] = int(data["next_id"]) + 1
    data["items"].append(item)
    data["items"] = data["items"][-200:]
    _dump_json(notes_path(), data)
    return _ok(f"Saved note #{item['id']}: {title}", id=item["id"])


def list_notes() -> dict[str, Any]:
    data = _notes()
    items = []
    for i in data["items"][-30:]:
        items.append({
            "id": i.get("id"),
            "title": i.get("title"),
            "created_local": datetime.fromtimestamp(float(i.get("created_at") or now_ts())).strftime("%Y-%m-%d %H:%M"),
        })
    return _ok(f"{len(data['items'])} notes.", items=items)


def search_notes(query: str) -> dict[str, Any]:
    q = (query or "").strip().lower()
    if not q:
        return _err("Search query is empty.")
    hits = []
    for i in _notes()["items"]:
        blob = f"{i.get('title','')} {i.get('body','')}".lower()
        if q in blob:
            hits.append({
                "id": i.get("id"),
                "title": i.get("title"),
                "excerpt": (i.get("body") or "")[:240],
            })
    return _ok(f"{len(hits)} match(es).", items=hits[:10])


# ---- web ----------------------------------------------------------------


def _is_private_host(host: str) -> bool:
    host = (host or "").strip().strip("[]").lower()
    if not host or host == "localhost" or host.endswith(".local"):
        return True
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return True
    for info in infos:
        ip_s = info[4][0]
        try:
            ip = ipaddress.ip_address(ip_s)
        except ValueError:
            continue
        if any(ip in net for net in PRIVATE_NETS) or ip.is_private or ip.is_loopback or ip.is_link_local:
            return True
    return False


def _safe_http_url(url: str) -> str | None:
    raw = (url or "").strip()
    if not raw or raw.startswith("//"):
        raw = "https:" + raw if raw.startswith("//") else raw
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    if parts.username or parts.password:
        return None
    if _is_private_host(parts.hostname or ""):
        return None
    return urllib.parse.urlunsplit(parts)


class _DDGParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.results: list[dict[str, str]] = []
        self._in_link = False
        self._in_snippet = False
        self._href = ""
        self._title: list[str] = []
        self._snip: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        ad = dict(attrs)
        cls = ad.get("class") or ""
        if tag == "a" and "result__a" in cls:
            self._in_link = True
            self._href = ad.get("href") or ""
            self._title = []
        elif tag in ("a", "div") and "result__snippet" in cls:
            self._in_snippet = True
            self._snip = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_link:
            self._in_link = False
            href = self._unwrap_ddg(self._href)
            title = re.sub(r"\s+", " ", "".join(self._title)).strip()
            if href and title:
                self.results.append({"title": title, "url": href, "snippet": ""})
        if tag in ("a", "div") and self._in_snippet:
            self._in_snippet = False
            snip = re.sub(r"\s+", " ", "".join(self._snip)).strip()
            if self.results and not self.results[-1].get("snippet"):
                self.results[-1]["snippet"] = snip[:240]

    def handle_data(self, data: str) -> None:
        if self._in_link:
            self._title.append(data)
        if self._in_snippet:
            self._snip.append(data)

    @staticmethod
    def _unwrap_ddg(href: str) -> str:
        href = href or ""
        if href.startswith("//"):
            href = "https:" + href
        try:
            parts = urllib.parse.urlsplit(href)
            qs = urllib.parse.parse_qs(parts.query)
            if "uddg" in qs:
                href = urllib.parse.unquote(qs["uddg"][0])
        except Exception:
            return ""
        return _safe_http_url(href) or ""


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.chunks: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
        if tag in ("p", "h1", "h2", "h3", "li", "br", "tr"):
            self.chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript", "svg") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        text = re.sub(r"\s+", " ", data).strip()
        if text:
            self.chunks.append(text + " ")


def _http_get(url: str, timeout: int) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "text" not in ctype and "json" not in ctype and "xml" not in ctype and ctype:
            raise ValueError("Not a text page.")
        return resp.read(FETCH_MAX + 1)


def web_search(query: str, count: int = 3) -> dict[str, Any]:
    q = (query or "").strip()[:200]
    if not q:
        return _err("Search query is empty.")
    try:
        n = max(1, min(int(count or 3), 5))
    except (TypeError, ValueError):
        n = 3
    url = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": q})
    try:
        raw = _http_get(url, SEARCH_TIMEOUT)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        return _err(f"Search failed: {type(exc).__name__}.")
    parser = _DDGParser()
    try:
        parser.feed(raw.decode("utf-8", errors="replace"))
    except Exception:
        return _err("Could not parse search results.")
    results = [r for r in parser.results if r.get("url")][:n]
    if not results:
        return _err("No public results I could safely read.")
    return _ok(f"{len(results)} results.", results=results)


def fetch_page(url: str) -> dict[str, Any]:
    safe = _safe_http_url(url)
    if not safe:
        return _err("I will only fetch public http(s) pages, not local or private addresses.")
    try:
        raw = _http_get(safe, FETCH_TIMEOUT)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        return _err(f"Fetch failed: {type(exc).__name__}.")
    if len(raw) > FETCH_MAX:
        raw = raw[:FETCH_MAX]
    html = raw.decode("utf-8", errors="replace")
    title_m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    title = re.sub(r"\s+", " ", title_m.group(1)).strip() if title_m else ""
    ext = _TextExtractor()
    try:
        ext.feed(html)
    except Exception:
        pass
    text = re.sub(r"\n{3,}", "\n\n", "".join(ext.chunks)).strip()
    return _ok("Fetched.", url=safe, title=title[:200], summary=text[:1500])


# ---- open ---------------------------------------------------------------


def _looks_blocked_bin(path: Path) -> bool:
    return path.name.lower() in {b.lower() for b in BLOCKED_BINARIES}


def _resolve_app(name: str) -> str | None:
    key = re.sub(r"[^a-z0-9]+", "", (name or "").lower())
    # map "visual studio code" etc.
    aliases = {
        "visualstudiocode": "code",
        "googlechrome": "chrome",
        "microsoftedge": "edge",
        "fileexplorer": "explorer",
        "windowssettings": "settings",
    }
    key = aliases.get(key, key)
    if key not in APP_ALIASES:
        # fuzzy: if the raw name equals an alias key
        for alias in APP_ALIASES:
            if alias in key or key in alias:
                key = alias
                break
    if key not in APP_ALIASES:
        return None
    targets = APP_ALIASES[key]
    for target in targets:
        if target.endswith(":"):
            return target
        found = shutil.which(target)
        if found:
            p = Path(found)
            if _looks_blocked_bin(p):
                return None
            return str(p)
        # Common Windows locations
        extras = [
            Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / target,
            Path(os.environ.get("WINDIR", r"C:\Windows")) / target,
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / target,
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Mozilla Firefox" / target,
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Microsoft VS Code" / target,
        ]
        for cand in extras:
            if cand and cand.is_file():
                if _looks_blocked_bin(cand):
                    return None
                return str(cand)
    return None


def open_app(name: str) -> dict[str, Any]:
    target = _resolve_app(name)
    if not target:
        allowed = ", ".join(sorted(APP_ALIASES))
        return _err(f"I can only open a short whitelist of apps: {allowed}.")
    try:
        if target.endswith(":"):
            if os.name == "nt":
                os.startfile(target)  # type: ignore[attr-defined]
            else:
                return _err("Settings URI is Windows-only.")
        else:
            subprocess.Popen([target], shell=False, close_fds=True)
    except OSError as exc:
        return _err(f"Could not open app: {type(exc).__name__}.")
    return _ok(f"Opened {Path(target).name if not target.endswith(':') else name}.")


def open_url(url: str) -> dict[str, Any]:
    safe = _safe_http_url(url)
    if not safe:
        return _err("I will only open public http(s) URLs.")
    try:
        webbrowser.open(safe, new=2)
    except Exception as exc:
        return _err(f"Could not open URL: {type(exc).__name__}.")
    return _ok(f"Opened {safe} in the browser.")


def open_file(path: str) -> dict[str, Any]:
    raw = (path or "").strip().strip('"')
    if not raw:
        return _err("No path given.")
    try:
        p = Path(raw).expanduser()
        # resolve without requiring the path to exist first for a clearer error
        p = p.resolve(strict=False)
    except (OSError, RuntimeError):
        return _err("That path is not valid.")
    if not p.exists():
        return _err("I cannot see a file at that path.")
    if not p.is_file():
        # Allow opening a folder in Explorer only — still open, not modify.
        if p.is_dir() and os.name == "nt":
            try:
                os.startfile(str(p))  # type: ignore[attr-defined]
                return _ok(f"Opened folder {p}.")
            except OSError as exc:
                return _err(f"Could not open folder: {type(exc).__name__}.")
        return _err("That path is not a file I can open.")
    if _looks_blocked_bin(p):
        return _err("I will not launch shells, scripts or system tools.")
    suffix = p.suffix.lower()
    if suffix in {".exe", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".msi", ".com", ".scr", ".lnk"}:
        # Only if the basename itself is a whitelisted app.
        alias = p.stem.lower()
        if not _resolve_app(alias):
            return _err("I only open documents and a short app whitelist, not arbitrary executables.")
    elif suffix and suffix not in OPEN_SUFFIXES:
        return _err(f"I do not open {suffix} files. Documents and media only.")
    try:
        if os.name == "nt":
            os.startfile(str(p))  # type: ignore[attr-defined]
        else:
            webbrowser.open(p.as_uri())
    except OSError as exc:
        return _err(f"Could not open file: {type(exc).__name__}.")
    return _ok(f"Opened {p.name}.")


# ---- health / time ------------------------------------------------------


_WIN_HEALTH = None


def _windows_health_types():
    """Build memory/CPU/battery ctypes Structures once."""
    global _WIN_HEALTH
    if _WIN_HEALTH is not None:
        return _WIN_HEALTH
    import ctypes
    class MEM(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_uint32),
            ("dwMemoryLoad", ctypes.c_uint32),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("ullAvailExtendedVirtual", ctypes.c_uint64),
        ]
    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]
    class STATUS(ctypes.Structure):
        _fields_ = [
            ("ACLineStatus", ctypes.c_byte),
            ("BatteryFlag", ctypes.c_byte),
            ("BatteryLifePercent", ctypes.c_byte),
            ("SystemStatusFlag", ctypes.c_byte),
            ("BatteryLifeTime", ctypes.c_uint32),
            ("BatteryFullLifeTime", ctypes.c_uint32),
        ]
    _WIN_HEALTH = {"ctypes": ctypes, "MEM": MEM, "FILETIME": FILETIME, "STATUS": STATUS}
    return _WIN_HEALTH


def _mem_status() -> tuple[int, int] | None:
    if os.name != "nt":
        try:
            # Linux fallback for tests / box
            info = Path("/proc/meminfo").read_text().splitlines()
            vals = {}
            for line in info:
                if ":" in line:
                    k, v = line.split(":", 1)
                    nums = re.findall(r"\d+", v)
                    if nums:
                        vals[k] = int(nums[0]) * 1024
            total = vals.get("MemTotal")
            avail = vals.get("MemAvailable") or vals.get("MemFree")
            if total and avail is not None:
                return total, avail
        except OSError:
            return None
        return None
    api = _windows_health_types()
    ctypes, MEM = api["ctypes"], api["MEM"]
    mem = MEM()
    mem.dwLength = ctypes.sizeof(MEM)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
        return None
    return int(mem.ullTotalPhys), int(mem.ullAvailPhys)


def _cpu_counters() -> tuple[int, int] | None:
    """Instant (idle, total) counters. total includes idle on Windows."""
    if os.name != "nt":
        try:
            parts = Path("/proc/stat").read_text().splitlines()[0].split()
            nums = list(map(int, parts[1:]))
            idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
            return idle, sum(nums)
        except OSError:
            return None
    api = _windows_health_types()
    ctypes, FILETIME = api["ctypes"], api["FILETIME"]

    def ft(v: FILETIME) -> int:
        return (int(v.dwHighDateTime) << 32) + int(v.dwLowDateTime)

    idle = FILETIME(); kernel = FILETIME(); user = FILETIME()
    get = ctypes.windll.kernel32.GetSystemTimes
    if not get(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        return None
    i, k, u = ft(idle), ft(kernel), ft(user)
    return i, (k + u)


_cpu_prev: tuple[int, int] | None = None


def _cpu_percent_delta() -> float | None:
    """CPU percent since the last counter read. No sleep. Seeds on first call."""
    global _cpu_prev
    cur = _cpu_counters()
    if cur is None:
        return None
    prev = _cpu_prev
    _cpu_prev = cur
    if prev is None:
        return None
    idle_d = cur[0] - prev[0]
    total_d = cur[1] - prev[1]
    if total_d <= 0:
        return None
    # kernel time includes idle time on Windows
    return max(0.0, min(100.0, (1.0 - idle_d / total_d) * 100.0))


def _cpu_percent(sample: float = 0.15) -> float | None:
    """Short blocking sample. Used only for explicit tool calls / first seed."""
    global _cpu_prev
    first = _cpu_counters()
    if first is None:
        return None
    _cpu_prev = first
    if sample and sample > 0:
        time.sleep(sample)
    return _cpu_percent_delta()


def _battery() -> dict[str, Any] | None:
    if os.name != "nt":
        p = Path("/sys/class/power_supply")
        if not p.exists():
            return None
        return {"present": False, "note": "no Windows battery API on this host"}
    api = _windows_health_types()
    ctypes, STATUS = api["ctypes"], api["STATUS"]
    stt = STATUS()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(stt)):
        return None
    if stt.BatteryFlag == -1 or stt.BatteryLifePercent == 255:
        return {"present": False, "on_ac": stt.ACLineStatus == 1}
    secs = stt.BatteryLifeTime
    return {
        "present": True,
        "on_ac": stt.ACLineStatus == 1,
        "percent": int(stt.BatteryLifePercent),
        "life_seconds": None if secs == 0xFFFFFFFF else int(secs),
    }


def _uptime_seconds() -> int | None:
    if os.name != "nt":
        try:
            return int(float(Path("/proc/uptime").read_text().split()[0]))
        except (OSError, ValueError, IndexError):
            return None
    import ctypes
    ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_uint64
    return int(ctypes.windll.kernel32.GetTickCount64() // 1000)


def _snapshot_health(wait_cpu: bool = False) -> dict[str, Any]:
    """One laptop health snapshot. wait_cpu sleeps briefly for a fresh CPU sample."""
    mem = _mem_status()
    ram = None
    if mem:
        total, avail = mem
        used = total - avail
        ram = {
            "total_gb": round(total / (1024 ** 3), 2),
            "used_gb": round(used / (1024 ** 3), 2),
            "available_gb": round(avail / (1024 ** 3), 2),
            "used_percent": round(100.0 * used / total, 1) if total else None,
        }
    root = Path("C:\\") if os.name == "nt" else Path("/")
    disk = None
    try:
        du = shutil.disk_usage(root)
        disk = {
            "path": str(root),
            "total_gb": round(du.total / (1024 ** 3), 2),
            "used_gb": round(du.used / (1024 ** 3), 2),
            "free_gb": round(du.free / (1024 ** 3), 2),
            "used_percent": round(100.0 * du.used / du.total, 1) if du.total else None,
        }
    except OSError:
        pass
    up = _uptime_seconds()
    uptime = None
    if up is not None:
        hrs, rem = divmod(up, 3600)
        mins = rem // 60
        uptime = {"seconds": up, "human": f"{hrs}h {mins}m"}
    cpu = _cpu_percent() if wait_cpu else _cpu_percent_delta()
    return _ok(
        "Laptop health snapshot.",
        cpu_percent=cpu,
        ram=ram,
        disk=disk,
        battery=_battery(),
        uptime=uptime,
    )


_health_lock = threading.Lock()
_health_cache: dict[str, Any] | None = None
_health_cache_at: float = 0.0
HEALTH_IDLE_INTERVAL = 60.0
HEALTH_MENU_INTERVAL = 3.5


def _store_health_cache(snap: dict[str, Any]) -> dict[str, Any]:
    global _health_cache, _health_cache_at
    with _health_lock:
        _health_cache = dict(snap)
        _health_cache_at = time.time()
        return dict(_health_cache)


def cached_health() -> dict[str, Any] | None:
    """Last sampled laptop health, or None if none yet. Never blocks."""
    with _health_lock:
        return dict(_health_cache) if _health_cache else None


def cached_health_age() -> float | None:
    with _health_lock:
        if not _health_cache or not _health_cache_at:
            return None
        return max(0.0, time.time() - _health_cache_at)


def refresh_health_cache(*, wait_cpu: bool = False) -> dict[str, Any]:
    """Take a snapshot and store it. Call off the UI thread if wait_cpu is True."""
    return _store_health_cache(_snapshot_health(wait_cpu=wait_cpu))


def poll_health(max_age: float = HEALTH_IDLE_INTERVAL, *, wait_cpu: bool = False) -> dict[str, Any] | None:
    """Return the cache if it is fresher than max_age, otherwise sample again."""
    age = cached_health_age()
    if age is not None and age <= max_age:
        return cached_health()
    try:
        return refresh_health_cache(wait_cpu=wait_cpu)
    except Exception:
        return cached_health()


def format_ticker(health: dict[str, Any] | None) -> str:
    """Single-line ASCII pulse for the CRT menu. No secrets."""
    if not isinstance(health, dict):
        return "CPU --  RAM --  DSK --  BAT --  UP --"
    bits: list[str] = []
    cpu = health.get("cpu_percent")
    bits.append(f"CPU {cpu:.0f}%" if cpu is not None else "CPU --")
    ram = health.get("ram") or {}
    rp = ram.get("used_percent")
    bits.append(f"RAM {rp:.0f}%" if rp is not None else "RAM --")
    disk = health.get("disk") or {}
    dp = disk.get("used_percent")
    bits.append(f"DSK {dp:.0f}%" if dp is not None else "DSK --")
    bat = health.get("battery") or {}
    if bat and bat.get("percent") is not None:
        ac = "AC" if bat.get("on_ac") or bat.get("plugged") or bat.get("ac") or bat.get("charging") else "batt"
        bits.append(f"BAT {int(bat.get('percent'))}% {ac}")
    elif bat and bat.get("present") is False:
        bits.append("BAT --")
    else:
        bits.append("BAT --")
    up = health.get("uptime") or {}
    bits.append(f"UP {up.get('human')}" if up.get("human") else "UP --")
    return "  ".join(bits)


def laptop_health() -> dict[str, Any]:
    """Explicit tool snapshot. Updates the shared cache. May sleep briefly for CPU."""
    return refresh_health_cache(wait_cpu=True)


def get_datetime() -> dict[str, Any]:
    now = datetime.now().astimezone()
    return _ok(
        "Local time.",
        iso=now.isoformat(timespec="seconds"),
        date=now.strftime("%Y-%m-%d"),
        time=now.strftime("%H:%M:%S"),
        weekday=now.strftime("%A"),
        timezone=now.tzname() or now.strftime("%z"),
        utc_offset=now.strftime("%z"),
    )


def read_source(path: str, start: int = 1, end: int = 0) -> dict[str, Any]:
    """Allow-listed read of current app-folder source. Never writes."""
    try:
        import vex_proposals
    except Exception as exc:
        return _err(f"Source reader unavailable: {type(exc).__name__}.")
    result = vex_proposals.read_app_source(path, start=start, end=end)
    if not result.get("ok"):
        return _err(result.get("reason") or "could not read that file")
    return _ok(
        f"Current source of {result.get('path')} "
        f"(lines {result.get('start')}-{result.get('end')} of {result.get('total')}).",
        path=result.get("path"),
        start=result.get("start"),
        end=result.get("end"),
        total=result.get("total"),
        text=result.get("text"),
        truncated=bool(result.get("truncated")),
    )


def draft_proposal(title: str, rationale: str = "", diff: str = "",
                   risk: str = "low", test_plan: str = "",
                   path: str = "", search: str = "", replace: str = "",
                   edits: str = "") -> dict[str, Any]:
    """Grounded wrapper around draft_proposal: convert edits, dry-run, file pending.

    Never approves or applies. Returns ok only when a real proposal id was filed.
    """
    try:
        import vex_proposals
    except Exception as exc:
        return _err(f"Proposals unavailable: {type(exc).__name__}.")
    result = vex_proposals.file_from_brain(
        title or "untitled",
        rationale or title or "",
        diff=diff or "",
        path=path or "",
        search=search or "",
        replace=replace or "",
        edits=edits or "",
        risk=risk or "low",
        test_plan=test_plan or "",
        source="brain",
    )
    item = result.get("item") or {}
    if not result.get("ok"):
        return _err(result.get("reason") or "could not file a proposal")
    pid = str(item.get("id") or "")
    if not pid:
        return _err("the filing call did not return a proposal id")
    if item.get("kind") == "idea" or item.get("needs_implementation"):
        return _ok(
            f"Filed idea proposal #{pid} in the PROPOSALS panel. "
            "It needs an implementation diff before it can be applied. Not applied.",
            id=pid, kind="idea", needs_implementation=True,
        )
    return _ok(
        f"Filed code proposal #{pid} in the PROPOSALS panel, pending your approval. Not applied.",
        id=pid, kind="code",
    )


# ---- dispatcher ---------------------------------------------------------

_HANDLERS: dict[str, Callable[..., dict[str, Any]]] = {
    "set_reminder": set_reminder,
    "set_timer": set_timer,
    "list_reminders": list_reminders,
    "cancel_reminder": cancel_reminder,
    "add_note": add_note,
    "list_notes": list_notes,
    "search_notes": search_notes,
    "web_search": web_search,
    "fetch_page": fetch_page,
    "open_app": open_app,
    "open_url": open_url,
    "open_file": open_file,
    "laptop_health": laptop_health,
    "get_datetime": get_datetime,
    "read_source": read_source,
    "draft_proposal": draft_proposal,
}


def execute(name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
    """Run one allow-listed tool. Unknown names are refused."""
    if name not in _HANDLERS:
        return _err(f"Tool '{name}' is not on my allow-list.")
    args = arguments or {}
    if not isinstance(args, dict):
        return _err("Tool arguments must be an object.")
    # Drop unexpected keys so callers cannot smuggle extras.
    import inspect
    fn = _HANDLERS[name]
    accepted = set(inspect.signature(fn).parameters)
    clean = {k: v for k, v in args.items() if k in accepted}
    try:
        return fn(**clean)
    except Exception as exc:
        return _err(f"Tool '{name}' failed: {type(exc).__name__}.")
