"""Pinned local folder search. Offline, size-capped, forage-style safety.

The operator pins one folder. Search walks only that tree, skips credential
and secret paths, and never leaves the pin (including via symlinks).
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

KV_PIN = "pinned_folder"
MAX_PINS = 1
MAX_FILE_BYTES = 384_000
MAX_TOTAL_BYTES = 2_000_000
MAX_FILES = 200
MAX_HITS = 8
MAX_QUERY = 80
READ_CHUNK = 64_000

ALLOWED_SUFFIXES = {
    ".md", ".txt", ".py", ".rst", ".csv", ".toml", ".ini", ".json",
    ".yaml", ".yml", ".html", ".css", ".ts", ".js", ".xml", ".log",
    ".cfg", ".conf", ".markdown",
}
# .env, .pem, .key etc. are intentionally absent.
DENIED_SUFFIXES = {
    ".env", ".pem", ".key", ".p12", ".pfx", ".kdbx", ".asc", ".gpg",
    ".p8", ".ppk", ".jks", ".keystore", ".sqlite", ".db", ".exe",
    ".dll", ".bin", ".token",
}
DENIED_NAMES = {
    ".env", "credentials.json", "credentials.yml", "credentials.yaml",
    "secrets.json", "secrets.yml", "id_rsa", "id_dsa", "id_ecdsa",
    "id_ed25519", "authorized_keys", "known_hosts", "masterkey",
    "wallet.dat", "phone_token.json", "phone_url.txt", "vex_memory.sqlite",
}
DENIED_PARTS = {
    ".ssh", ".gnupg", ".aws", ".azure", ".gcloud", ".kube",
    "node_modules", "__pycache__", ".git", ".svn", ".hg", ".venv",
    "venv", "credentials", "secrets", "private", "password",
    "passwords", "password-store", "keys", "keyrings", "wallets",
    "appdata", "application data",
}
DENIED_ROOTS = {
    "windows", "system32", "syswow64", "program files", "program files (x86)",
    "programdata", "recycler", "$recycle.bin", "recovery", "boot",
    "system volume information",
}

# Test-only extra roots (temp dirs on Linux CI / unit tests).
_TEST_ROOTS: list[Path] = []


def allow_test_root(path: str | Path) -> Path:
    resolved = Path(path).resolve()
    _TEST_ROOTS.append(resolved)
    return resolved


def _sanitize_query(q: str) -> str:
    text = " ".join((q or "").split())
    return text[:MAX_QUERY]


def _norm(p: Path) -> Path:
    return p.expanduser().resolve()


def _home() -> Path:
    return Path.home().resolve()


def _parts_lower(path: Path) -> list[str]:
    return [p.lower() for p in path.parts]


def _denied_reason(path: Path, *, as_pin: bool, root: Path | None = None) -> str:
    """Flag secret/system path components. If root is set, only inspect
    parts *inside* that root so a Windows test dir under AppData/Temp is
    still pin-able; production pins under home still reject AppData/.ssh.
    """
    name = path.name.lower()
    if root is not None:
        try:
            rel = path.resolve().relative_to(Path(root).resolve())
            parts = [p.lower() for p in rel.parts]
        except Exception:
            parts = _parts_lower(path)
    else:
        parts = _parts_lower(path)
    if name in DENIED_NAMES or name.startswith(".env"):
        return "credential or secret file skipped"
    suffix = path.suffix.lower()
    if suffix in DENIED_SUFFIXES:
        return "credential or secret file skipped"
    for part in parts:
        if part in DENIED_PARTS or part in DENIED_ROOTS:
            return "private or system path not allowed"
        if any(tok in part for tok in ("secret", "credential", "password", "keystore")):
            # Allow a project *named* something else that only mentions these as a file later
            if part in DENIED_PARTS or part in DENIED_ROOTS:
                return "private or system path not allowed"
            if part.endswith(".env") or part in {"secrets", "credentials", "passwords", "keys"}:
                return "private or system path not allowed"
    # root-level system dirs (Windows + Unix)
    if len(parts) >= 2 and parts[1] in DENIED_ROOTS:
        return "system path not allowed"
    if name in {".ssh", ".gnupg", ".aws"}:
        return "private or system path not allowed"
    return ""


def _under(child: Path, root: Path) -> bool:
    try:
        child.relative_to(root)
        return True
    except ValueError:
        return False


def _allowed_anchor(path: Path) -> bool:
    if _under(path, _home()):
        return True
    for root in _TEST_ROOTS:
        if _under(path, root):
            return True
    return False


def validate_pin(path: str) -> dict[str, Any]:
    raw = (path or "").strip().strip('"').strip("'")
    if not raw:
        return {"ok": False, "reason": "empty path", "message": "Give me a folder path to pin."}
    try:
        target = _norm(Path(raw))
    except Exception:
        return {"ok": False, "reason": "bad path", "message": "I couldn't resolve that path."}
    if not target.exists() or not target.is_dir():
        return {"ok": False, "reason": "not a folder", "message": "That path is not a folder I can see."}
    if not _allowed_anchor(target):
        return {"ok": False, "reason": "outside home",
                "message": "I only pin folders under your home directory."}
    # Prefer an explicit test root over home so Windows %TEMP% under
    # AppData/Local/Temp can be pinned in tests; production pins still
    # use home and therefore still reject AppData/.ssh.
    anchor = next((r for r in _TEST_ROOTS if _under(target, r)), None)
    if anchor is None and _under(target, _home()):
        anchor = _home()
    reason = _denied_reason(target, as_pin=True, root=anchor)
    if reason:
        return {"ok": False, "reason": reason, "message": "I won't pin a private, system, or secrets folder."}
    return {"ok": True, "path": str(target)}


def pin_folder(store: Any, path: str) -> dict[str, Any]:
    verdict = validate_pin(path)
    if not verdict.get("ok"):
        return verdict
    store.set_kv(KV_PIN, verdict["path"])
    return {
        "ok": True,
        "path": verdict["path"],
        "message": f"Pinned folder: {verdict['path']}. Say “Vex, search folder …” when you want a look.",
    }


def unpin_folder(store: Any) -> dict[str, Any]:
    prev = current_pin(store)
    store.set_kv(KV_PIN, "")
    if not prev:
        return {"ok": True, "message": "No folder was pinned."}
    return {"ok": True, "message": "Folder unpinned."}


def current_pin(store: Any | None) -> str:
    if store is None:
        return ""
    try:
        val = store.get_kv(KV_PIN, "") or ""
    except Exception:
        return ""
    return str(val).strip()


def _skip_file(path: Path, root: Path) -> str:
    try:
        resolved = path.resolve()
    except Exception:
        return "unreadable"
    if not _under(resolved, root):
        return "escaped pin"
    reason = _denied_reason(resolved, as_pin=False, root=root)
    if reason:
        return reason
    if resolved.suffix.lower() not in ALLOWED_SUFFIXES:
        return "type skipped"
    return ""


def _iter_files(root: Path):
    # os.walk so we can prune denied directories early.
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        # prune
        keep = []
        for name in list(dirnames):
            child = current / name
            if _denied_reason(child, as_pin=False, root=root) or name.lower() in DENIED_PARTS:
                continue
            try:
                if child.is_symlink():
                    continue
            except Exception:
                continue
            keep.append(name)
        dirnames[:] = keep
        for name in filenames:
            yield current / name


def search(store: Any, query: str) -> dict[str, Any]:
    q = _sanitize_query(query)
    if not q:
        return {"ok": False, "reason": "empty query", "message": "Tell me what to search for.", "hits": []}
    pin = current_pin(store)
    if not pin:
        return {"ok": False, "reason": "no pin",
                "message": "Pin a folder first with “Vex, pin folder <path>”.", "hits": []}
    verdict = validate_pin(pin)
    if not verdict.get("ok"):
        return {"ok": False, "reason": verdict.get("reason") or "bad pin",
                "message": "The pinned folder is no longer safe to search. Unpin it?",
                "hits": []}
    root = Path(verdict["path"])
    needle = q.lower()
    hits: list[dict[str, Any]] = []
    scanned = 0
    total = 0
    for path in _iter_files(root):
        if len(hits) >= MAX_HITS or scanned >= MAX_FILES or total >= MAX_TOTAL_BYTES:
            break
        why = _skip_file(path, root)
        if why:
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size <= 0:
            continue
        cap = min(int(size), MAX_FILE_BYTES)
        if total + cap > MAX_TOTAL_BYTES:
            cap = max(0, MAX_TOTAL_BYTES - total)
        if cap <= 0:
            break
        scanned += 1
        total += cap
        rel = str(path.relative_to(root)).replace("\\", "/")
        name_hit = needle in rel.lower()
        snippet = ""
        try:
            raw = path.read_bytes()[:cap]
        except Exception:
            continue
        # skip obvious binary
        if b"\x00" in raw[:1024]:
            continue
        text = raw.decode("utf-8", errors="replace")
        low = text.lower()
        idx = low.find(needle)
        if idx >= 0:
            start = max(0, idx - 60)
            snippet = " ".join(text[start:idx + len(q) + 80].split())
        elif name_hit:
            snippet = "(filename match)"
        else:
            continue
        hits.append({"path": rel, "snippet": snippet[:240]})
    if not hits:
        return {
            "ok": True,
            "hits": [],
            "path": str(root),
            "scanned": scanned,
            "message": f"No matches for “{q}” in {root}.",
        }
    lines = [f"{h['path']}: {h['snippet']}" for h in hits]
    return {
        "ok": True,
        "hits": hits,
        "path": str(root),
        "scanned": scanned,
        "message": "Matches:\n" + "\n".join(lines),
    }


def payload(store: Any | None, *, nonce: str = "") -> dict[str, Any]:
    pin = current_pin(store)
    return {"ok": True, "path": pin, "nonce": nonce, "max": MAX_PINS}
