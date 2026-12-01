"""Vex coding helper and sales-copy helper, via the local Ollama server.

Calls go only to localhost:11434. Cloud models are requested with :cloud
names after the operator signs in with `ollama signin`. Vex never stores
or sends an Ollama API key.
"""
from __future__ import annotations

from typing import Any, Callable

SIGNIN_MESSAGE = "Run ollama signin to use cloud models"
DEFAULT_CODE_MODEL = "gemma4:cloud"
DEFAULT_COPY_MODEL = "gemma4:cloud"
DEFAULT_FALLBACK = "qwen2.5:1.5b"

CODE_SYSTEM = (
    "You are a careful coding assistant for a local desktop pet named Vex. "
    "Answer the operator's request with clear code or a short explanation. "
    "Do not tell them to run destructive commands. Do not include API keys or secrets. "
    "The output will be shown and copied; it will not be executed automatically."
)

COPY_SYSTEM = (
    "Write short faceless sales copy for a small digital product. "
    "You may name the configured products. "
    "Do not use any personal name, photo, founder story, or first-person biography. "
    "No call to send, post, or email automatically — this is draft text only. "
    "Keep it under 240 characters unless the brief asks otherwise. "
    "Return only the copy."
)


def reset_for_tests() -> None:
    return


def _cfg() -> dict[str, Any]:
    try:
        import vex_config
        row = vex_config.load().get("assist") or {}
        return row if isinstance(row, dict) else {}
    except Exception:
        return {}


def code_model() -> str:
    return str(_cfg().get("code_model") or DEFAULT_CODE_MODEL).strip() or DEFAULT_CODE_MODEL


def copy_model() -> str:
    return str(_cfg().get("copy_model") or DEFAULT_COPY_MODEL).strip() or DEFAULT_COPY_MODEL


def code_fallback() -> str:
    return str(_cfg().get("code_fallback") or DEFAULT_FALLBACK).strip() or DEFAULT_FALLBACK


def copy_fallback() -> str:
    return str(_cfg().get("copy_fallback") or DEFAULT_FALLBACK).strip() or DEFAULT_FALLBACK


def _messages(system: str, user: str) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def write_clipboard(text: str, *, copy_fn: Callable[[str], dict[str, Any]] | None = None) -> dict[str, Any]:
    if copy_fn is not None:
        try:
            return copy_fn(text) or {"ok": False, "reason": "copy_fn"}
        except Exception as exc:
            return {"ok": False, "reason": type(exc).__name__}
    try:
        import vex_clipboard
        return vex_clipboard.set_text(text)
    except Exception as exc:
        return {"ok": False, "reason": type(exc).__name__}


def code_help(ask: str, *, store: Any | None = None,
              chat_fn: Callable[..., dict[str, Any]] | None = None,
              copy_fn: Callable[[str], dict[str, Any]] | None = None) -> dict[str, Any]:
    """Draft code or an explanation. Shown and copied; never auto-run."""
    prompt = (ask or "").strip()
    if not prompt:
        return {"ok": False, "message": "Tell me what to draft: Vex, code: write a python function that …"}
    import vex_ollama
    talk = chat_fn or vex_ollama.chat_with_fallback
    result = talk(_messages(CODE_SYSTEM, prompt), model=code_model(), fallback=code_fallback())
    if not result.get("ok"):
        reason = result.get("reason") or "error"
        if reason == vex_ollama.SIGNIN_REASON:
            return {"ok": False, "reason": reason, "message": SIGNIN_MESSAGE}
        if reason == "unreachable":
            return {"ok": False, "reason": reason, "message": "Ollama is not running on this PC, so I can't draft that yet."}
        return {"ok": False, "reason": reason, "message": str(result.get("message") or "I could not draft that.")}
    text = str(result.get("text") or "").strip()
    copied = write_clipboard(text, copy_fn=copy_fn)
    bits = ["I drafted this and will not run it."]
    if copied.get("ok"):
        bits.append("It's on the clipboard.")
    else:
        bits.append("I could not copy it automatically — you can still copy it from this reply.")
    if result.get("signin_required") or result.get("fallback"):
        bits.append(SIGNIN_MESSAGE)
    model = result.get("model") or code_model()
    bits.append(f"(via {model})")
    return {
        "ok": True,
        "text": text,
        "model": model,
        "copied": bool(copied.get("ok")),
        "fallback": bool(result.get("fallback")),
        "message": " ".join(bits) + "\n\n" + text,
    }


def sales_copy(brief: str, *, store: Any | None = None,
               chat_fn: Callable[..., dict[str, Any]] | None = None) -> dict[str, Any]:
    """Draft faceless sales copy and file it as a pending Sales desk idea. Never sends."""
    import vex_sales
    topic = vex_sales.faceless((brief or "").strip())
    if not topic:
        return {"ok": False, "message": "Give me a brief: Vex, copy: a short post about the Pack."}
    import vex_ollama
    talk = chat_fn or vex_ollama.chat_with_fallback
    result = talk(_messages(COPY_SYSTEM, topic), model=copy_model(), fallback=copy_fallback())
    body = ""
    note = ""
    if result.get("ok"):
        body = vex_sales._ensure_faceless(str(result.get("text") or ""), "")
    if not body:
        # Template fallback so a signed-out or failed call still files something useful.
        body = vex_sales._template_post("x_post", "starter", topic)
        body = vex_sales._ensure_faceless(body, body)
        if (result.get("reason") == vex_ollama.SIGNIN_REASON) or result.get("signin_required"):
            note = SIGNIN_MESSAGE
        elif not result.get("ok"):
            note = str(result.get("message") or "I used a local template because the model did not answer.")
    filed = vex_sales.draft_post(
        store,
        topic=topic,
        post_kind="x_post",
        source="copy_command",
        complete_fn=lambda _p, b=body: b,
    )
    if not filed.get("ok"):
        msg = str(filed.get("message") or "I could not file that on the Sales desk.")
        if note:
            msg = note + " " + msg
        return {"ok": False, "reason": filed.get("reason"), "message": msg, "text": body}
    item = filed.get("item") or {}
    bits = [str(filed.get("message") or "Filed on the Sales desk as a pending idea.")]
    bits.append("I will not send, post, or email it.")
    if result.get("fallback") or result.get("signin_required") or note == SIGNIN_MESSAGE:
        bits.append(SIGNIN_MESSAGE)
    elif note:
        bits.append(note)
    model = result.get("model") or ("template" if not result.get("ok") else copy_model())
    return {
        "ok": True,
        "text": str(item.get("text") or body),
        "item": item,
        "model": model,
        "fallback": bool(result.get("fallback")),
        "message": " ".join(bits) + "\n\n" + str(item.get("text") or body),
    }
