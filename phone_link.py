"""LAN phone companion for Vex.

A stdlib HTTP server bound for the local network. Every request needs the
pairing token stored in the save folder. No source files, keys, or arbitrary
paths are served.
"""
from __future__ import annotations

import hmac
import re
import subprocess
import json
import os
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

import art
import brain
import cloud
import dreams
import state as st
import tools

PHONE_DIR = Path(__file__).resolve().parent / "phone"
DEFAULT_PORT = 8787
MAX_BODY = 8 * 1024
def _sprite_root() -> Path:
    try:
        return art.sprite_root().resolve()
    except Exception:
        return art.SPRITE_DIR.resolve()

SPRITE_ROOT = art.SPRITE_DIR.resolve()
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/sw.js": ("sw.js", "application/javascript; charset=utf-8"),
    "/icon-192.png": ("icon-192.png", "image/png"),
    "/icon-512.png": ("icon-512.png", "image/png"),
    "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
    "/favicon.ico": ("icon-192.png", "image/png"),
}

_lock = threading.Lock()
_instance: "PhoneServer | None" = None


def token_path() -> Path:
    return st.save_dir() / "phone_token.json"


def _valid_token(token: str) -> bool:
    return len(token) >= 16 and all(c.isalnum() or c in "-_" for c in token)


def load_or_create_token() -> str:
    data: dict[str, Any] = {}
    try:
        import vex_memory
        vex_memory.ingest_once()
        raw = vex_memory.load_document("phone_token")
        if isinstance(raw, dict):
            data = raw
    except Exception:
        data = {}
    token = str(data.get("token") or "").strip()
    if not _valid_token(token):
        # Fallback to the on-disk file (existing pairing) before minting a new one.
        path = token_path()
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    data = raw
                    token = str(data.get("token") or "").strip()
            except (OSError, json.JSONDecodeError):
                pass
    if not _valid_token(token):
        token = secrets.token_urlsafe(24)
        data = {"token": token, "created_at": time.time()}
    # Persist only to the encrypted store — never rewrite phone_token.json.
    try:
        import vex_memory
        vex_memory.persist_document("phone_token", {"token": token, "created_at": data.get("created_at") or time.time()})
    except Exception:
        pass
    return token


def rotate_token() -> str:
    """Mint a new pairing token. Previous token is kept encrypted so it can be restored.
    Never prints the token. The running server is updated if present; the phone must rescan.
    """
    import secrets
    old = ""
    try:
        old = load_or_create_token()
    except Exception:
        old = ""
    try:
        import vex_memory
        if old:
            raw = vex_memory.load_document("phone_token") or {}
            vex_memory.persist_document("phone_token_previous", {
                "token": old,
                "created_at": (raw or {}).get("created_at") if isinstance(raw, dict) else None,
                "replaced_at": time.time(),
            })
        token = secrets.token_urlsafe(24)
        vex_memory.persist_document("phone_token", {"token": token, "created_at": time.time(), "rotated": True})
    except Exception as exc:
        token = secrets.token_urlsafe(24)
        try:
            global _rotate_error
            _rotate_error = type(exc).__name__ + ":" + str(exc)[:120]
        except Exception:
            pass
    # Refresh the share URL if one already exists, without logging it.
    try:
        path = phone_url_path()
        if path.exists():
            from urllib.parse import urlparse, urlunparse
            current = path.read_text(encoding="utf-8").strip()
            parsed = urlparse(current)
            if parsed.scheme and parsed.netloc:
                write_phone_url(urlunparse((parsed.scheme, parsed.netloc, "/", "", "t=" + token, "")))
    except Exception:
        pass
    try:
        global _instance
        if _instance is not None:
            _instance.token = token
    except Exception:
        pass
    return token


def restore_previous_token() -> bool:
    """Restore the pre-rotation pairing token if one was saved. Used to keep an existing phone pair."""
    try:
        import vex_memory
        raw = vex_memory.load_document("phone_token_previous") or {}
        token = str((raw or {}).get("token") or "").strip()
        if not _valid_token(token):
            return False
        vex_memory.persist_document("phone_token", {
            "token": token,
            "created_at": raw.get("created_at") or time.time(),
            "restored": True,
        })
        path = phone_url_path()
        if path.exists():
            from urllib.parse import urlparse, urlunparse
            current = path.read_text(encoding="utf-8").strip()
            parsed = urlparse(current)
            if parsed.scheme and parsed.netloc:
                write_phone_url(urlunparse((parsed.scheme, parsed.netloc, "/", "", "t=" + token, "")))
        try:
            global _instance
            if _instance is not None:
                _instance.token = token
        except Exception:
            pass
        return True
    except Exception:
        return False


def lan_ip() -> str:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
        finally:
            sock.close()
        if ip and not ip.startswith("127.") and not ip.startswith("169.254."):
            return ip
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
    except OSError:
        pass
    return "127.0.0.1"


def public_url(token: str, host: str | None = None, port: int = DEFAULT_PORT) -> str:
    return f"http://{host or lan_ip()}:{int(port)}/?t={token}"


def _extract_token(handler: BaseHTTPRequestHandler) -> str:
    parsed = urlparse(handler.path)
    qs = parse_qs(parsed.query)
    for key in ("t", "token"):
        vals = qs.get(key) or []
        if vals and vals[0]:
            return str(vals[0])
    auth = handler.headers.get("X-Vex-Token") or ""
    if auth.strip():
        return auth.strip()
    header = handler.headers.get("Authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    cookie = handler.headers.get("Cookie") or ""
    for part in cookie.split(";"):
        name, _, val = part.strip().partition("=")
        if name == "vex_t" and val:
            return val.strip()
    return ""


def tokens_match(provided: str, expected: str) -> bool:
    if not provided or not expected:
        return False
    if len(provided) != len(expected):
        # compare_digest requires equal length; still do a dummy compare
        hmac.compare_digest(expected, expected)
        return False
    return hmac.compare_digest(provided, expected)


def _safe_sprite_path(path: Path) -> Path | None:
    try:
        resolved = path.resolve()
    except OSError:
        return None
    roots = [SPRITE_ROOT]
    try:
        roots.append(_sprite_root())
        roots.append(art.SPRITE_CLASSIC_DIR.resolve())
        roots.append(art.SPRITE_MESH_DIR.resolve())
    except Exception:
        pass
    ok = False
    for root in roots:
        try:
            resolved.relative_to(root)
            ok = True
            break
        except (ValueError, TypeError):
            continue
    if not ok:
        return None
    if not resolved.is_file() or resolved.suffix.lower() != ".png":
        return None
    return resolved


def snapshot(app: Any) -> dict[str, Any]:
    state = getattr(app, "state", None) or {}
    mind = getattr(app, "mind", None)
    traits: dict[str, float] = {}
    try:
        if mind is not None:
            raw = (mind.data or {}).get("traits") or {}
            for k, v in raw.items():
                try:
                    traits[str(k)] = round(float(v), 3)
                except (TypeError, ValueError):
                    continue
    except Exception:
        traits = {}
    health = None
    ticker = "CPU --  RAM --  DSK --  BAT --  UP --"
    try:
        health = tools.cached_health()
        ticker = tools.format_ticker(health)
    except Exception:
        health = None
    compact_health = None
    if isinstance(health, dict):
        ram = health.get("ram") or {}
        disk = health.get("disk") or {}
        bat = health.get("battery") or {}
        up = health.get("uptime") or {}
        compact_health = {
            "cpu_percent": health.get("cpu_percent"),
            "ram_percent": ram.get("used_percent"),
            "disk_percent": disk.get("used_percent"),
            "battery_percent": bat.get("percent"),
            "battery_on_ac": bool(bat.get("on_ac")) if bat else None,
            "uptime": up.get("human"),
        }
    brain_name = "offline"
    try:
        brain_name = cloud.brain_status()
    except Exception:
        pass
    return {
        "ok": True,
        "name": state.get("name") or "Vex",
        "stage": state.get("stage") or "kit",
        "stage_label": st.STAGE_LABELS.get(state.get("stage") or "kit", "Imp Kit"),
        "generation": int(state.get("generation") or 1),
        "hunger": round(float(state.get("hunger") or 0), 2),
        "energy": round(float(state.get("energy") or 0), 2),
        "mood": round(float(state.get("mood") or 0), 2),
        "bond": round(float(state.get("bond") or 0), 2),
        "sleeping": bool(state.get("sleeping")),
        "care_points": int(state.get("care_points") or 0),
        "traits": traits,
        "ticker": ticker,
        "health": compact_health,
        "brain": brain_name,
        "pose": _current_pose(app, state),
        "local_brain": _local_brain_flag(app),
        "voice": _voice_payload(),
    }



def _voice_payload() -> dict[str, Any]:
    """Counts and flags only — no audio and no wake-phrase text."""
    try:
        import vex_voice
        return vex_voice.listen_status()
    except Exception:
        return {
            "enabled": False,
            "listening": False,
            "mode": "",
            "remaining_s": 0,
            "label": "",
            "loading": False,
        }


def _current_pose(app: Any, state: dict | None = None) -> str:
    state = state or getattr(app, "state", None) or {}
    try:
        if hasattr(app, "current_pose"):
            return str(app.current_pose() or "sit")
    except Exception:
        pass
    return getattr(app, "pose", None) or ("sleep" if state.get("sleeping") else "sit")


def sprite_path_for(app: Any) -> Path | None:
    state = getattr(app, "state", None) or {}
    stage = state.get("stage") or "kit"
    pose = "sit"
    try:
        if hasattr(app, "current_pose"):
            pose = app.current_pose()
        else:
            pose = getattr(app, "pose", None) or ("sleep" if state.get("sleeping") else "sit")
    except Exception:
        pose = getattr(app, "pose", None) or "sit"
    t0 = float(getattr(app, "t0", 0) or 0)
    t = max(0.0, time.time() - t0) if t0 else time.time()
    facing = int(getattr(app, "facing", 1) or 1)
    blink_until = float(getattr(app, "blink_until", 0) or 0)
    blink = time.time() < blink_until
    withered = False
    try:
        withered = st.is_withered(state)
    except Exception:
        pass
    return _safe_sprite_path(art.frame_path(stage, pose, t, facing, withered, blink))


def chat_payload(limit: int = 16) -> dict[str, Any]:
    items = []
    try:
        hist = cloud._load_history()
    except Exception:
        hist = []
    import hashlib
    start = max(0, len(hist) - limit)
    for i, msg in enumerate(hist[-limit:]):
        role = msg.get("role")
        content = (msg.get("content") or "").strip()
        if role in ("user", "assistant", "meta") and content:
            raw = f"{start + i}:{role}:{content}"
            mid = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
            item = {"id": mid, "role": role, "content": content[:2000]}
            if msg.get("at"):
                item["at"] = msg.get("at")
            items.append(item)
    return {"ok": True, "messages": items}


def dreams_payload(limit: int = 12) -> dict[str, Any]:
    rows = []
    try:
        recents = dreams.recent_dreams(limit)
    except Exception:
        recents = []
    for i, row in enumerate(recents):
        at = float(row.get("at") or 0)
        try:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(at)) if at else ""
        except Exception:
            when = ""
        rows.append({
            "id": f"d-{int(at * 1000) if at else i}-{(row.get('text') or '')[:24]}".replace(" ", "_"),
            "when": when,
            "source": row.get("source") or "local",
            "kind": row.get("kind") or "",
            "text": (row.get("text") or "")[:600],
            "hunger": row.get("hunger"),
            "energy": row.get("energy"),
            "potency": row.get("potency"),
        })
    return {"ok": True, "dreams": rows}


def call_on_ui(app: Any, fn: Callable[[], Any], timeout: float = 8.0) -> Any:
    root = getattr(app, "root", None)
    if root is None:
        return fn()
    box: dict[str, Any] = {}
    ev = threading.Event()

    def wrap() -> None:
        try:
            box["r"] = fn()
        except Exception as exc:
            box["e"] = exc
        ev.set()

    try:
        root.after(0, wrap)
    except Exception:
        return fn()
    if not ev.wait(timeout):
        raise TimeoutError("UI thread did not answer in time")
    if "e" in box:
        raise box["e"]
    return box.get("r")


def _action_aliases(name: str) -> str:
    name = (name or "").strip().lower()
    if name in ("touch", "pat", "scratch"):
        return "pet"
    if name in ("talk", "listen", "ptt", "talk window"):
        return "talk"
    return name


class PhoneHandler(BaseHTTPRequestHandler):
    server_version = "VexPet/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        path = urlparse(self.path).path
        try:
            sys_stderr = __import__("sys").stderr
            sys_stderr.write("phone %s %s\n" % (self.command, path))
        except Exception:
            pass

    def _send(self, code: int, body: bytes, content_type: str, token: str | None = None,
              extra: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        if token:
            cookie = f"vex_t={token}; Path=/; SameSite=Lax; Max-Age=2592000"
            proto = (self.headers.get("X-Forwarded-Proto") or "").lower()
            if proto == "https" or (self.headers.get("Host") or "").endswith(".trycloudflare.com"):
                cookie += "; Secure"
            self.send_header("Set-Cookie", cookie)
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, payload: dict[str, Any], token: str | None = None) -> None:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send(code, raw, "application/json; charset=utf-8", token=token)

    def _deny(self, code: int = 401, message: str = "pairing token required") -> None:
        self._json(code, {"ok": False, "error": message})

    def _authorized(self) -> str | None:
        expected = getattr(self.server, "token", "")  # type: ignore[attr-defined]
        provided = _extract_token(self)
        if not tokens_match(provided, expected):
            self._deny()
            return None
        return expected

    def _read_json(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        if length < 0 or length > MAX_BODY:
            return {}
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def do_HEAD(self) -> None:
        self.do_GET(head_only=True)

    def do_GET(self, head_only: bool = False) -> None:
        token = self._authorized()
        if not token:
            return
        path = urlparse(self.path).path
        app = getattr(self.server, "app", None)
        if path == "/manifest.webmanifest":
            self._send(200, _manifest(token).encode("utf-8"),
                       "application/manifest+json; charset=utf-8", token=token)
            return
        if path in STATIC_FILES:
            name, ctype = STATIC_FILES[path]
            dest = (PHONE_DIR / name).resolve()
            try:
                dest.relative_to(PHONE_DIR.resolve())
            except ValueError:
                self._deny(404, "not found")
                return
            if not dest.is_file():
                self._deny(404, "not found")
                return
            body = dest.read_bytes()
            extra = {}
            if name == "sw.js":
                extra["Service-Worker-Allowed"] = "/"
                extra["Cache-Control"] = "no-cache"
            self._send(200, body, ctype, token=token, extra=extra)
            return
        if path == "/api/status":
            self._json(200, snapshot(app), token=token)
            return
        if path in ("/api/sprite", "/api/sprite.png"):
            dest = sprite_path_for(app)
            if dest is None:
                self._deny(404, "sprite unavailable")
                return
            self._send(200, dest.read_bytes(), "image/png", token=token,
                       extra={"Cache-Control": "no-store"})
            return
        if path == "/api/chat":
            self._json(200, chat_payload(), token=token)
            return
        if path == "/api/dreams":
            self._json(200, dreams_payload(), token=token)
            return
        if path == "/api/proposals":
            qs = parse_qs(urlparse(self.path).query)
            flag = str((qs.get("failed") or qs.get("include_failed") or ["0"])[0]).lower()
            include_failed = flag in {"1", "true", "yes", "on"}
            self._json(200, _proposals_payload(include_failed=include_failed), token=token)
            return
        if path == "/api/watchman":
            qs = parse_qs(urlparse(self.path).query)
            queried = str((qs.get("query") or ["0"])[0]).lower() in {"1", "true", "yes", "on"}
            self._json(200, _watchman_payload(queried=queried), token=token)
            return
        if path == "/api/notes":
            self._json(200, _notes_payload(app), token=token)
            return
        if path == "/api/resume":
            self._json(200, _resume_payload(app), token=token)
            return
        if path == "/api/digest":
            self._json(200, _digest_payload(app), token=token)
            return
        if path == "/api/motion":
            self._json(200, _motion_payload(app), token=token)
            return
        if path == "/api/folder":
            self._json(200, _folder_payload(app), token=token)
            return
        if path == "/api/daily":
            self._json(200, _daily_payload(app), token=token)
            return
        if path == "/api/money":
            self._json(200, _money_payload(app), token=token)
            return
        if path == "/api/clipboard":
            self._json(200, _clipboard_payload(app), token=token)
            return
        if path == "/api/sales":
            self._json(200, _sales_payload(app), token=token)
            return
        if path == "/api/brain":
            self._json(200, _brain_payload(app), token=token)
            return
        if path == "/api/briefing":
            self._json(200, _briefing_payload(app), token=token)
            return
        self._deny(404, "not found")

    def do_POST(self) -> None:
        token = self._authorized()
        if not token:
            return
        path = urlparse(self.path).path
        app = getattr(self.server, "app", None)
        body = self._read_json()
        try:
            if path == "/api/action":
                self._json(200, _handle_action(app, body), token=token)
                return
            if path == "/api/chat":
                self._json(200, _handle_chat(app, body), token=token)
                return
            if path == "/api/dream":
                self._json(200, _handle_dream(app, body), token=token)
                return
            if path == "/api/proposals":
                self._json(200, _handle_proposals(body), token=token)
                return
            if path == "/api/watchman":
                self._json(200, _handle_watchman(body), token=token)
                return
            if path == "/api/notes":
                self._json(200, _handle_notes(app, body), token=token)
                return
            if path == "/api/resume":
                self._json(200, _resume_payload(app), token=token)
                return
            if path == "/api/digest":
                self._json(200, _handle_digest(app, body), token=token)
                return
            if path == "/api/motion":
                self._json(200, _handle_motion(app, body), token=token)
                return
            if path == "/api/folder":
                self._json(200, _handle_folder(app, body), token=token)
                return
            if path == "/api/daily":
                self._json(200, _handle_daily(app, body), token=token)
                return
            if path == "/api/money":
                self._json(200, _handle_money(app, body), token=token)
                return
            if path == "/api/clipboard":
                self._json(200, _handle_clipboard(app, body), token=token)
                return
            if path == "/api/sales":
                self._json(200, _handle_sales(app, body), token=token)
                return
            if path == "/api/brain":
                self._json(200, _handle_brain(app, body), token=token)
                return
            if path == "/api/briefing":
                self._json(200, _handle_briefing(app, body), token=token)
                return
        except TimeoutError:
            self._json(504, {"ok": False, "error": "Vex is still thinking. Try again in a moment."}, token=token)
            return
        except Exception:
            self._json(500, {"ok": False, "error": "request failed"}, token=token)
            return
        self._deny(404, "not found")

    def do_PUT(self) -> None:
        self._deny(405, "method not allowed")

    def do_DELETE(self) -> None:
        self._deny(405, "method not allowed")


def _manifest(token: str) -> str:
    q = f"?t={token}"
    data = {
        "name": "Vex",
        "short_name": "Vex",
        "description": "A humming metal buddy, linked to the laptop pet.",
        "start_url": "/" + q,
        "scope": "/",
        "display": "standalone",
        "orientation": "portrait",
        "background_color": "#000000",
        "theme_color": "#000000",
        "icons": [
            {"src": "/icon-192.png" + q, "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
            {"src": "/icon-512.png" + q, "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
        ],
        "id": "vex-phone-companion",
    }
    return json.dumps(data, indent=2)




def _phone_store(app: Any | None = None):
    store = getattr(app, "memory_store", None) if app is not None else None
    if store is not None:
        return store
    try:
        import vex_memory
        return vex_memory.open_store()
    except Exception:
        return None


def _phone_nonce() -> str:
    try:
        import vex_proposals
        return vex_proposals.current_nonce()
    except Exception:
        return ""


def _require_nonce(body: dict[str, Any] | None) -> dict[str, Any] | None:
    import vex_proposals
    nonce = str((body or {}).get("nonce") or "")
    return vex_proposals._consume_nonce(nonce, None, True)


def _watchman_payload(*, queried: bool = False) -> dict[str, Any]:
    import vex_watchman
    try:
        vex_watchman.maybe_sample(queried=queried)
    except Exception:
        pass
    return vex_watchman.payload(queried=queried, nonce=_phone_nonce())


def _notes_payload(app: Any | None) -> dict[str, Any]:
    import vex_desk
    import vex_inbox
    store = _phone_store(app)
    out = vex_inbox.payload(store, nonce=_phone_nonce())
    desk = vex_desk.payload_notes(store, nonce=_phone_nonce())
    out["desk_notes"] = desk.get("notes") or []
    return out


def _resume_payload(app: Any | None) -> dict[str, Any]:
    import vex_desk
    return vex_desk.payload_resume(_phone_store(app), app, nonce=_phone_nonce())


def _digest_payload(app: Any | None) -> dict[str, Any]:
    import vex_digest
    return vex_digest.payload(_phone_store(app), nonce=_phone_nonce())


def _handle_watchman(body: dict[str, Any] | None) -> dict[str, Any]:
    bad = _require_nonce(body)
    if bad:
        out = _watchman_payload()
        out.update(bad)
        return out
    import vex_watchman
    action = str((body or {}).get("action") or "").strip().lower()
    alert_id = str((body or {}).get("id") or "")
    if action in {"dismiss", "watchman_dismiss"}:
        r = vex_watchman.dismiss(alert_id, actor="operator")
    elif action in {"approve_close", "close", "approve close"}:
        r = vex_watchman.approve_close(alert_id, actor="operator")
    else:
        r = {"ok": False, "reason": "unknown action", "message": "Unknown watchman action."}
    out = _watchman_payload()
    out["ok"] = bool(r.get("ok"))
    out["message"] = r.get("message") or ""
    if not r.get("ok"):
        out["error"] = r.get("reason") or "refused"
    return out


def _handle_notes(app: Any | None, body: dict[str, Any] | None) -> dict[str, Any]:
    bad = _require_nonce(body)
    if bad:
        out = _notes_payload(app)
        out.update(bad)
        return out
    import vex_inbox
    store = _phone_store(app)
    action = str((body or {}).get("action") or "").strip().lower()
    if action in {"done", "close"}:
        r = vex_inbox.done(store, (body or {}).get("n") or (body or {}).get("id") or 0)
    elif action in {"find", "search"}:
        hits = vex_inbox.find(store, str((body or {}).get("query") or (body or {}).get("q") or ""))
        out = _notes_payload(app)
        out["ok"] = True
        out["hits"] = hits
        out["message"] = vex_inbox.format_list(hits, empty="No notes matched.")
        return out
    else:
        r = vex_inbox.add(store, str((body or {}).get("text") or ""))
    out = _notes_payload(app)
    out["ok"] = bool(r.get("ok"))
    out["message"] = r.get("message") or ""
    if not r.get("ok"):
        out["error"] = r.get("reason") or "refused"
    return out



def _motion_payload(app: Any | None = None) -> dict:
    import vex_movement
    out = vex_movement.payload(nonce=_phone_nonce())
    try:
        out["zero_g"] = bool(vex_movement.is_zero_g(getattr(app, "stalk", None)))
    except Exception:
        out["zero_g"] = False
    return out


def _handle_motion(app: Any | None, body: dict[str, Any] | None) -> dict[str, Any]:
    bad = _require_nonce(body)
    if bad:
        out = _motion_payload(app)
        out.update(bad)
        return out
    import vex_movement
    store = _phone_store(app)
    action = str((body or {}).get("action") or "").strip().lower().replace("_", " ").replace("-", " ")
    if action in {"reset", "reset movement"}:
        r = vex_movement.nudge("reset", store=store)
    elif action in {"slower", "faster", "trail longer", "trail shorter",
                    "mesh monkeys", "mesh monkey", "erratic", "erratic dash",
                    "calm core", "smooth", "smooth glide"}:
        r = vex_movement.nudge(action, store=store)
    elif action in {"zero g", "zero gravity", "zerog", "0g", "0 g"}:
        r = vex_movement.command_zero_g(app, "start")
    elif action in {"land", "end zero g", "stop zero g", "zero g off"}:
        r = vex_movement.command_zero_g(app, "land")
    else:
        updates = {}
        for key in ("cruise_speed", "trail_amp", "trail_freq", "thrust_speed", "mode", "zero_g_idle_s"):
            if key in (body or {}) and (body or {}).get(key) is not None:
                updates[key] = (body or {}).get(key)
        if not updates:
            r = {"ok": False, "reason": "unknown action", "message": "Unknown motion action."}
        else:
            vex_movement.apply_settings(updates, store=store)
            r = {"ok": True, "message": "Movement updated.", "settings": vex_movement.snapshot()}
    try:
        vex_movement.schedule_visual_refresh(app)
    except Exception:
        pass
    out = _motion_payload(app)
    out["ok"] = bool(r.get("ok"))
    out["message"] = r.get("message") or ""
    if not r.get("ok"):
        out["error"] = r.get("reason") or "refused"
    return out


def _money_payload(app: Any | None = None) -> dict:
    import vex_money
    return vex_money.payload(_phone_store(app), nonce=_phone_nonce())


def _handle_money(app: Any | None, body: dict[str, Any] | None) -> dict[str, Any]:
    bad = _require_nonce(body)
    if bad:
        out = _money_payload(app)
        out.update(bad)
        return out
    import vex_money
    store = _phone_store(app)
    action = str((body or {}).get("action") or "").strip().lower().replace("-", "_")
    if action in {"set_key", "setkey", "save_key"}:
        r = vex_money.set_key(store, str((body or {}).get("key") or (body or {}).get("value") or ""))
    elif action in {"refresh", "pulse", "fetch"}:
        r = vex_money.refresh(store)
    else:
        r = {"ok": False, "reason": "unknown action", "message": "Unknown money action."}
    out = _money_payload(app)
    out["ok"] = bool(r.get("ok"))
    out["message"] = r.get("message") or r.get("celebrate_text") or ""
    if r.get("celebrate"):
        out["celebrate"] = True
        out["celebrate_text"] = r.get("celebrate_text") or ""
    if not r.get("ok"):
        out["error"] = r.get("reason") or "refused"
    return out


def _sales_payload(app: Any | None = None) -> dict:
    import vex_sales
    return vex_sales.payload(_phone_store(app), nonce=_phone_nonce())


def _handle_sales(app: Any | None, body: dict[str, Any] | None) -> dict[str, Any]:
    bad = _require_nonce(body)
    if bad:
        out = _sales_payload(app)
        out.update(bad)
        return out
    import vex_sales
    store = _phone_store(app)
    action = str((body or {}).get("action") or "").strip().lower().replace("-", "_")
    item_id = str((body or {}).get("id") or (body or {}).get("item_id") or "")
    if action in {"approve_all", "approveall"}:
        r = vex_sales.approve_all()
    elif action in {"approve"}:
        r = vex_sales.approve(store, item_id, actor="operator")
    elif action in {"deny"}:
        r = vex_sales.deny(store, item_id, actor="operator")
    elif action in {"copy"}:
        r = vex_sales.mark_copied(store, item_id, actor="operator")
    elif action in {"set_sales_key", "set_key", "save_key"}:
        # Only the dedicated sales-key actions store the write key.
        # "set_key" on this route is the sales key, never the money-pulse key.
        if action == "set_key":
            # Keep the name distinct in the phone UI; still accepted here as sales.
            r = vex_sales.set_sales_key(store, str((body or {}).get("key") or (body or {}).get("value") or ""))
        else:
            r = vex_sales.set_sales_key(store, str((body or {}).get("key") or (body or {}).get("value") or ""))
    elif action in {"idea", "sales_idea"}:
        r = vex_sales.sales_idea(store)
    elif action in {"draft_post"}:
        r = vex_sales.draft_post(store, topic=str((body or {}).get("topic") or ""), use_brain=False)
    else:
        r = {"ok": False, "reason": "unknown action", "message": "Unknown sales action."}
    out = _sales_payload(app)
    out["ok"] = bool(r.get("ok"))
    out["message"] = r.get("message") or ""
    if r.get("copy_text"):
        out["copy_text"] = r.get("copy_text")
    if r.get("item"):
        out["item"] = r.get("item")
    if not r.get("ok"):
        out["error"] = r.get("reason") or "refused"
        # approved-pending still returns a human message and the item
        if r.get("reason") == "needs_sales_key":
            out["ok"] = False
    return out


def _clipboard_payload(app: Any | None = None) -> dict:
    import vex_clipboard
    store = _phone_store(app)
    return {
        "ok": True,
        "enabled": vex_clipboard.is_enabled(store),
        "count": len(vex_clipboard.items(store)),
        "nonce": _phone_nonce(),
    }


def _handle_clipboard(app: Any | None, body: dict[str, Any] | None) -> dict[str, Any]:
    bad = _require_nonce(body)
    if bad:
        out = _clipboard_payload(app)
        out.update(bad)
        return out
    import vex_clipboard
    store = _phone_store(app)
    action = str((body or {}).get("action") or "").strip().lower()
    if action in {"off", "disable"}:
        vex_clipboard.set_enabled(False, store)
        r = {"ok": True, "message": "Clipboard memory is off."}
    elif action in {"on", "enable"}:
        vex_clipboard.set_enabled(True, store)
        r = {"ok": True, "message": "Clipboard memory is on."}
    elif action in {"clear"}:
        vex_clipboard.clear(store)
        r = {"ok": True, "message": "Clipboard history cleared."}
    elif action in {"search"}:
        hits = vex_clipboard.search(store, str((body or {}).get("query") or ""))
        out = _clipboard_payload(app)
        out["ok"] = True
        out["hits"] = [{"text": (h.get("text") or "")[:200], "at": h.get("at")} for h in hits]
        out["message"] = vex_clipboard.format_hits(hits, str((body or {}).get("query") or ""))
        return out
    else:
        r = {"ok": False, "reason": "unknown action", "message": "Unknown clipboard action."}
    out = _clipboard_payload(app)
    out["ok"] = bool(r.get("ok"))
    out["message"] = r.get("message") or ""
    if not r.get("ok"):
        out["error"] = r.get("reason") or "refused"
    return out


def _folder_payload(app: Any | None = None) -> dict:
    import vex_folders
    return vex_folders.payload(_phone_store(app), nonce=_phone_nonce())


def _handle_folder(app: Any | None, body: dict[str, Any] | None) -> dict[str, Any]:
    bad = _require_nonce(body)
    if bad:
        out = _folder_payload(app)
        out.update(bad)
        return out
    import vex_folders
    store = _phone_store(app)
    action = str((body or {}).get("action") or "").strip().lower()
    if action in {"pin", "add"}:
        r = vex_folders.pin_folder(store, str((body or {}).get("path") or ""))
    elif action in {"unpin", "remove"}:
        r = vex_folders.unpin_folder(store)
    elif action in {"search"}:
        r = vex_folders.search(store, str((body or {}).get("query") or (body or {}).get("q") or ""))
    else:
        r = {"ok": False, "reason": "unknown action", "message": "Unknown folder action."}
    out = _folder_payload(app)
    out["ok"] = bool(r.get("ok"))
    out["message"] = r.get("message") or ""
    if r.get("hits") is not None:
        out["hits"] = r.get("hits")
    if not r.get("ok"):
        out["error"] = r.get("reason") or "refused"
    return out


def _daily_payload(app: Any | None = None) -> dict:
    import vex_daily
    return vex_daily.payload(_phone_store(app), nonce=_phone_nonce())


def _handle_daily(app: Any | None, body: dict[str, Any] | None) -> dict[str, Any]:
    bad = _require_nonce(body)
    if bad:
        out = _daily_payload(app)
        out.update(bad)
        return out
    import vex_daily
    store = _phone_store(app)
    action = str((body or {}).get("action") or "").strip().lower()
    if action in {"off", "disable"}:
        vex_daily.set_enabled(False, store)
        r = {"ok": True, "message": "Daily desk card is off."}
    elif action in {"on", "enable"}:
        vex_daily.set_enabled(True, store)
        r = {"ok": True, "message": "Daily desk card is on."}
    else:
        r = {"ok": False, "reason": "unknown action", "message": "Unknown daily-card action."}
    out = _daily_payload(app)
    out["ok"] = bool(r.get("ok"))
    out["message"] = r.get("message") or ""
    if not r.get("ok"):
        out["error"] = r.get("reason") or "refused"
    return out


def _handle_digest(app: Any | None, body: dict[str, Any] | None) -> dict[str, Any]:
    bad = _require_nonce(body)
    if bad:
        out = _digest_payload(app)
        out.update(bad)
        return out
    import vex_digest
    store = _phone_store(app)
    action = str((body or {}).get("action") or "").strip().lower()
    topic = str((body or {}).get("topic") or "")
    if action in {"pin", "add"}:
        r = vex_digest.pin_topic(store, topic)
    elif action in {"unpin", "remove"}:
        r = vex_digest.unpin_topic(store, topic)
    elif action in {"refresh", "refresh_digest"}:
        r = vex_digest.refresh(store, app, autonomous=False)
    else:
        r = {"ok": False, "reason": "unknown action", "message": "Unknown digest action."}
    out = _digest_payload(app)
    out["ok"] = bool(r.get("ok"))
    out["message"] = r.get("message") or ""
    if not r.get("ok"):
        out["error"] = r.get("reason") or "refused"
    return out

def _handle_talk_action(app: Any) -> dict[str, Any]:
    """Start or stop the 30s TALK window on the UI thread. Cheap; no audio work here."""
    def go() -> dict[str, Any]:
        import vex_voice
        if app is not None and hasattr(app, "toggle_talk"):
            app.toggle_talk()
        else:
            result = vex_voice.toggle_talk_window(app)
            if not result.get("ok") and result.get("message") and app is not None:
                show = getattr(app, "show_bubble", None)
                if callable(show):
                    show(result["message"])
        voice = vex_voice.listen_status()
        return {
            "ok": True,
            "action": "talk",
            "voice": voice,
            "status": snapshot(app) if app else {"voice": voice},
            "line": voice.get("label") or "",
        }
    if app is not None and hasattr(app, "root"):
        return call_on_ui(app, go, timeout=8.0)
    return go()


def _handle_action(app: Any, body: dict[str, Any]) -> dict[str, Any]:
    action = _action_aliases(str(body.get("action") or ""))
    if action in ("talk", "listen", "stop talk", "talk stop"):
        return _handle_talk_action(app)
    if action not in ("feed", "pet", "play", "sleep"):
        return {"ok": False, "error": "unknown action"}
    if app is None or not hasattr(app, "phone_action"):
        ok, reason = st.apply_action(getattr(app, "state", {}), action) if app else (False, "no app")
        line = ""
        try:
            line = brain.line_for_state(app.state, reason if not ok else action, getattr(app, "mind", None))
        except Exception:
            line = ""
        if app is not None:
            try:
                st.persist(app.state)
            except Exception:
                pass
        return {"ok": ok, "reason": reason, "line": line, "status": snapshot(app) if app else {}}
    return call_on_ui(app, lambda: app.phone_action(action), timeout=8.0)


def _handle_chat(app: Any, body: dict[str, Any]) -> dict[str, Any]:
    text = str(body.get("text") or "").strip()[:8000]
    if not text:
        return {"ok": False, "error": "empty message", "messages": chat_payload()["messages"]}
    try:
        import vex_desk
        vex_desk.touch_activity(_phone_store(app))
    except Exception:
        pass
    if app is not None and hasattr(app, "phone_chat"):
        result = app.phone_chat(text)
    else:
        try:
            result = cloud.converse(text, app.state, getattr(app, "mind", None))
        except Exception:
            result = {"text": brain.reply(text, app.state, allow_network=False, mind=getattr(app, "mind", None)), "source": "offline"}
    payload = chat_payload()
    payload["ok"] = True
    payload["reply"] = (result or {}).get("text") or ""
    payload["source"] = (result or {}).get("source")
    payload["status"] = snapshot(app) if app else {}
    return payload


def _handle_dream(app: Any, body: dict[str, Any]) -> dict[str, Any]:
    kind = str(body.get("kind") or "short").strip().lower()
    if kind not in ("short", "deep"):
        return {"ok": False, "error": "kind must be short or deep"}
    if app is not None and hasattr(app, "phone_dream"):
        result = app.phone_dream(kind)
    else:
        result = {"ok": False, "error": "dream runner unavailable"}
    result = result or {}
    result.setdefault("ok", True)
    result["dreams"] = dreams_payload()["dreams"]
    result["status"] = snapshot(app) if app else {}
    return result


class PhoneServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr: tuple[str, int], app: Any, token: str):
        super().__init__(addr, PhoneHandler)
        self.app = app
        self.token = token
        self.firewall_status = "unknown"


def start(app: Any, host: str | None = None, port: int | None = None) -> PhoneServer | None:
    """Bind and start the phone server in a daemon thread."""
    global _instance
    token = load_or_create_token()
    wanted = int(port or DEFAULT_PORT)
    bind_host = host if host is not None else "0.0.0.0"
    last_err = None
    server = None
    for candidate in [wanted] + [p for p in range(wanted + 1, wanted + 8) if p != wanted]:
        try:
            server = PhoneServer((bind_host, candidate), app, token)
            break
        except OSError as exc:
            last_err = exc
            server = None
    if server is None:
        try:
            app._phone_error = f"could not bind phone port: {type(last_err).__name__}"
        except Exception:
            pass
        return None
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="vex-phone")
    thread.start()
    server._thread = thread  # type: ignore[attr-defined]
    with _lock:
        _instance = server
    try:
        app.phone_server = server
    except Exception:
        pass
    return server


def stop(server: PhoneServer | None = None) -> None:
    global _instance
    target = server or _instance
    if target is None:
        return
    try:
        target.shutdown()
        target.server_close()
    except Exception:
        pass
    with _lock:
        if _instance is target:
            _instance = None


def firewall_rule_present(port: int = DEFAULT_PORT) -> bool:
    if os.name != "nt":
        return False
    try:
        import subprocess
        raw = subprocess.check_output(
            ["netsh", "advfirewall", "firewall", "show", "rule", "name=Vex Pet Phone"],
            text=True, stderr=subprocess.STDOUT, timeout=8,
        )
    except Exception:
        return False
    return "Vex Pet Phone" in raw and str(port) in raw and "Enabled:" in raw


def ensure_private_firewall(port: int = DEFAULT_PORT, timeout: float = 90.0) -> dict[str, Any]:
    """Open the phone port on the Windows Private profile only, via the elevated helper."""
    if os.name != "nt":
        return {"ok": True, "status": "skipped", "detail": "not Windows"}
    if firewall_rule_present(port):
        return {"ok": True, "status": "present", "detail": "rule already on Private"}
    script = Path(r"C:\Users\Public\gilbert_fix.ps1")
    result_path = Path(r"C:\Users\Public\vex_fw_result.txt")
    try:
        if result_path.exists():
            result_path.unlink()
    except OSError:
        pass
    ps = f"""$ErrorActionPreference = 'Continue'
$name = 'Vex Pet Phone'
$port = {int(port)}
$log = 'C:\\Users\\Public\\vex_fw_result.txt'
try {{
  netsh advfirewall firewall delete rule name=$name | Out-Null
}} catch {{}}
$out = netsh advfirewall firewall add rule name=$name dir=in action=allow protocol=TCP localport=$port profile=private enable=yes description="Vex desktop pet phone companion. Private networks only."
if ($LASTEXITCODE -eq 0 -or $out -match 'Ok') {{
  Set-Content -Path $log -Value 'OK' -Encoding ASCII
}} else {{
  Set-Content -Path $log -Value "FAIL $out" -Encoding ASCII
}}
"""
    try:
        script.write_text(ps, encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "status": "error", "detail": f"could not write helper: {type(exc).__name__}"}
    try:
        import subprocess
        cmd = (
            "Start-Process -FilePath powershell.exe -Verb RunAs -Wait "
            "-ArgumentList '-NoProfile -ExecutionPolicy Bypass -File C:\\Users\\Public\\gilbert_fix.ps1'"
        )
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-Command", cmd],
            timeout=timeout, capture_output=True, text=True,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "status": "timeout", "detail": "elevation prompt was not approved in time"}
    except Exception as exc:
        return {"ok": False, "status": "error", "detail": type(exc).__name__}
    if firewall_rule_present(port):
        return {"ok": True, "status": "added", "detail": "Private-profile rule added"}
    note = ""
    try:
        note = result_path.read_text(encoding="utf-8", errors="replace").strip()[:200]
    except OSError:
        note = ""
    if completed.returncode not in (0, None):
        return {"ok": False, "status": "denied", "detail": "elevation prompt was declined or failed"}
    return {"ok": False, "status": "denied", "detail": note or "elevation prompt was not approved"}




def phone_url_path() -> Path:
    return st.save_dir() / "phone_url.txt"


def write_phone_url(url: str) -> None:
    """Save the shareable URL (includes the pairing token) for the operator."""
    path = phone_url_path()
    path.write_text((url or "").strip() + "\n", encoding="utf-8")



def _proposals_payload(include_failed: bool = False) -> dict:
    import vex_proposals
    items = []
    for i in vex_proposals.list_proposals(include_failed=include_failed):
        items.append({
            "id": i.get("id"),
            "title": i.get("title"),
            "rationale": i.get("rationale"),
            "risk": i.get("risk"),
            "files": i.get("files") or [],
            "status": i.get("status"),
            "kind": i.get("kind") or "code",
            "needs_implementation": bool(i.get("needs_implementation")),
            "implementation_id": i.get("implementation_id") or "",
            "parent_id": i.get("parent_id") or "",
            "diff": (i.get("diff") or "")[:4000],
            "test_plan": i.get("test_plan") or "",
            "note": i.get("note") or "",
            "can_redraft": bool(vex_proposals.can_redraft(i)),
        })
    hidden = 0 if include_failed else vex_proposals.failed_count()
    pending = len(vex_proposals.pending_proposals())
    return {
        "ok": True,
        "nonce": vex_proposals.current_nonce(),
        "items": items,
        "include_failed": bool(include_failed),
        "failed_hidden": hidden,
        "pending_count": pending,
    }


def _handle_proposals(body: dict) -> dict:
    import vex_proposals
    action = str((body or {}).get("action") or "").strip().lower()
    pid = str((body or {}).get("id") or "").strip()
    nonce = str((body or {}).get("nonce") or "")
    if action == "approve":
        r = vex_proposals.handle_approve(
            pid, actor="operator", nonce=nonce, require_nonce=True,
            apply_now=True, restart=False,
        )
    elif action == "deny":
        r = vex_proposals.handle_deny(
            pid, actor="operator", nonce=nonce, require_nonce=True,
        )
    elif action in {"approve_all", "approve-all"}:
        r = vex_proposals.handle_approve_all(
            actor="operator", nonce=nonce, require_nonce=True,
            apply_now=True, restart=False,
        )
    else:
        return {"ok": False, "error": "unknown action", "message": "Unknown action."}
    out = _proposals_payload()
    out["ok"] = bool(r.get("ok"))
    out["message"] = r.get("message") or ""
    if not r.get("ok"):
        out["error"] = r.get("reason") or "refused"
        if not out["message"]:
            out["message"] = out["error"]
    out["result"] = {
        k: v for k, v in r.items()
        if k in ("ok", "reason", "message", "idea_approved",
                     "applied", "failed", "drafted", "applied_count", "failed_count", "count")
            or k == "item" or k == "code_proposal"
    }
    # Don't ship full diffs twice; payload items already include a clipped diff.
    if isinstance(out["result"].get("item"), dict):
        item = dict(out["result"]["item"])
        item["diff"] = (item.get("diff") or "")[:400]
        out["result"]["item"] = item
    if isinstance(out["result"].get("code_proposal"), dict):
        child = dict(out["result"]["code_proposal"])
        child["diff"] = (child.get("diff") or "")[:400]
        out["result"]["code_proposal"] = child
    return out


def parse_tunnel_url(line: str) -> str | None:
    """Pull a trycloudflare origin out of a cloudflared log line. No token here."""
    if not line:
        return None
    clean = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", line)
    match = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", clean, re.IGNORECASE)
    if not match:
        return None
    return match.group(0).rstrip("/").lower().replace("http://", "https://")


def cloudflared_path() -> Path | None:
    folder = Path(__file__).resolve().parent / "bin"
    for name in ("cloudflared.exe", "cloudflared"):
        path = folder / name
        if path.is_file():
            return path
    return None


def _tokenized(base: str, token: str) -> str:
    return origin_join(base) + "/?t=" + token


def origin_join(base: str) -> str:
    """Strip path/query from a base so we never double-append a token."""
    try:
        import vex_tailscale
        cleaned = vex_tailscale.origin(base)
        return cleaned or (base or "").rstrip("/")
    except Exception:
        return (base or "").rstrip("/")


def share_urls(app: Any, port: int | None = None) -> tuple[str, str, str]:
    """Return (primary_url, lan_url, status). Primary is Tailscale or the tunnel when ready."""
    token = load_or_create_token()
    if port is None:
        server = getattr(app, "phone_server", None) if app is not None else None
        port = DEFAULT_PORT
        if server is not None:
            try:
                port = int(server.server_address[1])
            except Exception:
                port = DEFAULT_PORT
    lan = public_url(token, lan_ip(), int(port))
    base = ""
    if app is not None:
        base = str(getattr(app, "tunnel_base", "") or "")
    try:
        import vex_tailscale
        shareable = vex_tailscale.is_shareable_base(base)
    except Exception:
        shareable = base.startswith("https://") and "trycloudflare.com" in base
    if shareable:
        return _tokenized(base, token), lan, "up"
    status = "connecting"
    if app is not None:
        status = str(getattr(app, "tunnel_status", "") or "connecting")
    return lan, lan, status


def _kill_pid(pid: int) -> None:
    if pid <= 0:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8,
            )
        else:
            os.kill(pid, 15)
    except Exception:
        pass


def reap_owned_cloudflared() -> None:
    """Stop leftover tunnel processes started from this app folder only."""
    exe = cloudflared_path()
    if exe is None or os.name != "nt":
        return
    needle = str(exe).replace("/", "\\").lower()
    try:
        raw = subprocess.check_output(
            [
                "powershell", "-NoProfile", "-Command",
                "Get-CimInstance Win32_Process | "
                "Where-Object { $_.ExecutablePath -and ($_.ExecutablePath.ToLower() -eq '"
                + needle.replace("'", "''")
                + "') } | Select-Object -Expand ProcessId",
            ],
            text=True, stderr=subprocess.DEVNULL, timeout=10,
        )
    except Exception:
        return
    for part in raw.split():
        if part.strip().isdigit():
            _kill_pid(int(part.strip()))


class TunnelSupervisor:
    """Run a Cloudflare quick tunnel to 127.0.0.1:<port>, hidden, with backoff."""

    def __init__(self, app: Any, port: int, token: str):
        self.app = app
        self.port = int(port)
        self.token = token
        self.proc: subprocess.Popen[str] | None = None
        self.base = ""
        self.status = "starting"
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="vex-tunnel")
        self._thread.start()

    def _set_status(self, status: str) -> None:
        self.status = status
        try:
            self.app.tunnel_status = status
        except Exception:
            pass

    def _on_url(self, base: str) -> None:
        base = (base or "").rstrip("/")
        if not base or base == self.base:
            if base:
                self._set_status("up")
            return
        self.base = base
        self._set_status("up")
        try:
            self.app.tunnel_base = base
        except Exception:
            pass
        try:
            write_phone_url(base + "/?t=" + self.token)
        except Exception:
            pass
        root = getattr(self.app, "root", None)
        if root is not None:
            try:
                root.after(0, lambda: refresh_phone_window(self.app))
            except Exception:
                pass

    def _spawn(self) -> subprocess.Popen[str] | None:
        exe = cloudflared_path()
        if exe is None:
            self._set_status("missing")
            return None
        kwargs: dict[str, Any] = {
            "args": [str(exe), "tunnel", "--url", f"http://127.0.0.1:{self.port}", "--no-autoupdate"],
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "cwd": str(exe.parent),
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = 0
            kwargs["startupinfo"] = startup
        return subprocess.Popen(**kwargs)

    def _pump(self, proc: subprocess.Popen[str]) -> None:
        stream = proc.stdout
        if stream is None:
            proc.wait()
            return
        while not self._stop.is_set():
            line = stream.readline()
            if line == "" and proc.poll() is not None:
                break
            if not line:
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
                continue
            found = parse_tunnel_url(line)
            if found:
                self._on_url(found)

    def _loop(self) -> None:
        reap_owned_cloudflared()
        delay = 1.0
        while not self._stop.is_set():
            if cloudflared_path() is None:
                self._set_status("missing")
                self._stop.wait(8)
                continue
            proc = None
            try:
                self._set_status("starting")
                proc = self._spawn()
                self.proc = proc
                if proc is None:
                    self._stop.wait(delay)
                    delay = min(delay * 2, 30)
                    continue
                self._pump(proc)
            except Exception:
                self._set_status("error")
            finally:
                if proc is not None and proc.poll() is None:
                    _kill_pid(proc.pid)
                self.proc = None
            if self._stop.is_set():
                break
            # Process died; if we already had a URL, it is stale.
            try:
                import state as _st
                rc = None if proc is None else proc.poll()
                with (_st.save_dir() / "crash.log").open("a", encoding="utf-8") as fh:
                    fh.write(
                        f"\n===== tunnel {time.strftime('%Y-%m-%dT%H:%M:%S')} =====\n"
                        f"cloudflared exited rc={rc}; retry in {int(delay)}s\n"
                    )
            except Exception:
                pass
            if self.base:
                self.base = ""
                try:
                    self.app.tunnel_base = ""
                except Exception:
                    pass
                self._set_status(f"restarting in {int(delay)}s")
            self._stop.wait(delay)
            delay = min(delay * 2, 30) if not self.base else 1.0
            # After a healthy run that later dies, start with a short delay
            # but grow if it keeps crashing before a URL appears.
            if self.status == "up":
                delay = 1.0
        self._kill()

    def _kill(self) -> None:
        proc = self.proc
        self.proc = None
        if proc is not None and proc.poll() is None:
            _kill_pid(proc.pid)
        reap_owned_cloudflared()

    def stop(self) -> None:
        self._stop.set()
        self._kill()


class AccessSupervisor:
    """Prefer a permanent Tailscale URL; fall back to a cloudflared quick tunnel."""

    POLL = 20.0
    HTTPS_RETRY = 90.0

    def __init__(self, app: Any, port: int, token: str):
        self.app = app
        self.port = int(port)
        self.token = token
        self.status = "starting"
        self.base = ""
        self.kind = ""
        self.admin_url = ""
        self._cloud = None
        self._stop = threading.Event()
        self._last_https_try = 0.0
        self._apply(vex_tailscale_refresh(self.port, try_https=False, ensure_http=False))
        self._thread = threading.Thread(target=self._loop, daemon=True, name="vex-access")
        self._thread.start()

    def _loop(self) -> None:
        # First background pass may configure HTTP serve and capture the HTTPS admin URL.
        if not self._stop.is_set():
            self._tick(try_https=True, ensure_http=True)
        while not self._stop.wait(self.POLL):
            now = time.time()
            want_https = (now - self._last_https_try) >= self.HTTPS_RETRY and self.kind != "https"
            self._tick(try_https=want_https, ensure_http=not self.kind.startswith("http"))

    def _tick(self, *, try_https: bool, ensure_http: bool) -> None:
        if try_https:
            self._last_https_try = time.time()
        info = vex_tailscale_refresh(self.port, try_https=try_https, ensure_http=ensure_http)
        self._apply(info)

    def _apply(self, info: dict[str, Any] | None) -> None:
        info = info or {}
        if info.get("admin_url"):
            self.admin_url = str(info.get("admin_url") or "")
            try:
                self.app.tailscale_https_admin = self.admin_url
            except Exception:
                pass
        base = str(info.get("base") or "")
        mode = str(info.get("mode") or "")
        if base and info.get("online"):
            self._stop_cloud()
            if base != self.base or mode != self.kind or self.status != "up":
                self._publish(base, "up", mode or "tailscale")
            return
        # Tailscale is not offering a permanent URL — use the quick tunnel.
        if self.kind in {"http", "https"} or self.base:
            self.base = ""
            self.kind = ""
            self.status = "connecting"
            try:
                self.app.tunnel_base = ""
                self.app.tunnel_kind = ""
                self.app.tunnel_status = "connecting"
            except Exception:
                pass
        if self._cloud is None:
            self._cloud = TunnelSupervisor(self.app, self.port, self.token)
        # TunnelSupervisor publishes trycloudflare bases itself.

    def _publish(self, base: str, status: str, kind: str) -> None:
        self.base = base
        self.status = status
        self.kind = kind
        try:
            self.app.tunnel_base = base
            self.app.tunnel_status = status
            self.app.tunnel_kind = kind
        except Exception:
            pass
        try:
            write_phone_url(_tokenized(base, self.token))
        except Exception:
            pass
        root = getattr(self.app, "root", None)
        if root is not None:
            try:
                root.after(0, lambda: refresh_phone_window(self.app))
            except Exception:
                pass

    def _stop_cloud(self) -> None:
        cloud = self._cloud
        self._cloud = None
        if cloud is None:
            return
        try:
            cloud.stop()
        except Exception:
            pass

    def stop(self) -> None:
        self._stop.set()
        self._stop_cloud()


def vex_tailscale_refresh(port: int, *, try_https: bool, ensure_http: bool) -> dict[str, Any]:
    try:
        import vex_tailscale
        return vex_tailscale.refresh(port, try_https=try_https, ensure_http=ensure_http)
    except Exception:
        return {"ok": False, "online": False, "base": "", "mode": ""}


def start_tunnel(app: Any, port: int) -> AccessSupervisor:
    # Reuse the existing pairing token. Never rotate it here.
    token = load_or_create_token()
    supervisor = AccessSupervisor(app, port, token)
    try:
        app.phone_tunnel = supervisor
        app.tunnel_status = supervisor.status
        if supervisor.base:
            app.tunnel_base = supervisor.base
            app.tunnel_kind = supervisor.kind
        # If Tailscale is already up, leave tunnel_base as published.
        elif not getattr(app, "tunnel_base", ""):
            app.tunnel_base = ""
    except Exception:
        pass
    return supervisor


def stop_tunnel(supervisor: TunnelSupervisor | None = None) -> None:
    if supervisor is None:
        return
    try:
        supervisor.stop()
    except Exception:
        pass


def _draw_qr(parent: Any, url: str, bg: str, muted: str) -> None:
    import tkinter as tk
    for child in parent.winfo_children():
        child.destroy()
    if not url or not url.startswith("http"):
        tk.Label(parent, text="(waiting for anywhere link…)", bg="#000000", fg=muted,
                 font=("Consolas", 7)).pack(padx=8, pady=12)
        return
    try:
        import qr as _qr
        matrix = _qr.encode_matrix(url)
        quiet = 3
        module = 4 if len(matrix) >= 37 else 5
        n = len(matrix) + 2 * quiet
        canvas = tk.Canvas(parent, width=n * module, height=n * module,
                           bg="#f4fff6", highlightthickness=0, bd=0)
        canvas.pack()
        for r, row in enumerate(matrix):
            for c, on in enumerate(row):
                if not on:
                    continue
                x, y = (c + quiet) * module, (r + quiet) * module
                canvas.create_rectangle(x, y, x + module, y + module, fill="#001408", outline="#001408")
    except Exception:
        tk.Label(parent, text="(QR unavailable — use the URL)", bg="#000000", fg=muted,
                 font=("Consolas", 7)).pack()


def _phone_hint(app: Any) -> str:
    kind = str(getattr(app, "tunnel_kind", "") or "")
    admin = str(getattr(app, "tailscale_https_admin", "") or "")
    if kind == "https":
        return (
            "Permanent Tailscale HTTPS link on your tailnet.\n"
            "In Chrome: open the URL, then menu ▸ Add to Home screen.\n"
            "This URL stays the same across restarts."
        )
    if kind == "http":
        text = (
            "Permanent Tailscale link on your tailnet (HTTP for now).\n"
            "In Chrome: open the URL, then menu ▸ Add to Home screen.\n"
            "This URL stays the same across restarts."
        )
        if admin:
            text += "\nOne click enables HTTPS: " + admin
        return text
    return (
        "Anywhere link (Cloudflare). In Chrome: open the URL,\n"
        "then menu ▸ Add to Home screen.\n"
        "This link is new each time Vex restarts — reopen Phone link for the new URL."
    )


def _phone_status_line(app: Any, status: str, fw: str) -> str:
    kind = str(getattr(app, "tunnel_kind", "") or "")
    if kind in {"https", "http"}:
        label = "TAILSCALE  " + kind
    else:
        label = "TUNNEL  " + (status or "starting")
    return f"{label}    FIREWALL  {fw}"


def refresh_phone_window(app: Any) -> None:
    win = getattr(app, "_phone_win", None)
    if win is None:
        return
    try:
        if not win.winfo_exists():
            return
    except Exception:
        return
    server = getattr(app, "phone_server", None)
    port = DEFAULT_PORT
    if server is not None:
        try:
            port = int(server.server_address[1])
        except Exception:
            port = DEFAULT_PORT
    primary, lan, status = share_urls(app, port)
    show = primary if status == "up" else ""
    qr_frame = getattr(win, "_qr_frame", None)
    entry = getattr(win, "_url_entry", None)
    lan_lbl = getattr(win, "_lan_lbl", None)
    status_lbl = getattr(win, "_status_lbl", None)
    if qr_frame is not None:
        _draw_qr(qr_frame, show, "#000000", "#147a38")
    if entry is not None:
        try:
            entry.configure(state="normal")
            entry.delete(0, "end")
            entry.insert(0, show or "waiting for anywhere link…")
            entry.configure(state="readonly")
        except Exception:
            pass
    if lan_lbl is not None:
        try:
            lan_lbl.configure(text="LAN (same Wi-Fi, may fail on a phone hotspot): " + lan)
        except Exception:
            pass
    if status_lbl is not None:
        try:
            fw = "unknown"
            server = getattr(app, "phone_server", None)
            if server is not None:
                fw = getattr(server, "firewall_status", "unknown") or "unknown"
            status_lbl.configure(text=_phone_status_line(app, status, fw))
        except Exception:
            pass
    hint_lbl = getattr(win, "_hint_lbl", None)
    if hint_lbl is not None:
        try:
            hint_lbl.configure(text=_phone_hint(app))
        except Exception:
            pass


def open_phone_window(app: Any) -> None:
    """CRT window with the pairing URL and a QR code. The token is shown here on purpose."""
    import tkinter as tk

    existing = getattr(app, "_phone_win", None)
    if existing is not None:
        try:
            if existing.winfo_exists():
                existing.lift()
                existing.attributes("-topmost", True)
                refresh_phone_window(app)
                return
        except tk.TclError:
            pass

    server = getattr(app, "phone_server", None)
    port = DEFAULT_PORT
    if server is not None:
        try:
            port = int(server.server_address[1])
        except Exception:
            port = DEFAULT_PORT
    primary, lan, status = share_urls(app, port)

    bg, fg, muted, hot = "#000000", "#33ff66", "#147a38", "#9affb5"
    win = tk.Toplevel(app.root)
    app._phone_win = win
    win.overrideredirect(True)
    win.attributes("-topmost", True)
    win.configure(bg=bg, highlightthickness=1, highlightbackground=fg)
    tk.Label(win, text="┌─ PHONE LINK ─", bg=bg, fg=fg, font=("Consolas", 9, "bold"),
             anchor="w").pack(fill="x", padx=8, pady=(8, 2))
    hint = tk.Label(
        win,
        text=_phone_hint(app),
        bg=bg, fg=muted, font=("Consolas", 7), justify="left", anchor="w",
        wraplength=320,
    )
    hint.pack(fill="x", padx=8, pady=(0, 6))
    win._hint_lbl = hint

    qr_frame = tk.Frame(win, bg=bg, highlightthickness=1, highlightbackground=fg)
    qr_frame.pack(padx=8, pady=4)
    win._qr_frame = qr_frame
    _draw_qr(qr_frame, primary if status == "up" else "", bg, muted)

    tk.Label(win, text="ANYWHERE URL", bg=bg, fg=muted, font=("Consolas", 7), anchor="w").pack(fill="x", padx=8, pady=(6, 0))
    entry = tk.Entry(win, bg="#000000", fg=hot, insertbackground=fg, relief="solid", bd=1,
                     font=("Consolas", 7), highlightthickness=1, highlightbackground=muted,
                     highlightcolor=fg)
    entry.pack(fill="x", padx=8, pady=(0, 4), ipady=3)
    entry.insert(0, primary if status == "up" else "waiting for anywhere link…")
    entry.configure(state="readonly")
    win._url_entry = entry

    lan_lbl = tk.Label(win, text="LAN (same Wi-Fi, may fail on a phone hotspot): " + lan,
                       bg=bg, fg=muted, font=("Consolas", 7), anchor="w", wraplength=320,
                       justify="left")
    lan_lbl.pack(fill="x", padx=8, pady=(0, 4))
    win._lan_lbl = lan_lbl

    fw = getattr(server, "firewall_status", "unknown") if server else "server-off"
    tun = status
    status_lbl = tk.Label(win, text=_phone_status_line(app, tun, fw), bg=bg, fg=muted,
                          font=("Consolas", 7), anchor="w", wraplength=320, justify="left")
    status_lbl.pack(fill="x", padx=8)
    win._status_lbl = status_lbl

    def close() -> None:
        win.destroy()
        app._phone_win = None

    def request_fw() -> None:
        def work() -> None:
            result = ensure_private_firewall(port)
            if server is not None:
                server.firewall_status = result.get("status") or "unknown"
            try:
                app.root.after(0, lambda: refresh_phone_window(app))
            except Exception:
                pass
        threading.Thread(target=work, daemon=True, name="vex-fw").start()

    btns = tk.Frame(win, bg=bg)
    btns.pack(fill="x", padx=8, pady=(6, 10))
    for text, cmd in (("ALLOW PORT", request_fw), ("CLOSE", close)):
        b = tk.Button(btns, text=text, command=cmd, bg=bg, fg=fg, activebackground=bg,
                      activeforeground=hot, relief="solid", bd=1, font=("Consolas", 8),
                      cursor="hand2", padx=8, pady=3)
        b.pack(side="left", padx=2)

    win.update_idletasks()
    mw, mh = max(win.winfo_reqwidth(), 300), max(win.winfo_reqheight(), 360)
    try:
        left, top, right, bottom = __import__("pet").work_area()
    except Exception:
        left, top, right, bottom = 0, 0, 1920, 1080
    if getattr(app, "menu_open", False):
        x = app.menu.winfo_x() + app.menu.winfo_width() + 6
        y = app.menu.winfo_y()
    else:
        x = app.root.winfo_x() + 210
        y = app.root.winfo_y() - 40
    x = min(max(left + 4, x), right - mw - 4)
    y = min(max(top + 4, y), bottom - mh - 4)
    win.geometry(f"{mw}x{mh}+{int(x)}+{int(y)}")

    # If the tunnel is still coming up, peek again shortly.
    if status != "up":
        def _poll(count: int = 0) -> None:
            if count > 40:
                return
            try:
                if not win.winfo_exists():
                    return
            except Exception:
                return
            refresh_phone_window(app)
            if getattr(app, "tunnel_status", "") != "up":
                win.after(500, lambda: _poll(count + 1))
        win.after(500, lambda: _poll(0))


def _local_brain_flag(app: Any | None = None) -> bool:
    try:
        import vex_ollama
        return bool(vex_ollama.is_enabled(_phone_store(app)))
    except Exception:
        return False


def _briefing_payload(app: Any | None = None) -> dict:
    """Batch 34: last morning briefing + routines for the PWA card."""
    import vex_briefing
    try:
        return vex_briefing.payload(_phone_store(app), nonce=_phone_nonce())
    except Exception:
        return {"ok": False, "error": "briefing unavailable", "nonce": _phone_nonce()}


def _handle_briefing(app: Any | None, body: dict | None) -> dict:
    bad = _require_nonce(body)
    if bad:
        out = _briefing_payload(app)
        out.update(bad)
        return out
    import vex_briefing
    import vex_routines
    store = _phone_store(app)
    action = str((body or {}).get("action") or "").strip().lower()
    rid = (body or {}).get("id")
    if action == "now":
        # Runs on the HTTP worker thread, never the Tk thread.
        vex_briefing.run_now(store)
        r = {"ok": True, "message": "Fresh briefing below."}
    elif action in {"on", "off"}:
        r = {"ok": True, "message": vex_briefing.set_enabled(store, action == "on")}
    elif action == "time":
        msg = vex_briefing.set_time(store, str((body or {}).get("time") or ""))
        r = {"ok": msg.startswith("Briefing set"), "message": msg}
    elif action == "approve_routine":
        r = vex_routines.approve(store, rid, actor="operator")
    elif action == "drop_routine":
        r = vex_routines.drop(store, rid)
    elif action in {"learning_on", "learning_off"}:
        r = {"ok": True, "message": vex_routines.set_learning(store, action == "learning_on")}
    else:
        r = {"ok": False, "message": "Unknown briefing action."}
    out = _briefing_payload(app)
    out["ok"] = bool(r.get("ok"))
    out["message"] = r.get("message") or ""
    return out


def _brain_payload(app: Any | None = None) -> dict:
    import vex_ollama
    store = _phone_store(app)
    enabled = bool(vex_ollama.is_enabled(store))
    reachable = False
    try:
        reachable = bool(vex_ollama.is_reachable())
    except Exception:
        reachable = False
    line = vex_ollama.status_line(store)
    return {
        "ok": True,
        "enabled": enabled,
        "reachable": reachable,
        "model": vex_ollama.model_name(),
        "line": line,
        "nonce": _phone_nonce(),
    }


def _handle_brain(app: Any | None, body: dict | None) -> dict:
    bad = _require_nonce(body)
    if bad:
        out = _brain_payload(app)
        out.update(bad)
        return out
    import vex_ollama
    store = _phone_store(app)
    action = str((body or {}).get("action") or "").strip().lower()
    if action in {"on", "enable"}:
        vex_ollama.set_enabled(True, store)
        r = {"ok": True, "message": vex_ollama.status_line(store)}
    elif action in {"off", "disable"}:
        vex_ollama.set_enabled(False, store)
        r = {"ok": True, "message": vex_ollama.status_line(store)}
    else:
        r = {"ok": False, "reason": "unknown action", "message": "Unknown local-brain action."}
    out = _brain_payload(app)
    out["ok"] = bool(r.get("ok"))
    out["message"] = r.get("message") or ""
    if not r.get("ok"):
        out["error"] = r.get("reason") or "refused"
    return out

