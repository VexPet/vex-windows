"""Execution layer: allow-listed actions under operator-granted permissions.

Vex cannot grant or revoke permissions himself. Changes are audited.
This layer never elevates, never touches DPAPI keys, and never exposes a
new network endpoint.
"""
from __future__ import annotations

from typing import Any

LAYER = "execution"

# Maps execution verbs to permission flags in vex_config.json
ALLOWLIST = {
    "reminders": "reminders",
    "open_app": "open_app",
    "open_url": "open_url",
    "export": "export",
    "encrypted_archive": "encrypted_archive",
    "observe_event_log": "observe_event_log",
    "rotate_phone_token": "rotate_phone_token",
    "rotate_archive_key": "rotate_archive_key",
    "apply_code_proposal": "apply_code_proposal",
    "web_foraging": "web_foraging",
    "hunt": "web_foraging",
}


def enabled() -> bool:
    import vex_config
    return vex_config.layer_enabled(LAYER)


def permitted(verb: str) -> bool:
    import vex_config
    if not enabled():
        return False
    flag = ALLOWLIST.get(verb)
    if not flag:
        return False
    return vex_config.permission_granted(flag)


def grant(verb_or_flag: str, granted: bool, *, actor: str) -> dict[str, Any]:
    """Operator-only permission change. Audited. Vex/self is rejected."""
    import vex_config
    import vex_audit
    flag = ALLOWLIST.get(verb_or_flag, verb_or_flag)
    try:
        vex_config.set_permission(flag, granted, actor=actor)
        vex_audit.append("permission", f"{'grant' if granted else 'revoke'}:{flag}",
                         ok=True, actor=actor, detail=f"flag={flag}")
        return {"ok": True, "flag": flag, "granted": bool(granted)}
    except PermissionError as exc:
        vex_audit.append("permission", f"denied:{flag}", ok=False, actor=actor, detail=str(exc)[:120])
        return {"ok": False, "reason": str(exc)}


def perform(verb: str, *, actor: str = "operator", fn=None, **kwargs: Any) -> dict[str, Any]:
    if not permitted(verb):
        return {"ok": False, "reason": "not-permitted", "verb": verb}
    if fn is None:
        return {"ok": True, "verb": verb, "deferred": True}
    try:
        result = fn(**kwargs)
        return {"ok": True, "verb": verb, "result": result}
    except Exception as exc:
        return {"ok": False, "verb": verb, "reason": type(exc).__name__}
