"""Local self-updater for Vex: drop a zip, verify, apply, test, rollback.

No network fetching by default. A verified zip is applied only when the
operator says "Vex, update" (or auto-apply is enabled in vex_config).
On test failure the previous tree is restored automatically.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Callable

MANIFEST_NAME = "manifest.json"
ALLOWED_SUFFIXES = {
    ".py", ".txt", ".md", ".html", ".js", ".css", ".json", ".png", ".ico",
    ".bat", ".ps1", ".vbs", ".svg", ".gif", ".webp",
}
SKIP_PARTS = {"__pycache__", ".git", "rollback", "updates"}
LOG_NAME = "update.log"
MAX_LOG_BYTES = 24_000

_APP_OVERRIDE: Path | None = None
_SAVE_OVERRIDE: Path | None = None
_LAST_RESULT: dict[str, Any] | None = None


def reset_for_tests() -> None:
    global _APP_OVERRIDE, _SAVE_OVERRIDE, _LAST_RESULT
    _APP_OVERRIDE = None
    _SAVE_OVERRIDE = None
    _LAST_RESULT = None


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
        path = Path(os.environ.get("LOCALAPPDATA") or "/tmp") / "VexUpdates"
        path.mkdir(parents=True, exist_ok=True)
        return path


def updates_dir() -> Path:
    path = _app_dir() / "updates"
    path.mkdir(parents=True, exist_ok=True)
    return path


def backup_root() -> Path:
    path = _save_dir() / "update_backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def log_path() -> Path:
    return _save_dir() / LOG_NAME


def _log(line: str) -> None:
    text = str(line or "").replace("\n", " ").strip()
    if not text:
        return
    # Never write secret-shaped tokens into the update log.
    low = text.lower()
    if any(s in low for s in ("gsk_", "sk_live", "sk_test", "rk_live", "rk_test", "password=")):
        text = "[redacted log line]"
    path = log_path()
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    try:
        prev = path.read_text(encoding="utf-8") if path.exists() else ""
        blob = prev + f"[{stamp}] {text}\n"
        if len(blob.encode("utf-8")) > MAX_LOG_BYTES:
            blob = blob[-MAX_LOG_BYTES:]
        path.write_text(blob, encoding="utf-8")
    except OSError:
        pass


def recent_log(n: int = 8) -> str:
    path = log_path()
    if not path.exists():
        return "No updates have been applied yet."
    try:
        lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    except OSError:
        return "The update log could not be read."
    return "\n".join(lines[-max(1, n):])


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_rel(name: str) -> Path | None:
    raw = (name or "").replace("\\", "/").strip()
    if not raw or raw.endswith("/"):
        return None
    if raw.startswith("/") or raw.startswith("\\\\") or (len(raw) > 1 and raw[1] == ":"):
        return None
    parts = [p for p in raw.split("/") if p and p != "."]
    if not parts or any(p == ".." or p in SKIP_PARTS for p in parts):
        return None
    rel = Path(*parts)
    suffix = rel.suffix.lower()
    if rel.name == MANIFEST_NAME:
        return rel
    if suffix not in ALLOWED_SUFFIXES:
        return None
    return rel


def _sidecar_sha256(zip_path: Path) -> str | None:
    side = Path(str(zip_path) + ".sha256")
    if not side.exists():
        side = zip_path.with_suffix(zip_path.suffix + ".sha256")
    if not side.exists():
        return None
    try:
        text = side.read_text(encoding="utf-8").strip().split()[0]
    except OSError:
        return None
    if len(text) == 64 and all(c in "0123456789abcdefABCDEF" for c in text):
        return text.lower()
    return None


def pending_zips() -> list[Path]:
    found: list[Path] = []
    folder = updates_dir()
    for path in sorted(folder.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True):
        if path.is_file():
            found.append(path)
    return found


def _read_manifest(zf: zipfile.ZipFile) -> dict[str, Any] | None:
    names = {n.replace("\\", "/") for n in zf.namelist()}
    target = MANIFEST_NAME if MANIFEST_NAME in names else None
    if target is None:
        for name in names:
            if name.endswith("/" + MANIFEST_NAME):
                target = name
                break
    if not target:
        return None
    try:
        data = json.loads(zf.read(target).decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def verify_zip(zip_path: Path, *, staging: Path | None = None) -> dict[str, Any]:
    path = Path(zip_path)
    if not path.is_file():
        return {"ok": False, "reason": "missing_zip"}
    expected = _sidecar_sha256(path)
    actual = sha256_file(path)
    if expected and expected != actual:
        return {"ok": False, "reason": "sha256_mismatch"}
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        return {"ok": False, "reason": "not_a_zip"}
    with zf:
        manifest = _read_manifest(zf)
        if not manifest:
            return {"ok": False, "reason": "missing_manifest"}
        version = str(manifest.get("version") or "").strip()
        if not version:
            return {"ok": False, "reason": "missing_version"}
        files = manifest.get("files")
        if not isinstance(files, dict) or not files:
            return {"ok": False, "reason": "missing_file_hashes"}
        dest = Path(staging) if staging is not None else (_save_dir() / "update_staging")
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True, exist_ok=True)
        extracted: list[str] = []
        for name in zf.namelist():
            rel = _safe_rel(name)
            if rel is None:
                if name.endswith("/") or name.replace("\\", "/").endswith("/" + MANIFEST_NAME) or name.replace("\\", "/").endswith(MANIFEST_NAME):
                    if rel is None and (name.replace("\\", "/").endswith(MANIFEST_NAME)):
                        # manifest is extracted separately below
                        continue
                    continue
                return {"ok": False, "reason": "unsafe_path", "path": name}
            if rel.name == MANIFEST_NAME:
                continue
            key = rel.as_posix()
            if key not in files:
                return {"ok": False, "reason": "unlisted_file", "path": key}
            data = zf.read(name)
            digest = sha256_bytes(data)
            if str(files[key]).lower() != digest:
                return {"ok": False, "reason": "file_hash_mismatch", "path": key}
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            extracted.append(key)
        missing = [k for k in files if k != MANIFEST_NAME and k not in extracted]
        if missing:
            return {"ok": False, "reason": "missing_payload", "path": missing[0]}
    return {
        "ok": True,
        "reason": "ok",
        "manifest": manifest,
        "version": version,
        "sha256": actual,
        "sidecar": bool(expected),
        "staging": dest,
        "files": extracted,
        "zip": path,
    }


def _copy_tree_files(src: Path, dest: Path) -> list[str]:
    copied: list[str] = []
    for path in src.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(src)
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        copied.append(rel.as_posix())
    return copied


def _pointer_path() -> Path:
    return backup_root() / "last.json"


def last_backup() -> dict[str, Any] | None:
    path = _pointer_path()
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _write_pointer(info: dict[str, Any]) -> None:
    _pointer_path().write_text(json.dumps(info, indent=2), encoding="utf-8")


def _backup_current(files: list[str]) -> Path:
    stamp = time.strftime("%Y%m%dT%H%M%S")
    dest = backup_root() / stamp
    dest.mkdir(parents=True, exist_ok=True)
    app = _app_dir()
    for rel in files:
        src = app / rel
        if src.is_file():
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
    return dest


def _run_tests(app_dir: Path, test_fn: Callable[[Path], dict[str, Any]] | None) -> dict[str, Any]:
    if test_fn is not None:
        result = test_fn(app_dir) or {}
        return {"ok": bool(result.get("ok")), "detail": str(result.get("detail") or "")}
    py = sys.executable
    env = dict(os.environ)
    env["PYTHONPATH"] = str(app_dir) + os.pathsep + env.get("PYTHONPATH", "")
    try:
        fast = subprocess.run(
            [py, "test_core.py", "--fast", "-q"],
            cwd=str(app_dir), env=env, capture_output=True, text=True, timeout=180,
        )
        if fast.returncode != 0:
            return {"ok": False, "detail": "test_core --fast failed"}
        selftest = subprocess.run(
            [py, "-m", "vex_selftest"],
            cwd=str(app_dir), env=env, capture_output=True, text=True, timeout=180,
        )
        if selftest.returncode != 0:
            return {"ok": False, "detail": "vex_selftest failed"}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "detail": type(exc).__name__}
    return {"ok": True, "detail": "tests passed"}


def apply_update(
    zip_path: Path | None = None,
    *,
    test_fn: Callable[[Path], dict[str, Any]] | None = None,
    run_tests: bool = True,
) -> dict[str, Any]:
    """Verify, backup, apply, test, and roll back automatically on failure."""
    global _LAST_RESULT
    zips = [Path(zip_path)] if zip_path else pending_zips()
    if not zips:
        result = {"ok": False, "reason": "no_update_zip", "message": "No update zip in the updates folder."}
        _LAST_RESULT = result
        return result
    chosen = zips[0]
    verified = verify_zip(chosen)
    if not verified.get("ok"):
        reason = verified.get("reason") or "verify_failed"
        _log(f"reject {chosen.name}: {reason}")
        result = {"ok": False, "reason": reason, "message": f"That zip did not verify ({reason})."}
        _LAST_RESULT = result
        return result
    staging = Path(verified["staging"])
    files = list(verified["files"])
    app = _app_dir()
    backup = _backup_current(files)
    _write_pointer({
        "path": str(backup),
        "files": files,
        "version": verified.get("version"),
        "zip": str(chosen),
        "at": time.time(),
    })
    try:
        _copy_tree_files(staging, app)
        if run_tests:
            tested = _run_tests(app, test_fn)
            if not tested.get("ok"):
                rollback_last(reason="tests_failed")
                msg = tested.get("detail") or "tests failed"
                _log(f"apply {chosen.name} v{verified.get('version')} failed: {msg}; rolled back")
                result = {
                    "ok": False, "reason": "tests_failed", "rolled_back": True,
                    "message": f"Tests failed after the update ({msg}). I rolled back to the previous tree.",
                }
                _LAST_RESULT = result
                return result
    except Exception as exc:
        try:
            rollback_last(reason="apply_error")
        except Exception:
            pass
        _log(f"apply error {type(exc).__name__}; rolled back")
        result = {
            "ok": False, "reason": "apply_error", "rolled_back": True,
            "message": "The update failed to apply and was rolled back.",
        }
        _LAST_RESULT = result
        return result
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    _log(f"applied {chosen.name} v{verified.get('version')} sha256={verified.get('sha256', '')[:12]}")
    result = {
        "ok": True,
        "reason": "applied",
        "version": verified.get("version"),
        "restart": True,
        "message": f"Update {verified.get('version')} applied and tests passed. I'll restart in a moment so the new code loads.",
    }
    _LAST_RESULT = result
    return result


def rollback_last(*, reason: str = "operator") -> dict[str, Any]:
    info = last_backup()
    if not info or not info.get("path"):
        return {"ok": False, "reason": "no_backup", "message": "There is no update backup to roll back to."}
    src = Path(str(info["path"]))
    if not src.is_dir():
        return {"ok": False, "reason": "missing_backup", "message": "The last update backup folder is gone."}
    app = _app_dir()
    files = list(info.get("files") or [])
    if not files:
        files = [p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file()]
    for rel in files:
        source = src / rel
        if source.is_file():
            target = app / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    _log(f"rolled back to {src.name} ({reason})")
    return {
        "ok": True,
        "reason": "rolled_back",
        "restart": True,
        "message": "Rolled back to the previous tree. I'll restart in a moment.",
    }


def status_line() -> str:
    pending = pending_zips()
    last = last_backup()
    bits = []
    if pending:
        bits.append(f"{len(pending)} zip(s) waiting in updates/")
    else:
        bits.append("no pending zip")
    if last and last.get("version"):
        bits.append(f"last applied backup is v{last.get('version')}")
    log = recent_log(1)
    if log and not log.startswith("No updates"):
        bits.append("log: " + log.splitlines()[-1])
    return "Updates: " + "; ".join(bits)


def build_zip(src_dir: Path, dest_zip: Path, *, version: str, write_sidecar: bool = True) -> Path:
    """Helper for tests and packaging: wrap a folder into a verified update zip."""
    src = Path(src_dir)
    files: dict[str, str] = {}
    payload: list[tuple[str, bytes]] = []
    for path in sorted(src.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(src).as_posix()
        if path.name == MANIFEST_NAME:
            continue
        safe = _safe_rel(rel)
        if safe is None:
            continue
        data = path.read_bytes()
        files[safe.as_posix()] = sha256_bytes(data)
        payload.append((safe.as_posix(), data))
    manifest = {
        "name": "Vex",
        "version": str(version),
        "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "files": files,
    }
    dest_zip = Path(dest_zip)
    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(MANIFEST_NAME, json.dumps(manifest, indent=2))
        for name, data in payload:
            zf.writestr(name, data)
    if write_sidecar:
        Path(str(dest_zip) + ".sha256").write_text(sha256_file(dest_zip) + "\n", encoding="utf-8")
    return dest_zip
