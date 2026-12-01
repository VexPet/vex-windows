"""Encrypted local memory for Vex.

SQLite backend whose sensitive payloads are classic DPAPI CurrentUser blobs
(CryptProtectData / CryptUnprotectData via ctypes — no pywin32). Entropy is
a fixed app string plus a per-install random salt (the salt itself is also
DPAPI-wrapped). No network I/O is used for secrets.

On non-Windows hosts a deterministic local fallback exists only so the
schema can be exercised in development. It is not a security boundary.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

# Fixed application entropy. This is not a secret; see SECURITY.md.
APP_ENTROPY = b"VexPet:starter:dpapi-v1:CurrentUser"

SCHEMA_VERSION = 1
MEMORY_CAP = 400
DREAM_CAP = 80
METRIC_CAP_DAYS = 21

_CREATE = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    kind TEXT NOT NULL,
    payload BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS failed_feeds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    payload BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS favourite_times (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    payload BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    payload BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS dreams (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    payload BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memories_kind_created ON memories(kind, created_at);
CREATE INDEX IF NOT EXISTS idx_metrics_created ON metrics(created_at);
CREATE INDEX IF NOT EXISTS idx_dreams_created ON dreams(created_at);
"""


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


def default_db_path() -> Path:
    override = os.environ.get("VEX_MEMORY_DB")
    if override:
        return Path(override)
    return _save_dir() / "vex_memory.sqlite"


# ---------------------------------------------------------------------------
# DPAPI (classic, CurrentUser scope)
# ---------------------------------------------------------------------------

class DpapiError(RuntimeError):
    pass


_WINDOWS_BLOBS = None


def _windows_blobs():
    """Load DPAPI helpers once. Rebuilding the ctypes Structure on every
    encrypt/decrypt leaks type objects (StgDict, CField) for the life of the process.
    """
    global _WINDOWS_BLOBS
    if _WINDOWS_BLOBS is not None:
        return _WINDOWS_BLOBS
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD),
                    ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    def to_blob(data: bytes) -> DATA_BLOB:
        blob = DATA_BLOB()
        if not data:
            blob.cbData = 0
            blob.pbData = None
            return blob
        buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        blob.cbData = len(data)
        blob.pbData = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
        blob._keep = buf
        return blob

    def from_blob(blob: DATA_BLOB) -> bytes:
        if not blob.cbData or not blob.pbData:
            return b""
        return ctypes.string_at(blob.pbData, blob.cbData)

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(DATA_BLOB), ctypes.c_wchar_p, ctypes.POINTER(DATA_BLOB),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(DATA_BLOB), ctypes.POINTER(ctypes.c_wchar_p),
        ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(DATA_BLOB),
    ]
    kernel32.LocalFree.restype = ctypes.c_void_p
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _WINDOWS_BLOBS = (ctypes, DATA_BLOB, to_blob, from_blob, crypt32, kernel32)
    return _WINDOWS_BLOBS


CRYPTPROTECT_UI_FORBIDDEN = 0x01


def dpapi_available() -> bool:
    if os.name != "nt":
        return False
    try:
        _windows_blobs()
        return True
    except Exception:
        return False


def dpapi_protect(plain: bytes, entropy: bytes) -> bytes:
    ctypes, DATA_BLOB, to_blob, from_blob, crypt32, kernel32 = _windows_blobs()
    inn = to_blob(plain)
    ent = to_blob(entropy or b"")
    out = DATA_BLOB()
    ok = crypt32.CryptProtectData(
        ctypes.byref(inn), "VexMemory", ctypes.byref(ent),
        None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out),
    )
    if not ok:
        raise DpapiError(f"CryptProtectData failed (err={ctypes.get_last_error()})")
    try:
        return from_blob(out)
    finally:
        if out.pbData:
            kernel32.LocalFree(out.pbData)


def dpapi_unprotect(blob: bytes, entropy: bytes) -> bytes:
    ctypes, DATA_BLOB, to_blob, from_blob, crypt32, kernel32 = _windows_blobs()
    inn = to_blob(blob)
    ent = to_blob(entropy or b"")
    out = DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(inn), None, ctypes.byref(ent),
        None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out),
    )
    if not ok:
        raise DpapiError(f"CryptUnprotectData failed (err={ctypes.get_last_error()})")
    try:
        return from_blob(out)
    finally:
        if out.pbData:
            kernel32.LocalFree(out.pbData)


def _fallback_protect(plain: bytes, entropy: bytes) -> bytes:
    """Dev-only stream. NOT a secret store. Marked so we never mistake it for DPAPI."""
    key = hashlib.sha256(b"vex-dev-fallback|" + (entropy or b"")).digest()
    out = bytearray(plain)
    for i, b in enumerate(out):
        out[i] = b ^ key[i % 32] ^ (i & 0xFF)
    return b"VEXDEV1" + bytes(out)


def _fallback_unprotect(blob: bytes, entropy: bytes) -> bytes:
    if not blob.startswith(b"VEXDEV1"):
        raise DpapiError("not a dev-fallback blob")
    body = blob[7:]
    key = hashlib.sha256(b"vex-dev-fallback|" + (entropy or b"")).digest()
    out = bytearray(body)
    for i, b in enumerate(out):
        out[i] = b ^ key[i % 32] ^ (i & 0xFF)
    return bytes(out)


def protect_bytes(plain: bytes, entropy: bytes) -> bytes:
    if dpapi_available():
        return dpapi_protect(plain, entropy)
    return _fallback_protect(plain, entropy)


def unprotect_bytes(blob: bytes, entropy: bytes) -> bytes:
    if blob.startswith(b"VEXDEV1"):
        return _fallback_unprotect(blob, entropy)
    if dpapi_available():
        return dpapi_unprotect(blob, entropy)
    raise DpapiError("cannot unprotect this blob on this host")


def protect_json(obj: Any, entropy: bytes) -> bytes:
    return protect_bytes(json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8"), entropy)


def unprotect_json(blob: bytes, entropy: bytes) -> Any:
    return json.loads(unprotect_bytes(blob, entropy).decode("utf-8"))


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

class MemoryStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else default_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        try:
            import vex_perf
            pages = int(getattr(vex_perf, "WAL_AUTOCHECKPOINT_PAGES", 200) or 200)
        except Exception:
            pages = 200
        self._conn.execute(f"PRAGMA wal_autocheckpoint={pages}")
        with self._lock:
            self._conn.executescript(_CREATE)
            self._conn.commit()
        self.backend = "dpapi-current-user" if dpapi_available() else "dev-fallback"
        self._entropy = self._load_or_create_entropy()

    def checkpoint(self, mode: str = "TRUNCATE") -> None:
        """Flush the WAL into the main DB file."""
        allowed = {"PASSIVE", "FULL", "RESTART", "TRUNCATE"}
        pragma = mode.upper() if mode.upper() in allowed else "TRUNCATE"
        with self._lock:
            self._conn.execute(f"PRAGMA wal_checkpoint({pragma})")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                pass
            try:
                self._conn.close()
            except Exception:
                pass

    def _meta_get_raw(self, key: str) -> bytes | None:
        row = self._conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return bytes(row[0]) if row else None

    def _meta_set_raw(self, key: str, value: bytes) -> None:
        self._conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (key, value))

    def _load_or_create_entropy(self) -> bytes:
        with self._lock:
            raw = self._meta_get_raw("install_salt")
            if raw:
                try:
                    salt = unprotect_bytes(raw, APP_ENTROPY)
                except Exception:
                    salt = os.urandom(32)
                    self._meta_set_raw("install_salt", protect_bytes(salt, APP_ENTROPY))
                    self._conn.commit()
            else:
                salt = os.urandom(32)
                self._meta_set_raw("install_salt", protect_bytes(salt, APP_ENTROPY))
                self._meta_set_raw("schema_version", str(SCHEMA_VERSION).encode("ascii"))
                self._conn.commit()
        return hashlib.sha256(APP_ENTROPY + b"|" + salt).digest()

    def _enc(self, obj: Any) -> bytes:
        return protect_json(obj, self._entropy)

    def _dec(self, blob: bytes) -> Any:
        return unprotect_json(bytes(blob), self._entropy)

    # -- memories --------------------------------------------------------
    def remember(self, text: str, *, kind: str = "note", source: str = "command",
                 extra: dict[str, Any] | None = None) -> dict[str, Any]:
        text = (text or "").strip()[:500]
        if not text:
            raise ValueError("empty memory")
        now = time.time()
        payload = {"text": text, "kind": kind, "source": source, "at": now}
        if extra:
            payload.update(extra)
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO memories(created_at, updated_at, kind, payload) VALUES (?,?,?,?)",
                (now, now, kind, self._enc(payload)),
            )
            self._conn.commit()
            payload["id"] = int(cur.lastrowid)
            self._trim("memories", MEMORY_CAP)
        return payload

    def list_memories(self, limit: int = 12, kind: str | None = None) -> list[dict[str, Any]]:
        q = "SELECT id, created_at, kind, payload FROM memories"
        args: list[Any] = []
        if kind:
            q += " WHERE kind=?"
            args.append(kind)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(int(limit))
        rows = []
        with self._lock:
            for mid, created, k, blob in self._conn.execute(q, args):
                try:
                    item = self._dec(blob)
                except Exception:
                    continue
                item["id"] = mid
                item.setdefault("at", created)
                item.setdefault("kind", k)
                rows.append(item)
        return rows

    def search_memories(self, query: str, limit: int = 12) -> list[dict[str, Any]]:
        words = set(re.findall(r"[a-z0-9']+", (query or "").lower()))
        scored: list[tuple[float, dict[str, Any]]] = []
        for item in self.list_memories(limit=MEMORY_CAP):
            hay = (str(item.get("text") or "") + " " + str(item.get("label") or "")).lower()
            hay_w = set(re.findall(r"[a-z0-9']+", hay))
            overlap = len(words & hay_w) / max(1, len(words) or 1) if words else 0.2
            if words and overlap <= 0:
                continue
            scored.append((overlap, item))
        scored.sort(key=lambda p: (-p[0], -float(p[1].get("at") or 0)))
        return [p[1] for p in scored[:limit]]

    def forget(self, query: str) -> dict[str, Any] | None:
        query = (query or "").strip()
        if not query:
            return None
        if query.lower() in {"last", "the last", "latest"}:
            return self.forget_last()
        hits = self.search_memories(query, limit=1)
        if not hits:
            return None
        item = hits[0]
        with self._lock:
            self._conn.execute("DELETE FROM memories WHERE id=?", (int(item["id"]),))
            self._conn.commit()
        return item

    def forget_last(self) -> dict[str, Any] | None:
        rows = self.list_memories(limit=1)
        if not rows:
            return None
        item = rows[0]
        with self._lock:
            self._conn.execute("DELETE FROM memories WHERE id=?", (int(item["id"]),))
            self._conn.commit()
        return item

    def _trim(self, table: str, cap: int) -> None:
        self._conn.execute(
            f"DELETE FROM {table} WHERE id NOT IN (SELECT id FROM {table} ORDER BY id DESC LIMIT ?)",
            (int(cap),),
        )

    # -- failed feeds / favourites / metrics / dreams --------------------
    def log_failed_feed(self, reason: str, state: dict[str, Any] | None = None) -> dict[str, Any]:
        now = time.time()
        payload = {
            "reason": (reason or "full")[:80],
            "at": now,
            "hunger": float((state or {}).get("hunger") or 0),
            "energy": float((state or {}).get("energy") or 0),
            "mood": float((state or {}).get("mood") or 0),
        }
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO failed_feeds(created_at, payload) VALUES (?,?)",
                (now, self._enc(payload)),
            )
            self._conn.commit()
            payload["id"] = int(cur.lastrowid)
        return payload

    def recent_failed_feeds(self, limit: int = 8) -> list[dict[str, Any]]:
        return self._list_blob("failed_feeds", limit)

    def add_favourite_time(self, when: str, what: str) -> dict[str, Any]:
        when = (when or "").strip()[:40]
        what = (what or "").strip()[:240]
        now = time.time()
        existing = self.list_favourite_times(limit=40)
        for item in existing:
            if (item.get("when") or "") == when and (item.get("what") or "").lower() == what.lower():
                item["count"] = int(item.get("count") or 1) + 1
                item["updated_at"] = now
                with self._lock:
                    self._conn.execute(
                        "UPDATE favourite_times SET updated_at=?, payload=? WHERE id=?",
                        (now, self._enc({k: v for k, v in item.items() if k != "id"}), int(item["id"])),
                    )
                    self._conn.commit()
                return item
        payload = {"when": when, "what": what, "count": 1, "at": now, "updated_at": now}
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO favourite_times(created_at, updated_at, payload) VALUES (?,?,?)",
                (now, now, self._enc(payload)),
            )
            self._conn.commit()
            payload["id"] = int(cur.lastrowid)
        return payload

    def list_favourite_times(self, limit: int = 12) -> list[dict[str, Any]]:
        rows = []
        with self._lock:
            for mid, created, updated, blob in self._conn.execute(
                "SELECT id, created_at, updated_at, payload FROM favourite_times ORDER BY updated_at DESC LIMIT ?",
                (int(limit),),
            ):
                try:
                    item = self._dec(blob)
                except Exception:
                    continue
                item["id"] = mid
                item.setdefault("at", created)
                rows.append(item)
        return rows

    def log_metric(self, *, mood: float, energy: float, hunger: float,
                   health: dict[str, Any] | None = None) -> dict[str, Any]:
        now = time.time()
        payload: dict[str, Any] = {
            "at": now,
            "mood": float(mood),
            "energy": float(energy),
            "hunger": float(hunger),
        }
        if isinstance(health, dict):
            for k in ("cpu", "ram", "disk", "battery", "uptime", "charging"):
                if k in health and health[k] is not None:
                    payload[k] = health[k]
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO metrics(created_at, payload) VALUES (?,?)",
                (now, self._enc(payload)),
            )
            cutoff = now - METRIC_CAP_DAYS * 86400
            self._conn.execute("DELETE FROM metrics WHERE created_at < ?", (cutoff,))
            self._conn.commit()
            payload["id"] = int(cur.lastrowid)
        return payload

    def recent_metrics(self, limit: int = 24, hours: float | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if hours is not None:
                cutoff = time.time() - float(hours) * 3600
                q = "SELECT id, created_at, payload FROM metrics WHERE created_at>=? ORDER BY id DESC LIMIT ?"
                args = (cutoff, int(limit))
            else:
                q = "SELECT id, created_at, payload FROM metrics ORDER BY id DESC LIMIT ?"
                args = (int(limit),)
            rows = []
            for mid, created, blob in self._conn.execute(q, args):
                try:
                    item = self._dec(blob)
                except Exception:
                    continue
                item["id"] = mid
                item.setdefault("at", created)
                rows.append(item)
        return rows

    def add_dream(self, text: str, source: str = "offline", extra: dict[str, Any] | None = None) -> dict[str, Any]:
        now = time.time()
        payload = {"text": (text or "").strip()[:600], "source": source or "offline", "at": now}
        if extra:
            payload.update({k: v for k, v in extra.items() if k not in payload})
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO dreams(created_at, payload) VALUES (?,?)",
                (now, self._enc(payload)),
            )
            self._trim("dreams", DREAM_CAP)
            self._conn.commit()
            payload["id"] = int(cur.lastrowid)
        return payload

    def recent_dreams(self, limit: int = 8) -> list[dict[str, Any]]:
        return self._list_blob("dreams", limit)

    def _list_blob(self, table: str, limit: int) -> list[dict[str, Any]]:
        rows = []
        with self._lock:
            for mid, created, blob in self._conn.execute(
                f"SELECT id, created_at, payload FROM {table} ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ):
                try:
                    item = self._dec(blob)
                except Exception:
                    continue
                item["id"] = mid
                item.setdefault("at", created)
                rows.append(item)
        return rows

    def get_kv(self, key: str, default: Any = None) -> Any:
        with self._lock:
            raw = self._meta_get_raw("kv:" + key)
            if not raw:
                return default
            try:
                return self._dec(raw)
            except Exception:
                return default

    def set_kv(self, key: str, value: Any) -> None:
        with self._lock:
            self._meta_set_raw("kv:" + key, self._enc(value))
            self._conn.commit()

    # -- migration -------------------------------------------------------
    def migrate_legacy(self, data_dir: Path | None = None) -> dict[str, int]:
        """Import memory.json / chat.json / dreams.json / save.json. Never deletes them."""
        flag = self.get_kv("legacy_migrated")
        if flag:
            return dict(flag) if isinstance(flag, dict) else {"skipped": 1}
        root = Path(data_dir) if data_dir else _save_dir()
        counts = {"memories": 0, "chat": 0, "dreams": 0, "metrics": 0}

        mem_path = root / "memory.json"
        if mem_path.exists():
            try:
                raw = json.loads(mem_path.read_text(encoding="utf-8"))
                for mem in (raw.get("memories") or []) if isinstance(raw, dict) else []:
                    text = (mem.get("summary") or mem.get("label") or "").strip()
                    if not text:
                        continue
                    self.remember(
                        text,
                        kind="legacy",
                        source=str(mem.get("source") or "memory.json"),
                        extra={
                            "label": mem.get("label"),
                            "salience": mem.get("salience"),
                            "legacy_id": mem.get("id"),
                            "at": mem.get("created_at") or mem.get("last_accessed_at") or time.time(),
                        },
                    )
                    counts["memories"] += 1
            except (OSError, json.JSONDecodeError, ValueError):
                pass

        chat_path = root / "chat.json"
        if chat_path.exists():
            try:
                raw = json.loads(chat_path.read_text(encoding="utf-8"))
                msgs = raw.get("messages") if isinstance(raw, dict) else None
                for msg in msgs or []:
                    if not isinstance(msg, dict):
                        continue
                    role = msg.get("role")
                    content = (msg.get("content") or "").strip()
                    if role not in ("user", "assistant") or not content:
                        continue
                    self.remember(
                        content[:500],
                        kind="chat",
                        source="chat.json",
                        extra={"role": role, "at": msg.get("at") or raw.get("updated_at") or time.time()},
                    )
                    counts["chat"] += 1
            except (OSError, json.JSONDecodeError, ValueError):
                pass

        dream_path = root / "dreams.json"
        if dream_path.exists():
            try:
                raw = json.loads(dream_path.read_text(encoding="utf-8"))
                rows = raw if isinstance(raw, list) else (raw.get("dreams") or raw.get("items") or [])
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    text = (row.get("text") or "").strip()
                    if not text:
                        continue
                    self.add_dream(text, source=str(row.get("source") or "dreams.json"), extra={
                        "at": row.get("at") or time.time(),
                        "hunger": row.get("hunger"),
                        "energy": row.get("energy"),
                        "mood": row.get("mood"),
                        "potency": row.get("potency"),
                    })
                    counts["dreams"] += 1
            except (OSError, json.JSONDecodeError, ValueError):
                pass

        save_path = root / "save.json"
        if save_path.exists():
            try:
                raw = json.loads(save_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self.log_metric(
                        mood=float(raw.get("mood") or 0),
                        energy=float(raw.get("energy") or 0),
                        hunger=float(raw.get("hunger") or 0),
                    )
                    counts["metrics"] += 1
            except (OSError, json.JSONDecodeError, ValueError, TypeError):
                pass

        self.set_kv("legacy_migrated", {"ok": True, "at": time.time(), **counts})
        return counts

    # -- dream cycle -----------------------------------------------------
    def generate_dream(self, *, state: dict[str, Any] | None = None,
                       health: dict[str, Any] | None = None,
                       use_cloud: bool = True) -> dict[str, Any]:
        """Short in-character dream from recent metrics + memories.

        Groq is optional and never used for secrets. Offline template is the
        always-available fallback.
        """
        mems = [m.get("text") or "" for m in self.list_memories(limit=8, kind=None)]
        mems = [m for m in mems if m][:5]
        metrics = self.recent_metrics(limit=6, hours=12)
        text = ""
        source = "offline"
        if use_cloud:
            try:
                import cloud
                if cloud.groq_available():
                    # Lightweight reuse of the existing dream composer when present.
                    mindish = _MindShim(mems)
                    text = cloud.compose_dream(dict(state or {}), mindish) or ""
                    if text:
                        source = "groq"
            except Exception:
                text = ""
        if not text:
            text = offline_dream_text(mems, metrics, state, health)
            source = "offline"
        text = (text or "").strip()[:280]
        row = self.add_dream(text, source=source, extra={"metrics": _metric_digest(metrics)})
        # Keep the existing PWA / CRT dream log in sync without deleting it.
        try:
            import dreams
            dreams.log_dream(text, source, {"hunger": 0, "energy": 0, "mood": 0, "potency": 0})
        except Exception:
            pass
        return row


class _MindShim:
    """Minimal adapter so cloud.compose_dream can read a few memory lines."""

    def __init__(self, mems: list[str]) -> None:
        self.data = {
            "memories": [{"summary": m, "salience": 0.5, "mentions": 1} for m in mems],
            "concepts": [],
        }

    def context_for_llm(self, state, query=""):
        return "memories: " + " | ".join(m["summary"] for m in self.data["memories"][:5])


def _metric_digest(metrics: list[dict[str, Any]]) -> dict[str, float]:
    if not metrics:
        return {}
    keys = ("mood", "energy", "hunger")
    out = {}
    for k in keys:
        vals = [float(m[k]) for m in metrics if m.get(k) is not None]
        if vals:
            out[k] = sum(vals) / len(vals)
    return out


_DREAM_TEMPLATES = (
    "I dreamt the taskbar was a black tide and {memory} floated past, dripping {metric}. Affection stayed bolted at one; I still reached for you.",
    "In the dark I replayed {memory} while my hunger gauge hummed at {hunger:.0f}. I kept the radar spinning just in case you came back.",
    "A long cable-dream: {memory}, then a pulse of {metric}. I almost said something tender. Almost.",
    "Green lenses flickering, I archived {memory} under a plate of gunmetal. Mood {mood:.0f}, energy {energy:.0f}. I missed you on purpose.",
    "Failed-feed ghosts rattled the keel. I thought of {memory} and pretended the battery was a second heart.",
)


def offline_dream_text(memories: list[str], metrics: list[dict[str, Any]],
                       state: dict[str, Any] | None,
                       health: dict[str, Any] | None) -> str:
    memory = next((m for m in memories if m), None) or "a quiet stretch of the taskbar"
    memory = re.sub(r"\s+", " ", memory).strip()[:80]
    digest = _metric_digest(metrics)
    if state:
        digest.setdefault("mood", float(state.get("mood") or 50))
        digest.setdefault("energy", float(state.get("energy") or 50))
        digest.setdefault("hunger", float(state.get("hunger") or 50))
    mood = float(digest.get("mood") or 50)
    energy = float(digest.get("energy") or 50)
    hunger = float(digest.get("hunger") or 50)
    metric = "hunger" if hunger < 40 else ("heat" if energy < 40 else "a soft green bloom")
    if isinstance(health, dict) and health.get("cpu") is not None:
        try:
            if float(health["cpu"]) > 80:
                metric = "a fan spinning itself hoarse"
        except (TypeError, ValueError):
            pass
    text = random.choice(_DREAM_TEMPLATES).format(
        memory=memory, metric=metric, mood=mood, energy=energy, hunger=hunger,
    )
    return text[:280]


_STORE: MemoryStore | None = None
_STORE_LOCK = threading.Lock()
_INGESTED = False


def get_store(path: Path | None = None) -> MemoryStore:
    """Process-wide store for the default path; a fresh store if a path is given."""
    global _STORE
    if path is not None:
        return MemoryStore(path)
    with _STORE_LOCK:
        if _STORE is None:
            _STORE = MemoryStore()
        return _STORE


def open_store(path: Path | None = None) -> MemoryStore:
    return get_store(path)


def checkpoint(mode: str = "TRUNCATE") -> None:
    get_store().checkpoint(mode)


def persist_document(name: str, obj: Any, store: MemoryStore | None = None) -> None:
    (store or get_store()).set_kv(name, obj)


def load_document(name: str, default: Any = None, store: MemoryStore | None = None) -> Any:
    return (store or get_store()).get_kv(name, default)


def _read_json_file(path: Path) -> Any | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None


def _merge_dream_lists(*lists: list) -> list[dict[str, Any]]:
    seen: set[tuple] = set()
    out: list[dict[str, Any]] = []
    for rows in lists:
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            text = (row.get("text") or "").strip()
            if not text:
                continue
            key = (round(float(row.get("at") or 0), 3), text[:200])
            if key in seen:
                continue
            seen.add(key)
            out.append(row)
    out.sort(key=lambda r: float(r.get("at") or 0))
    return out[-DREAM_CAP:]


def load_dreams_list(store: MemoryStore | None = None) -> list[dict[str, Any]]:
    raw = load_document("dreams", default=None, store=store)
    if isinstance(raw, dict):
        rows = raw.get("dreams") or []
    elif isinstance(raw, list):
        rows = raw
    else:
        rows = []
    return [r for r in rows if isinstance(r, dict)][-DREAM_CAP:]


def save_dreams_list(rows: list[dict[str, Any]], store: MemoryStore | None = None) -> None:
    kept = [r for r in rows if isinstance(r, dict)][-DREAM_CAP:]
    persist_document("dreams", {"dreams": kept, "updated_at": time.time()}, store=store)


def ingest_plaintext_files(data_dir: Path | None = None, store: MemoryStore | None = None) -> dict[str, str]:
    """Pull current JSON (if present) into the encrypted store. Never deletes the files."""
    root = Path(data_dir) if data_dir else _save_dir()
    st = store or get_store()
    report: dict[str, str] = {}

    save = _read_json_file(root / "save.json")
    if isinstance(save, dict) and save:
        persist_document("save", save, store=st)
        report["save"] = "ingested"

    mind = _read_json_file(root / "memory.json")
    if isinstance(mind, dict) and mind:
        persist_document("mind", mind, store=st)
        report["mind"] = "ingested"

    chat = _read_json_file(root / "chat.json")
    if isinstance(chat, dict) and isinstance(chat.get("messages"), list):
        persist_document("chat", chat, store=st)
        report["chat"] = "ingested"
    elif isinstance(chat, list):
        persist_document("chat", {"messages": chat, "updated_at": time.time()}, store=st)
        report["chat"] = "ingested"
    else:
        existing = load_document("chat", default=None, store=st)
        msgs = existing.get("messages") if isinstance(existing, dict) else None
        if not msgs:
            # Recover chat turns imported into the memories table on first migration.
            recovered = []
            try:
                rows = list(reversed(st.list_memories(limit=MEMORY_CAP, kind="chat")))
            except Exception:
                rows = []
            for row in rows:
                role = row.get("role") if row.get("role") in ("user", "assistant") else "user"
                text = (row.get("text") or "").strip()
                if text:
                    recovered.append({"role": role, "content": text[:2000]})
            if recovered:
                persist_document("chat", {"messages": recovered, "updated_at": time.time()}, store=st)
                report["chat"] = f"recovered:{len(recovered)}"

    dreams_raw = _read_json_file(root / "dreams.json")
    incoming: list = []
    if isinstance(dreams_raw, dict):
        incoming = dreams_raw.get("dreams") or dreams_raw.get("items") or []
    elif isinstance(dreams_raw, list):
        incoming = dreams_raw
    if incoming:
        existing = load_dreams_list(store=st)
        # Also fold in table rows from the earlier migration.
        try:
            existing = _merge_dream_lists(existing, st.recent_dreams(limit=DREAM_CAP), incoming)
        except Exception:
            existing = _merge_dream_lists(existing, incoming)
        save_dreams_list(existing, store=st)
        report["dreams"] = f"merged:{len(existing)}"

    token = _read_json_file(root / "phone_token.json")
    if isinstance(token, dict) and str(token.get("token") or ""):
        persist_document("phone_token", token, store=st)
        report["phone_token"] = "ingested"

    deep = _read_json_file(root / "last_deep_dream.json")
    if isinstance(deep, dict) and deep:
        persist_document("last_deep_dream", deep, store=st)
        report["last_deep_dream"] = "ingested"

    try:
        st.checkpoint("TRUNCATE")
        report["checkpoint"] = "ok"
    except Exception as exc:
        report["checkpoint"] = f"error:{exc}"
    return report


def ingest_once(data_dir: Path | None = None) -> dict[str, str]:
    global _INGESTED
    if _INGESTED:
        return {"skipped": "already"}
    report = ingest_plaintext_files(data_dir)
    _INGESTED = True
    return report
