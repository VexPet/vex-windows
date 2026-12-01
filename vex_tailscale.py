"""Detect a permanent Tailscale phone-link URL. Never prints or returns tokens."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from typing import Any, Callable
from urllib.parse import urlparse

DEFAULT_PORT = 8787
TS_SUFFIX = ".ts.net"
ADMIN_RE = re.compile(r"https://login\.tailscale\.com/f/serve[^\s]*", re.IGNORECASE)

_status_fn: Callable[..., dict[str, Any]] | None = None
_serve_fn: Callable[..., dict[str, Any]] | None = None
_apply_https_fn: Callable[..., dict[str, Any]] | None = None
_ensure_http_fn: Callable[..., dict[str, Any]] | None = None


def set_hooks(*, status_fn=None, serve_fn=None, apply_https_fn=None,
              ensure_http_fn=None) -> None:
    """Test hooks. Pass None to restore live Tailscale CLI calls."""
    global _status_fn, _serve_fn, _apply_https_fn, _ensure_http_fn
    _status_fn = status_fn
    _serve_fn = serve_fn
    _apply_https_fn = apply_https_fn
    _ensure_http_fn = ensure_http_fn


def tailscale_bin() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    for path in (
        r"C:\Program Files\Tailscale\tailscale.exe",
        r"C:\Program Files (x86)\Tailscale\tailscale.exe",
    ):
        if os.path.isfile(path):
            return path
    return None


def _run(args: list[str], timeout: float = 8.0) -> subprocess.CompletedProcess[str]:
    exe = tailscale_bin()
    if not exe:
        raise FileNotFoundError("tailscale not installed")
    return subprocess.run(
        [exe, *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout,
    )


def _load_json(args: list[str], timeout: float = 8.0) -> dict[str, Any]:
    try:
        proc = _run(args, timeout=timeout)
    except Exception:
        return {}
    raw = (proc.stdout or "").strip()
    if not raw:
        return {}
    try:
        import json
        data = json.loads(raw)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def origin(url: str) -> str:
    """Scheme + host[:port] only. Drops path, query, and any token."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


def is_tailscale_base(url: str) -> bool:
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").lower()
    return parsed.scheme in {"http", "https"} and host.endswith(TS_SUFFIX)


def is_shareable_base(url: str) -> bool:
    """A base Vex may use as the phone companion origin (no token)."""
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and host.endswith(".trycloudflare.com"):
        return True
    return is_tailscale_base(url)


def _fqdn_from_status(status: dict[str, Any]) -> str:
    self = status.get("Self") if isinstance(status.get("Self"), dict) else {}
    name = str(self.get("DNSName") or status.get("DNSName") or "").strip().rstrip(".")
    return name.lower()


def _online_from_status(status: dict[str, Any]) -> bool:
    backend = str(status.get("BackendState") or "")
    if backend and backend.lower() not in {"running", "ok"}:
        return False
    self = status.get("Self") if isinstance(status.get("Self"), dict) else {}
    if "Online" in self:
        return bool(self.get("Online"))
    if "online" in status:
        return bool(status.get("online"))
    return backend.lower() in {"running", "ok"} or bool(_fqdn_from_status(status))


def _handlers(serve: dict[str, Any]) -> list[tuple[str, int, str]]:
    """Return (host, port, scheme) for each Web serve endpoint."""
    out: list[tuple[str, int, str]] = []
    web = serve.get("Web") if isinstance(serve.get("Web"), dict) else {}
    tcp = serve.get("TCP") if isinstance(serve.get("TCP"), dict) else {}
    https_ports = set()
    http_ports = set()
    for port, conf in tcp.items():
        try:
            n = int(port)
        except (TypeError, ValueError):
            continue
        if not isinstance(conf, dict):
            continue
        if conf.get("HTTPS") or conf.get("HTTPS") is True:
            https_ports.add(n)
        if conf.get("HTTP") or conf.get("HTTP") is True:
            http_ports.add(n)
    for key in web:
        host, _, port_s = str(key).partition(":")
        host = host.strip().lower().rstrip(".")
        try:
            port = int(port_s) if port_s else 443
        except ValueError:
            port = 443
        scheme = "https" if (port in https_ports or port == 443) else "http"
        if port in http_ports and port not in https_ports and port != 443:
            scheme = "http"
        if host:
            out.append((host, port, scheme))
    return out


def parse_admin_url(text: str) -> str:
    match = ADMIN_RE.search(text or "")
    return match.group(0).rstrip(".,)") if match else ""


def detect_base(status: dict[str, Any] | None = None,
                serve: dict[str, Any] | None = None,
                *, port: int = DEFAULT_PORT) -> dict[str, Any]:
    """Pick a permanent Tailscale origin. Prefer HTTPS. Never includes a token."""
    if status is None:
        status = _status_fn() if _status_fn else _load_json(["status", "--json"])
    if serve is None:
        serve = _serve_fn() if _serve_fn else _load_json(["serve", "status", "--json"])
    status = status or {}
    serve = serve or {}
    fqdn = _fqdn_from_status(status)
    online = _online_from_status(status) and bool(fqdn and fqdn.endswith(TS_SUFFIX))
    https_base = ""
    http_base = ""
    if online:
        for host, sv_port, scheme in _handlers(serve):
            if fqdn and host not in {fqdn, fqdn.split(".")[0]} and not host.startswith(fqdn.split(".")[0]):
                # Allow a short MagicDNS name or an FQDN.
                short = fqdn.split(".")[0]
                if host not in {fqdn, short}:
                    continue
            if scheme == "https" and not https_base:
                https_base = origin(f"https://{fqdn}" + ("" if sv_port == 443 else f":{sv_port}"))
            elif scheme == "http" and not http_base:
                https_skip = sv_port == 443
                if not https_skip:
                    http_base = origin(f"http://{fqdn}:{sv_port}")
    mode = "https" if https_base else ("http" if http_base else "")
    base = https_base or http_base
    return {
        "ok": bool(base),
        "online": online,
        "fqdn": fqdn,
        "mode": mode,
        "base": base,
        "https_base": https_base,
        "http_base": http_base,
        "https_ready": bool(https_base),
        "admin_url": "",
        "port": int(port),
    }


def ensure_http_serve(port: int = DEFAULT_PORT, timeout: float = 12.0) -> dict[str, Any]:
    """Configure tailscale serve HTTP -> 127.0.0.1:<port> if missing. No public bind."""
    if _ensure_http_fn:
        return dict(_ensure_http_fn(port) or {})
    try:
        proc = _run(["serve", "--bg", "--yes", f"--http={int(port)}", str(int(port))], timeout=timeout)
        text = (proc.stdout or "") + "\n" + (proc.stderr or "")
        return {"ok": proc.returncode == 0, "admin_url": parse_admin_url(text), "text": text[-400:]}
    except subprocess.TimeoutExpired as exc:
        text = (exc.stdout or "") + "\n" + (exc.stderr or "")
        if isinstance(text, bytes):
            text = text.decode("utf-8", "replace")
        return {"ok": False, "reason": "timeout", "admin_url": parse_admin_url(text)}
    except Exception as exc:
        return {"ok": False, "reason": type(exc).__name__, "admin_url": ""}


def try_enable_https(port: int = DEFAULT_PORT, timeout: float = 12.0) -> dict[str, Any]:
    """Attempt HTTPS serve. If the tailnet still needs a toggle, return the admin URL."""
    if _apply_https_fn:
        return dict(_apply_https_fn(port) or {})
    try:
        proc = _run(["serve", "--bg", "--yes", str(int(port))], timeout=timeout)
        text = (proc.stdout or "") + "\n" + (proc.stderr or "")
        admin = parse_admin_url(text)
        return {"ok": proc.returncode == 0 and not admin, "admin_url": admin, "text": text[-400:]}
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or ""
        err = exc.stderr or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        if isinstance(err, bytes):
            err = err.decode("utf-8", "replace")
        text = out + "\n" + err
        return {"ok": False, "reason": "timeout", "admin_url": parse_admin_url(text)}
    except Exception as exc:
        return {"ok": False, "reason": type(exc).__name__, "admin_url": ""}


def refresh(port: int = DEFAULT_PORT, *, try_https: bool = False,
            ensure_http: bool = False) -> dict[str, Any]:
    """Detect, optionally configure serve, detect again. Safe to call often."""
    info = detect_base(port=port)
    admin = ""
    if info.get("online") and not info.get("https_ready") and try_https:
        result = try_enable_https(port)
        admin = result.get("admin_url") or ""
        if result.get("ok") or admin:
            info = detect_base(port=port)
    if info.get("online") and not info.get("base") and ensure_http:
        result = ensure_http_serve(port)
        admin = admin or result.get("admin_url") or ""
        info = detect_base(port=port)
    if admin:
        info["admin_url"] = admin
    info["checked_at"] = time.time()
    return info
