"""Nightly encrypted backups of the Vex app tree plus data.

Encryption is password-derived (PBKDF2-HMAC-SHA256 + AES-256-GCM), not
Windows DPAPI, so a backup can be restored on a new PC if you still have
the password. The password may be stored on this machine in the existing
DPAPI kv so nightly runs can proceed unattended; it is never written into
the backup file, the log, or chat.

Default target: the local OneDrive folder if present, else a folder in the
user profile. The last 7 archives are kept.
"""
from __future__ import annotations

import json
import os
import shutil
import struct
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

MAGIC = b"VexBak1"
SALT_LEN = 16
KDF_ITERS = 200_000
AAD = b"VexPet:backup:v1"
KEEP_DEFAULT = 7
KV_PASSWORD = "backup_password"
KV_LAST = "backup_last_at"
ARCHIVE_PREFIX = "vex-backup-"

_SAVE_OVERRIDE: Path | None = None
_APP_OVERRIDE: Path | None = None
_TARGET_OVERRIDE: Path | None = None

SKIP_DIR_NAMES = {
    "__pycache__", "update_staging", "update_backups", ".git",
    "vosk-model-small-en-us-0.15", "models",
}


def reset_for_tests() -> None:
    global _SAVE_OVERRIDE, _APP_OVERRIDE, _TARGET_OVERRIDE
    _SAVE_OVERRIDE = None
    _APP_OVERRIDE = None
    _TARGET_OVERRIDE = None


def _app_dir() -> Path:
    if _APP_OVERRIDE is not None:
        return Path(_APP_OVERRIDE)
    return Path(__file__).resolve().parent


def _save_dir() -> Path:
    if _SAVE_OVERRIDE is not None:
        path = Path(_SAVE_OVERRIDE)
        path.mkdir(parents=True, exist_ok=True)
        return path
    try:
        import state as st
        return st.save_dir()
    except Exception:
        path = Path(os.environ.get("LOCALAPPDATA") or "/tmp") / "Vex"
        path.mkdir(parents=True, exist_ok=True)
        return path


def _cfg() -> dict[str, Any]:
    try:
        import vex_config
        row = vex_config.load().get("backup") or {}
        return row if isinstance(row, dict) else {}
    except Exception:
        return {}


def keep_count() -> int:
    try:
        n = int(_cfg().get("keep") or KEEP_DEFAULT)
    except (TypeError, ValueError):
        n = KEEP_DEFAULT
    return max(1, min(n, 30))


def preferred_target() -> Path:
    if _TARGET_OVERRIDE is not None:
        path = Path(_TARGET_OVERRIDE)
        path.mkdir(parents=True, exist_ok=True)
        return path
    configured = str(_cfg().get("target") or "").strip()
    if configured:
        path = Path(os.path.expandvars(os.path.expanduser(configured)))
        path.mkdir(parents=True, exist_ok=True)
        return path
    for env_name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        raw = os.environ.get(env_name) or ""
        if raw and Path(raw).is_dir():
            path = Path(raw) / "VexBackups"
            path.mkdir(parents=True, exist_ok=True)
            return path
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    # A removable drive with an existing VexBackups folder wins over a local profile folder.
    if os.name == "nt":
        usb = _first_removable_vex_folder()
        if usb is not None:
            return usb
    path = home / "VexBackups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _first_removable_vex_folder() -> Path | None:
    try:
        import ctypes
        get_type = ctypes.windll.kernel32.GetDriveTypeW
    except Exception:
        return None
    # DRIVE_REMOVABLE = 2
    for code in range(ord("D"), ord("Z") + 1):
        letter = f"{chr(code)}:\\"
        try:
            if int(get_type(letter)) != 2:
                continue
        except Exception:
            continue
        root = Path(letter)
        if not root.exists():
            continue
        cand = root / "VexBackups"
        if cand.is_dir() or root.exists():
            cand.mkdir(parents=True, exist_ok=True)
            return cand
    return None


def _kv(store: Any | None, key: str, default: Any = None) -> Any:
    if store is None:
        return default
    try:
        val = store.get_kv(key, default)
        return default if val is None else val
    except Exception:
        return default


def _set_kv(store: Any | None, key: str, value: Any) -> None:
    if store is None:
        return
    try:
        store.set_kv(key, value)
    except Exception:
        pass


def set_password(store: Any | None, password: str) -> dict[str, Any]:
    pw = (password or "").strip()
    if len(pw) < 8:
        return {"ok": False, "message": "Choose a backup password of at least 8 characters. I will not print it."}
    _set_kv(store, KV_PASSWORD, pw)
    return {"ok": True, "message": "Backup password saved on this PC (encrypted). I will not print it. Use the same password to restore on a new PC."}


def load_password(store: Any | None) -> str:
    val = _kv(store, KV_PASSWORD, "")
    return str(val or "")


def has_password(store: Any | None) -> bool:
    return len(load_password(store)) >= 8


def derive_key(password: str, salt: bytes, iterations: int = KDF_ITERS) -> bytes:
    import hashlib
    pw = (password or "").encode("utf-8")
    return hashlib.pbkdf2_hmac("sha256", pw, salt, int(iterations), dklen=32)


def _wrap(raw_zip: bytes, password: str) -> bytes:
    import os as _os
    import vex_crypto_gcm
    salt = _os.urandom(SALT_LEN)
    key = derive_key(password, salt, KDF_ITERS)
    blob = vex_crypto_gcm.encrypt(raw_zip, key, aad=AAD)
    return MAGIC + salt + struct.pack(">I", KDF_ITERS) + blob


def _unwrap(blob: bytes, password: str) -> bytes:
    import vex_crypto_gcm
    if not blob.startswith(MAGIC) or len(blob) < len(MAGIC) + SALT_LEN + 4:
        raise vex_crypto_gcm.GcmError("not a Vex backup")
    salt = blob[len(MAGIC):len(MAGIC) + SALT_LEN]
    iterations = struct.unpack(">I", blob[len(MAGIC) + SALT_LEN:len(MAGIC) + SALT_LEN + 4])[0]
    body = blob[len(MAGIC) + SALT_LEN + 4:]
    key = derive_key(password, salt, iterations)
    return vex_crypto_gcm.decrypt(body, key, aad=AAD)


def _should_skip(path: Path, *, app: Path, data: Path, target: Path) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    try:
        if target in resolved.parents or resolved == target:
            return True
    except Exception:
        pass
    if any(part in SKIP_DIR_NAMES for part in path.parts):
        return True
    if path.suffix.lower() in {".pyc", ".pyo"}:
        return True
    return False


def _add_tree(zf: zipfile.ZipFile, root: Path, prefix: str, *, app: Path, data: Path, target: Path) -> int:
    count = 0
    if not root.exists():
        return 0
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if _should_skip(path, app=app, data=data, target=target):
            continue
        rel = path.relative_to(root).as_posix()
        zf.write(path, f"{prefix}/{rel}")
        count += 1
    return count


def backup_now(store: Any | None = None, *, password: str | None = None,
               target: Path | None = None) -> dict[str, Any]:
    pw = (password if password is not None else load_password(store) or "").strip()
    if len(pw) < 8:
        return {
            "ok": False,
            "reason": "no_password",
            "message": "Set a backup password first: Vex, set backup password. I need it to encrypt the archive so it can be restored on a new PC.",
        }
    dest_dir = Path(target) if target is not None else preferred_target()
    dest_dir.mkdir(parents=True, exist_ok=True)
    app = _app_dir()
    data = _save_dir()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    dest = dest_dir / f"{ARCHIVE_PREFIX}{stamp}.vexbak"
    tmp = dest.with_suffix(".tmp")
    count = 0
    try:
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as handle:
            zip_tmp = Path(handle.name)
        try:
            with zipfile.ZipFile(zip_tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                meta = {
                    "created": stamp,
                    "app_name": "Vex",
                    "kind": "app+data",
                }
                zf.writestr("backup.json", json.dumps(meta, indent=2))
                count += _add_tree(zf, app, "app", app=app, data=data, target=dest_dir)
                count += _add_tree(zf, data, "data", app=app, data=data, target=dest_dir)
            raw = zip_tmp.read_bytes()
        finally:
            try:
                zip_tmp.unlink()
            except OSError:
                pass
        tmp.write_bytes(_wrap(raw, pw))
        os.replace(tmp, dest)
    except Exception as exc:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        return {"ok": False, "reason": "write_failed", "message": f"Backup failed ({type(exc).__name__})."}
    _set_kv(store, KV_LAST, time.time())
    pruned = prune_old(dest_dir)
    return {
        "ok": True,
        "path": str(dest),
        "files": count,
        "pruned": pruned,
        "message": f"Backup saved ({count} files) in {dest_dir}. Kept the last {keep_count()}.",
    }


def list_backups(target: Path | None = None) -> list[Path]:
    dest_dir = Path(target) if target is not None else preferred_target()
    if not dest_dir.is_dir():
        return []
    return sorted(dest_dir.glob(ARCHIVE_PREFIX + "*.vexbak"), key=lambda p: p.stat().st_mtime, reverse=True)


def prune_old(target: Path | None = None) -> int:
    keep = keep_count()
    rows = list_backups(target)
    removed = 0
    for path in rows[keep:]:
        try:
            path.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def restore(archive: Path, dest: Path, *, password: str) -> dict[str, Any]:
    path = Path(archive)
    if not path.is_file():
        return {"ok": False, "reason": "missing", "message": "I could not find that backup file."}
    pw = (password or "").strip()
    if len(pw) < 8:
        return {"ok": False, "reason": "no_password", "message": "A backup password is required to restore."}
    try:
        raw = _unwrap(path.read_bytes(), pw)
    except Exception:
        return {"ok": False, "reason": "decrypt_failed", "message": "That password did not decrypt the backup. I will not guess it."}
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    tmp = dest / ".restore.zip"
    try:
        tmp.write_bytes(raw)
        with zipfile.ZipFile(tmp) as zf:
            for name in zf.namelist():
                rel = name.replace("\\", "/")
                if rel.endswith("/") or ".." in rel.split("/"):
                    continue
                target = dest / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                if name.endswith("/"):
                    continue
                target.write_bytes(zf.read(name))
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    return {"ok": True, "path": str(dest), "message": f"Backup restored into {dest}."}


def maybe_nightly(store: Any | None = None, *, now: float | None = None) -> dict[str, Any] | None:
    """Run at most once per local day, after the configured hour (default 03:00). Silent."""
    if not has_password(store):
        return None
    ts = time.time() if now is None else now
    local = datetime.fromtimestamp(ts)
    try:
        hour = int(_cfg().get("hour") if _cfg().get("hour") is not None else 3)
    except (TypeError, ValueError):
        hour = 3
    if local.hour < max(0, min(hour, 23)):
        return None
    last = float(_kv(store, KV_LAST, 0) or 0)
    if last:
        prev = datetime.fromtimestamp(last)
        if prev.date() == local.date():
            return None
    return backup_now(store, password=load_password(store))


def status_line(store: Any | None = None) -> str:
    dest = preferred_target()
    rows = list_backups(dest)
    pw = "password set" if has_password(store) else "no password yet"
    last = _kv(store, KV_LAST, None)
    when = ""
    if last:
        try:
            when = datetime.fromtimestamp(float(last)).strftime(" Last: %Y-%m-%d %H:%M.")
        except (TypeError, ValueError, OSError):
            when = ""
    return f"Backups: {len(rows)} in {dest} ({pw}).{when}"
