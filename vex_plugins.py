"""Tiny plugin loader for Vex.

Plugins live in the app's plugins/ folder as ordinary .py files. Each must
define register(api). A plugin that raises during load, a command, or a
tick is disabled and does not take Vex down with it.
"""
from __future__ import annotations

import importlib.util
import traceback
from pathlib import Path
from typing import Any, Callable

_PLUGIN_DIR_OVERRIDE: Path | None = None
_registry: list[dict[str, Any]] = []
_loaded = False


class PluginAPI:
    """The documented surface a plugin is allowed to use."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.commands: list[dict[str, Any]] = []
        self.ticks: list[dict[str, Any]] = []
        self.menu_items: list[dict[str, Any]] = []
        self._log: list[str] = []

    def add_command(self, name: str, handler: Callable[..., str], help: str = "") -> None:
        verb = " ".join(str(name or "").strip().lower().split())
        if not verb or not callable(handler):
            return
        self.commands.append({"name": verb, "handler": handler, "help": str(help or "")})

    def add_tick(self, handler: Callable[..., Any], interval_s: float = 60.0) -> None:
        if not callable(handler):
            return
        self.ticks.append({
            "handler": handler,
            "interval": max(5.0, float(interval_s or 60.0)),
            "next": 0.0,
        })

    def add_menu_item(self, label: str, handler: Callable[..., Any]) -> None:
        title = str(label or "").strip()
        if not title or not callable(handler):
            return
        self.menu_items.append({"label": title[:16], "handler": handler})

    def log(self, message: str) -> None:
        text = " ".join(str(message or "").split())
        if text:
            self._log.append(text[:200])


def reset_for_tests() -> None:
    global _PLUGIN_DIR_OVERRIDE, _registry, _loaded
    _PLUGIN_DIR_OVERRIDE = None
    _registry = []
    _loaded = False


def plugin_dir() -> Path:
    if _PLUGIN_DIR_OVERRIDE is not None:
        return Path(_PLUGIN_DIR_OVERRIDE)
    return Path(__file__).resolve().parent / "plugins"


def _disable(entry: dict[str, Any], error: str) -> None:
    entry["enabled"] = False
    entry["error"] = (error or "error")[:240]
    entry["api"] = None


def _load_one(path: Path) -> dict[str, Any]:
    name = path.stem
    entry: dict[str, Any] = {
        "name": name,
        "path": str(path),
        "enabled": False,
        "error": "",
        "api": None,
    }
    try:
        spec = importlib.util.spec_from_file_location(f"vex_plugin_{name}", path)
        if spec is None or spec.loader is None:
            _disable(entry, "could not load")
            return entry
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        register = getattr(module, "register", None)
        if not callable(register):
            _disable(entry, "no register(api) function")
            return entry
        api = PluginAPI(name)
        register(api)
        entry["enabled"] = True
        entry["api"] = api
        return entry
    except Exception as exc:
        _disable(entry, f"{type(exc).__name__}: {exc}")
        return entry


def load_plugins(*, force: bool = False) -> list[dict[str, Any]]:
    global _registry, _loaded
    if _loaded and not force:
        return _registry
    _registry = []
    folder = plugin_dir()
    folder.mkdir(parents=True, exist_ok=True)
    for path in sorted(folder.glob("*.py")):
        if path.name.startswith("_"):
            continue
        _registry.append(_load_one(path))
    _loaded = True
    return _registry


def plugins() -> list[dict[str, Any]]:
    if not _loaded:
        load_plugins()
    return list(_registry)


def find_command(verb: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    key = " ".join((verb or "").strip().lower().split())
    if not key:
        return None
    for entry in plugins():
        if not entry.get("enabled"):
            continue
        api = entry.get("api")
        if api is None:
            continue
        for cmd in api.commands:
            if cmd["name"] == key:
                return entry, cmd
    return None


def handle_command(verb: str, arg: str = "") -> dict[str, Any] | None:
    found = find_command(verb)
    if not found:
        return None
    entry, cmd = found
    try:
        result = cmd["handler"](arg)
        text = result if isinstance(result, str) else ("" if result is None else str(result))
        return {"ok": True, "text": text or "Done.", "plugin": entry["name"]}
    except Exception as exc:
        _disable(entry, f"command crashed: {type(exc).__name__}")
        return {
            "ok": False,
            "text": f"Plugin {entry['name']} crashed and was disabled.",
            "plugin": entry["name"],
            "error": type(exc).__name__,
        }


def tick(now: float) -> None:
    for entry in plugins():
        if not entry.get("enabled"):
            continue
        api = entry.get("api")
        if api is None:
            continue
        for item in api.ticks:
            if now < float(item.get("next") or 0):
                continue
            item["next"] = now + float(item.get("interval") or 60.0)
            try:
                item["handler"]()
            except Exception:
                _disable(entry, "tick crashed: " + traceback.format_exc().splitlines()[-1][:160])
                break


def menu_items() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for entry in plugins():
        if not entry.get("enabled"):
            continue
        api = entry.get("api")
        if api is None:
            continue
        for row in api.menu_items:
            items.append({"label": row["label"], "handler": row["handler"], "plugin": entry["name"]})
    return items


def status_line() -> str:
    rows = plugins()
    if not rows:
        return "Plugins: none in the plugins folder."
    live = [r["name"] for r in rows if r.get("enabled")]
    dead = [r["name"] for r in rows if not r.get("enabled")]
    parts = [f"{len(live)} loaded"]
    if live:
        parts.append(", ".join(live))
    if dead:
        parts.append("disabled: " + ", ".join(dead))
    return "Plugins: " + " — ".join(parts)


def parse_plugin_verb(body: str) -> dict[str, str] | None:
    """If the line matches a plugin command (full verb, possibly with an argument)."""
    low = " ".join((body or "").strip().lower().split())
    if not low:
        return None
    # Prefer the longest registered verb so "hello plugin extra" still matches.
    verbs: list[str] = []
    for entry in plugins():
        if not entry.get("enabled"):
            continue
        api = entry.get("api")
        if api is None:
            continue
        verbs.extend(cmd["name"] for cmd in api.commands)
    verbs.sort(key=len, reverse=True)
    for verb in verbs:
        if low == verb or low.startswith(verb + " "):
            arg = low[len(verb):].strip()
            return {"name": "plugin", "arg": verb, "rest": arg}
    return None
