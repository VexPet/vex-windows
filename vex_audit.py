"""Append-only, hash-chained security audit log.

Records exports, permission changes, key rotations, decrypt failures,
proposal decisions, hunts, and ACL work. Payloads never include tokens or keys.
Stored as DPAPI-protected lines plus a plaintext hash chain for tamper evidence.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

KINDS = {
    "export", "permission", "key_rotation", "decrypt_failure",
    "acl", "proposal", "hunt", "token_rotation", "config", "diagnostics",
    "watchman",
}


def _save_dir() -> Path:
    try:
        import state as st
        return st.save_dir()
    except Exception:
        import vex_config
        return vex_config._save_dir()


def audit_path() -> Path:
    return _save_dir() / "audit.jsonl.dpapi"


def _entropy() -> bytes:
    try:
        import vex_memory
        return vex_memory.get_store()._entropy
    except Exception:
        import vex_memory
        return vex_memory.APP_ENTROPY


def _prev_hash() -> str:
    recs = read(limit=1)
    if recs:
        return recs[-1].get("hash") or recs[-1].get("chain") or "genesis"
    return "genesis"


def _hash_rec(prev: str, body: dict[str, Any]) -> str:
    blob = json.dumps({"prev": prev, **{k: body[k] for k in sorted(body) if k not in {"hash", "prev"}}},
                      separators=(",", ":"), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def append(kind: str, action: str, *, ok: bool = True, detail: str = "",
           actor: str = "operator") -> dict[str, Any]:
    kind = (kind or "config").lower()
    if kind not in KINDS:
        kind = "config"
    prev = _prev_hash()
    body = {
        "ts": time.time(),
        "kind": kind,
        "action": (action or "")[:80],
        "ok": bool(ok),
        "detail": (detail or "")[:200],
        "actor": (actor or "operator")[:40],
        "prev": prev,
    }
    # Never accept secret-shaped details.
    low = body["detail"].lower()
    if any(s in low for s in ("gsk_", "sk-", "bearer ", "password=", "token=")):
        body["detail"] = "[redacted]"
    body["hash"] = _hash_rec(prev, body)
    import vex_memory
    raw = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    line = base64.b64encode(vex_memory.protect_bytes(raw, _entropy())).decode("ascii")
    path = audit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="ascii") as handle:
        handle.write(line + "\n")
    return body


def read(limit: int = 200) -> list[dict[str, Any]]:
    path = audit_path()
    if not path.exists():
        return []
    import vex_memory
    out = []
    for line in path.read_text(encoding="ascii", errors="ignore").splitlines():
        if not line.strip():
            continue
        try:
            raw = vex_memory.unprotect_bytes(base64.b64decode(line.encode("ascii")), _entropy())
            obj = json.loads(raw.decode("utf-8"))
            if isinstance(obj, dict):
                out.append(obj)
        except Exception:
            out.append({"ok": False, "kind": "decrypt_failure", "action": "audit_read", "hash": "broken"})
    return out[-int(limit):]


def verify_chain(records: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    recs = records if records is not None else read(limit=10_000)
    prev = "genesis"
    for i, rec in enumerate(recs):
        if rec.get("kind") == "decrypt_failure" and rec.get("hash") == "broken":
            return {"ok": False, "index": i, "reason": "decrypt_failure"}
        expect_prev = rec.get("prev")
        if expect_prev != prev:
            return {"ok": False, "index": i, "reason": "prev_mismatch"}
        body = {k: rec[k] for k in rec if k != "hash"}
        if rec.get("hash") != _hash_rec(prev, body):
            return {"ok": False, "index": i, "reason": "hash_mismatch"}
        prev = rec.get("hash")
    return {"ok": True, "count": len(recs)}


def restrict_data_dir_acl(path: Path | None = None) -> dict[str, Any]:
    """Restrict the data dir to the current user via icacls. Never elevates. Skip if not Windows."""
    if os.name != "nt":
        return {"ok": True, "skipped": "not-windows"}
    target = path or _save_dir()
    user = os.environ.get("USERNAME") or ""
    if not user:
        return {"ok": False, "reason": "no-username"}
    # Least privilege: do not request elevation. icacls as the current user
    # can usually tighten the user's own directory.
    import subprocess
    cmd = ["icacls", str(target), "/inheritance:d", "/grant:r", f"{user}:(OI)(CI)F", "/remove:g", "Users", "Authenticated Users"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
        append("acl", "restrict_data_dir", ok=(proc.returncode == 0),
               detail=f"icacls exit {proc.returncode}", actor="operator")
        return {"ok": proc.returncode == 0, "exit": proc.returncode, "stdout": (proc.stdout or "")[:300]}
    except Exception as exc:
        append("acl", "restrict_data_dir", ok=False, detail=type(exc).__name__, actor="operator")
        return {"ok": False, "reason": type(exc).__name__}
