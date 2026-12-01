"""Batch 35 (C): optional self-check pass for factual / memory answers.

Draft -> quick critique/fix by the LOCAL brain (qwen2.5:1.5b) -> keep the draft
unless the check returns a correction in time. Skips chit-chat. Hard timeout so
a slow check never blocks a reply. Toggle: "Vex, self check on/off".

Default is OFF in this batch: the owner's approval reply covered A and B; C ships
dark until the owner turns it on.
"""
from __future__ import annotations

import re
import threading
from typing import Any, Callable

KV_ON = "selfcheck_on"
DEFAULT_ON = False
TIMEOUT_S = 8.0
CHECK_NUM_PREDICT = 120

_FACT_START = re.compile(
    r"^(what|when|where|who|whom|whose|which|how (many|much|long|old|far|often)|is it true|did i|do i|have i|"
    r"am i|was i|what's|whats|when's|where's|who's|tell me about|remind me what|do you (know|remember))\b", re.I)
_FACT_WORDS = re.compile(r"\b(remember|know about|my (bike|car|address|birthday|meeting|appointment|dentist|"
                         r"doctor|password|code)|date|deadline|due|price|cost|how many|capital of|population|"
                         r"born|invented|year|fact)\b", re.I)
_CHITCHAT = re.compile(r"^(hi|hey|hello|yo|sup|gm|good (morning|night|evening)|thanks|thank you|lol|haha|"
                       r"how are you|you('re| are) (cute|funny|great)|love you|ok|okay|nice|cool)\b", re.I)


def is_enabled(store: Any | None = None) -> bool:
    if store is None:
        try:
            import vex_memory
            store = vex_memory.get_store()
        except Exception:
            return DEFAULT_ON
    try:
        return bool(store.get_kv(KV_ON, DEFAULT_ON))
    except Exception:
        return DEFAULT_ON


def set_enabled(store: Any, on: bool) -> str:
    store.set_kv(KV_ON, bool(on))
    if on:
        return ("Self check ON. For factual and memory questions I'll draft, then re-read my answer "
                f"against what I know (capped at {int(TIMEOUT_S)} s). Chit-chat stays instant.")
    return "Self check OFF. Answers go out straight from the first draft."


def is_factual(question: str) -> bool:
    q = " ".join((question or "").split())
    if len(q) < 6 or _CHITCHAT.match(q):
        return False
    q = re.sub(r"^vex[,:]?\s*", "", q, flags=re.I)
    return bool(_FACT_START.match(q) or _FACT_WORDS.search(q))


def build_messages(question: str, draft: str, context: str) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": (
            "You check a short answer for factual mistakes. Use ONLY the context and common knowledge. "
            "If the answer is correct or cannot be checked, reply exactly OK. "
            "If it is wrong or claims something the context contradicts, reply with a corrected answer "
            "in the same voice, 1-3 sentences, nothing else.")},
        {"role": "user", "content": f"Context:\n{(context or '(none)')[:1500]}\n\nQuestion: {question[:400]}\n\nAnswer: {draft[:800]}"},
    ]


def _default_chat(messages: list[dict[str, str]]) -> dict[str, Any]:
    import vex_ollama
    return vex_ollama.chat(messages, model=vex_ollama.DEFAULT_MODEL, timeout=TIMEOUT_S + 2)


def review(question: str, draft: str, *, context: str = "",
           chat_fn: Callable[[list[dict[str, str]]], dict[str, Any]] | None = None,
           timeout: float = TIMEOUT_S, store: Any | None = None, force: bool = False) -> dict[str, Any]:
    """Return {text, checked, changed, reason}. Never raises, never waits past timeout."""
    out = {"text": draft, "checked": False, "changed": False, "reason": ""}
    if not draft:
        out["reason"] = "empty"
        return out
    if not force and not is_enabled(store):
        out["reason"] = "off"
        return out
    if not is_factual(question):
        out["reason"] = "chitchat"
        return out
    box: dict[str, Any] = {}

    def work() -> None:
        try:
            box["r"] = (chat_fn or _default_chat)(build_messages(question, draft, context))
        except Exception:
            box["r"] = {"ok": False}

    t = threading.Thread(target=work, name="vex-selfcheck", daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive() or "r" not in box:
        out["reason"] = "timeout"
        return out
    r = box["r"] or {}
    verdict = " ".join(str(r.get("text") or "").split()) if r.get("ok") else ""
    out["checked"] = bool(verdict)
    if not verdict:
        out["reason"] = "no_verdict"
        return out
    if re.fullmatch(r"(?i)ok[.!]?", verdict) or verdict.upper().startswith("OK."):
        out["reason"] = "ok"
        return out
    try:
        import vex_money
        verdict = vex_money.redact_secrets(verdict)
    except Exception:
        pass
    out.update(text=verdict[:600], changed=True, reason="corrected")
    return out
