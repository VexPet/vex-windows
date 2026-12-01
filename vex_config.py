"""Shared, non-secret Vex configuration.

Lives at %LOCALAPPDATA%/Vex/vex_config.json (or the test save
dir). Never stores tokens, keys, or credentials. Permission flags default
off for anything that is not already part of the shipping pet. Vex himself
must not flip permission flags — only an explicit operator command or a
hand edit of this file may do that.
"""
from __future__ import annotations

import json
import os
import tempfile
from copy import deepcopy
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    "owner": {
        "name": "",
        "aliases": [],
        "note": "Optional. If you add your name or aliases, Vex keeps them out of forage queries and sales drafts.",
    },
    "onedrive": {
        "enabled": False,
        "permission_granted": False,
        "implemented": False,
        "note": "OneDrive upload is a stub only. It stays off until the owner grants permission, and no upload is implemented in this version.",
    },
    "readonly_api": {
        "enabled": False,
        "permission_granted": False,
        "implemented": False,
        "exposed": False,
        "note": "Future authenticated read-only API: design note and interface stub only. No endpoint is bound or advertised.",
    },
    "quiet_hours": {
        "enabled": True,
        "start": "23:00",
        "end": "07:00",
        "critical_allowed": True,
    },
    "thresholds": {
        "disk_free_pct": 10.0,
        "ram_pct": 90.0,
        "battery_pct": 20.0,
        "cpu_pct": 90.0,
    },
    "mic": {
        "permission_granted": False,
        "enabled": False,
        "implemented": False,
        "note": "Ambient noise/mic is OFF and not implemented. No microphone access is requested or opened.",
    },
    "layers": {
        "observation": {"enabled": True, "scope": "local-health-events-triggers"},
        "intelligence": {"enabled": True, "scope": "memory-patterns-suggestions-diagnostics"},
        "execution": {"enabled": True, "scope": "allowlisted-actions-with-granted-permissions"},
    },
    "permissions": {
        # Already-shipping allow-listed tool actions stay on; new powers stay off
        # until the owner grants them via command or a config edit.
        "reminders": True,
        "open_app": True,
        "open_url": True,
        "export": True,
        "encrypted_archive": True,
        "observe_event_log": True,
        "rotate_phone_token": True,
        "rotate_archive_key": True,
        "apply_code_proposal": True,
        "mic": False,
        "onedrive_upload": False,
        "expose_readonly_api": False,
        "modify_security_permissions": False,
        "modify_own_safeguards": False,
        "web_foraging": True,
        "autonomous_foraging": False,
    },
    "notifications": {
        "critical": True,
        "normal": True,
        "low": False,
    },
    "battery_intensity": {
        "low_battery_pct": 20.0,
        "poll_multiplier": 1.8,
        "tick_multiplier": 1.6,
        "brain_cooldown_multiplier": 1.5,
    },
    "play": {
        "fling": True,
        "silk": True,
        "laser": True,
        "petting": True,
        "file_feed": True,
        "window_climb": True,
    },
    "update": {
        "auto_apply": False,
        "note": "Drop a zip into the app updates/ folder and say Vex, update. Auto-apply stays off unless you turn it on here.",
    },
    "local_brain": {
        "enabled": False,
        "model": "qwen2.5:1.5b",
        "host": "http://127.0.0.1:11434",
        "keep_alive": "15s",
        "note": "Optional Ollama backend. Used when no cloud key exists or when you say Vex, local brain on.",
    },
    "backup": {
        "target": "",
        "keep": 7,
        "hour": 3,
        "note": "Encrypted backups. Default target is OneDrive/VexBackups if that folder exists, else %USERPROFILE%\\VexBackups.",
    },
    "assist": {
        "code_model": "gemma4:cloud",
        "code_fallback": "qwen2.5:1.5b",
        "copy_model": "gemma4:cloud",
        "copy_fallback": "qwen2.5:1.5b",
        "note": "Vex, code: and Vex, copy: go through the local Ollama server only. Cloud models use :cloud names after ollama signin. No API key is stored in Vex.",
    },
}




def owner_aliases() -> list[str]:
    """Configured owner display names, for faceless drafts and forage sanitising."""
    try:
        cfg = load()
    except Exception:
        return []
    owner = cfg.get("owner") or {}
    names: list[str] = []
    for n in [owner.get("name"), *(owner.get("aliases") or [])]:
        text = str(n or "").strip()
        if text:
            names.append(text)
    return names


def _save_dir() -> Path:
    try:
        import state as st
        return st.save_dir()
    except Exception:
        if os.name == "nt":
            root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        else:
            root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
        path = root / "Vex"
        path.mkdir(parents=True, exist_ok=True)
        return path


def config_path() -> Path:
    return _save_dir() / "vex_config.json"


def _deep_merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = deepcopy(v)
    return out


def load(path: Path | None = None) -> dict[str, Any]:
    p = path or config_path()
    raw: dict[str, Any] = {}
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                raw = data
        except (OSError, json.JSONDecodeError):
            raw = {}
    cfg = _deep_merge(DEFAULTS, raw)
    return cfg


def save(cfg: dict[str, Any], path: Path | None = None) -> Path:
    p = path or config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    merged = _deep_merge(DEFAULTS, cfg or {})
    # Never persist anything that looks like a secret.
    blob = json.dumps(merged, indent=2, ensure_ascii=False, sort_keys=True)
    low = blob.lower()
    if any(s in low for s in ("-----begin", "api_key", "\"token\":")):
        # Config is policy, not a vault. Refuse to write secret-shaped values.
        raise ValueError("vex_config.json must not contain credentials or tokens")
    fd, tmp = tempfile.mkstemp(prefix=".vex_config.", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(blob)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return p


def get(path_dots: str, default: Any = None, cfg: dict[str, Any] | None = None) -> Any:
    cur: Any = load() if cfg is None else cfg
    for part in path_dots.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def permission_granted(name: str, cfg: dict[str, Any] | None = None) -> bool:
    perms = (cfg or load()).get("permissions") or {}
    return bool(perms.get(name))


def set_permission(name: str, granted: bool, *, actor: str) -> dict[str, Any]:
    """Flip a permission flag. actor must be the operator, never 'vex' / 'self'."""
    who = (actor or "").strip().lower()
    if who in {"vex", "self", "pet", "model", "assistant"}:
        raise PermissionError("Vex cannot change his own security permissions")
    if name in {"modify_security_permissions", "modify_own_safeguards"}:
        # These stay locked even for a config edit made through this helper.
        # A hand-edit of the file is the only (discouraged) escape hatch.
        raise PermissionError("safeguard permissions cannot be flipped at runtime")
    cfg = load()
    cfg.setdefault("permissions", {})[name] = bool(granted)
    save(cfg)
    return cfg


def layer_enabled(name: str, cfg: dict[str, Any] | None = None) -> bool:
    layers = (cfg or load()).get("layers") or {}
    row = layers.get(name) or {}
    return bool(row.get("enabled", True))
