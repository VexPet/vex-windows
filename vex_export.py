"""Export hook: local JSON/CSV, optional AES-256-GCM archive, stubs only for OneDrive and a future API.

Writes under %LOCALAPPDATA%/Vex/exports/. Secrets, tokens, keys and
pending sensitive observations are excluded. No upload is performed.
"""
from __future__ import annotations

import csv
import io
import json
import time
from pathlib import Path
from typing import Any

SECRET_KEYS = {"token", "key", "api_key", "password", "secret", "archive_key", "phone_token", "authorization"}


def exports_dir() -> Path:
    try:
        import state as st
        root = st.save_dir()
    except Exception:
        import vex_config
        root = vex_config._save_dir()
    path = root / "exports"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _redact(obj: Any) -> Any:
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            lk = str(k).lower()
            if lk in SECRET_KEYS or "token" in lk or lk.endswith("_key") or lk in {"password", "secret"}:
                continue
            if isinstance(v, str) and any(s in lk for s in ("token", "password", "secret")):
                continue
            out[k] = _redact(v)
        return out
    if isinstance(obj, list):
        return [_redact(x) for x in obj]
    if isinstance(obj, str):
        # Drop anything that looks like an embedded key.
        low = obj.lower()
        if obj.startswith("gsk_") or obj.startswith("sk-") or "bearer " in low:
            return "[redacted]"
    return obj


def collect_payload(store: Any | None = None) -> dict[str, Any]:
    import vex_hybrid_memory as hm
    snap = hm.exportable_snapshot(store)
    extra: dict[str, Any] = {}
    try:
        import vex_intel
        goals = vex_intel.load_goals(store)
        facts = vex_intel.load_facts(store)
        extra["goals"] = [{"text": g.get("text"), "status": g.get("status"), "kind": g.get("kind")} for g in goals]
        extra["facts"] = [{"text": f.get("text"), "kind": f.get("kind"), "confidence": f.get("confidence")} for f in facts]
    except Exception:
        pass
    try:
        import vex_config
        cfg = vex_config.load()
        extra["config"] = _redact(cfg)
    except Exception:
        pass
    payload = {"format": "vex-export-v1", "exported_at": time.time(), "memory": snap, **extra}
    return _redact(payload)


def _contains_secret(blob: str) -> bool:
    low = blob.lower()
    if "gsk_" in low or "sk-" in low and "skill" not in low:
        return True
    if "phone_token" in low or "archive_key" in low:
        return True
    return False


def export_json(store: Any | None = None, path: Path | None = None) -> Path:
    payload = collect_payload(store)
    raw = json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True)
    if _contains_secret(raw):
        raise ValueError("export aborted: secret-shaped material leaked into the payload")
    dest = path or (exports_dir() / time.strftime("vex-export-%Y%m%d-%H%M%S.json"))
    dest.write_text(raw + "\n", encoding="utf-8")
    try:
        import vex_audit
        vex_audit.append("export", "export_json", detail=dest.name)
    except Exception:
        pass
    return dest


def export_csv(store: Any | None = None, path: Path | None = None) -> Path:
    payload = collect_payload(store)
    dest = path or (exports_dir() / time.strftime("vex-export-%Y%m%d-%H%M%S.csv"))
    rows: list[dict[str, Any]] = []
    mem = payload.get("memory") or {}
    for tier in ("core", "persistent", "buffer", "ephemeral"):
        for item in mem.get(tier) or []:
            rows.append({
                "tier": item.get("tier") or tier,
                "kind": item.get("kind") or "",
                "text": item.get("text") or "",
                "source": item.get("source") or "",
                "frequency": item.get("frequency") or "",
                "created_at": item.get("created_at") or "",
            })
    for fact in payload.get("facts") or []:
        rows.append({"tier": "fact", "kind": fact.get("kind") or "", "text": fact.get("text") or "",
                     "source": "facts", "frequency": fact.get("confidence") or "", "created_at": ""})
    for goal in payload.get("goals") or []:
        rows.append({"tier": "goal", "kind": goal.get("kind") or "", "text": goal.get("text") or "",
                     "source": "goals", "frequency": "", "created_at": ""})
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=["tier", "kind", "text", "source", "frequency", "created_at"])
    w.writeheader()
    for r in rows:
        w.writerow(r)
    text = buf.getvalue()
    if _contains_secret(text):
        raise ValueError("export aborted: secret-shaped material leaked into the payload")
    dest.write_text(text, encoding="utf-8")
    try:
        import vex_audit
        vex_audit.append("export", "export_csv", detail=dest.name)
    except Exception:
        pass
    return dest


def export_archive(store: Any | None = None, path: Path | None = None) -> Path:
    """JSON payload wrapped in AES-256-GCM. Key stays in the DPAPI store."""
    import vex_crypto_gcm as gcm
    payload = collect_payload(store)
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    if _contains_secret(raw.decode("utf-8", "replace")):
        raise ValueError("export aborted: secret-shaped material leaked into the payload")
    key = gcm.load_or_create_key(store)
    blob = gcm.encrypt(raw, key)
    dest = path or (exports_dir() / time.strftime("vex-export-%Y%m%d-%H%M%S.vexarc"))
    dest.write_bytes(blob)
    try:
        import vex_audit
        vex_audit.append("export", "export_archive", detail=dest.name)
    except Exception:
        pass
    return dest


def onedrive_status() -> dict[str, Any]:
    import vex_config
    cfg = (vex_config.load().get("onedrive") or {})
    return {
        "enabled": False,
        "permission_granted": bool(cfg.get("permission_granted")),
        "implemented": False,
        "upload": "not-implemented",
        "note": cfg.get("note") or "OneDrive is a config stub only.",
    }


def maybe_upload_onedrive(_path: Path) -> dict[str, Any]:
    """Never uploads. Requires an explicit permission flag that still does nothing."""
    st = onedrive_status()
    st["attempted"] = False
    st["refused"] = True
    return st


class ReadOnlyApiStub:
    """Design-only interface for a future authenticated, read-only API.

    This class is never bound to a port. Calling serve() raises.
    """

    exposed = False
    implemented = False

    def snapshot(self, store: Any | None = None) -> dict[str, Any]:
        return collect_payload(store)

    def serve(self, host: str = "127.0.0.1", port: int = 0) -> None:
        raise RuntimeError("the read-only API stub is not exposed; no endpoint is bound")


API_DESIGN_NOTE = (
    "Future authenticated, read-only API (not implemented, not exposed): "
    "a local-only HTTPS or loopback server, token-gated, GET-only, returning "
    "the same redacted snapshot as export_json. No writes, no command surface, "
    "no new public host. Enablement would require an explicit permission flag "
    "and a later batch; this module only reserves the interface."
)
