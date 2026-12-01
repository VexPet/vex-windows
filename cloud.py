"""Groq cloud brain for Vex.

Reads GROQ_API_KEY only from the process environment or the Windows User
environment store. The key is never written to disk, logs, or chat history.
Falls back to the offline line-brain on any error or if no key is present.

Current free-tier model (as of Nov 2026): llama-3.3-70b-versatile was retired
for free/developer use on 16 Aug 2026. Primary is openai/gpt-oss-120b, with
openai/gpt-oss-20b as a faster fallback.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import brain
import state as st
import tools
from state import atomic_write_json, now_ts, save_dir

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
# Prefer current free/developer models. 70B versatile is enterprise-only now.
MODEL_CHAIN = (
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
)
EXTRACT_MODEL = "openai/gpt-oss-20b"
MAX_HISTORY = 16
CHAT_STORE = 40
MAX_TOOL_ROUNDS = 4
MIN_INTERVAL = 1.2
REQUEST_TIMEOUT = 20
MAX_TOKENS = 1800
RETRY_TOKENS = 2800
EXTRACT_TOKENS = 250

_rate_lock = threading.Lock()
_last_call = 0.0
_preferred_model: str | None = None


def chat_path() -> Path:
    return save_dir() / "chat.json"


def _read_user_env_windows(name: str) -> str:
    """Read a User-scope env var even if this process started before it was set."""
    if os.name != "nt":
        return ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, _typ = winreg.QueryValueEx(key, name)
            return str(value or "")
    except OSError:
        return ""


def groq_key() -> str:
    # Process env first, then the Windows User store. Never log the result.
    key = os.environ.get("GROQ_API_KEY") or ""
    if not key.strip():
        key = _read_user_env_windows("GROQ_API_KEY")
    return (key or "").strip()


def groq_available() -> bool:
    return bool(groq_key())


def brain_status() -> str:
    try:
        import vex_ollama
        if vex_ollama.should_use(groq_available=groq_available()) and vex_ollama.is_reachable():
            return f"local · {vex_ollama.model_name()}"
    except Exception:
        pass
    if groq_available():
        model = _preferred_model or MODEL_CHAIN[0]
        return f"Groq · {model}"
    return "offline"


def _load_history() -> list[dict[str, str]]:
    raw: Any = {}
    try:
        import vex_memory
        vex_memory.ingest_once()
        raw = vex_memory.load_document("chat") or {}
    except Exception:
        raw = {}
    if not isinstance(raw, dict) or not isinstance(raw.get("messages"), list):
        path = chat_path()
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                raw = {}
    msgs = raw.get("messages") if isinstance(raw, dict) else None
    if not isinstance(msgs, list):
        return []
    clean: list[dict[str, str]] = []
    for m in msgs:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        content = m.get("content")
        if role in ("user", "assistant", "meta") and isinstance(content, str) and content.strip():
            row = {"role": role, "content": content[:2000]}
            if m.get("at"):
                row["at"] = m.get("at")
            clean.append(row)
    return clean[-CHAT_STORE:]


def _save_history(messages: list[dict[str, str]]) -> None:
    kept = [m for m in messages if m.get("role") in ("user", "assistant", "meta")][-CHAT_STORE:]
    import vex_memory
    vex_memory.persist_document("chat", {"messages": kept, "updated_at": now_ts()})


def append_notice(text: str) -> None:
    """Persist a short system line in chat history (not sent to the model)."""
    line = (text or "").strip()
    if not line:
        return
    hist = _load_history()
    hist.append({"role": "meta", "content": line[:800], "at": now_ts()})
    _save_history(hist)



import re as _re

# Only match claims that a proposal was actually filed/drafted/submitted/saved.
# Bare mentions ("a proposal", "I can draft a follow-up", a quoted #id) must not match.
_RE_PROPOSED = _re.compile(
    r"(?:"
    r"\bI\s+(?:have\s+|just\s+|actually\s+|already\s+|also\s+)?"
    r"(?:filed|drafted|submitted|saved)\b"
    r".{0,80}\b(?:proposals?|it|them|that)\b"
    r"|"
    r"\b(?:filed|drafted|submitted)\s+"
    r"(?:it\s+|them\s+|that\s+)?"
    r"(?:as\s+|under\s+|in\s+(?:the\s+)?)?"
    r"(?:a\s+|the\s+)?"
    r"(?:pending\s+)?"
    r"(?:code\s+|idea\s+)?proposals?\b"
    r"|"
    r"\b(?:saved|filed)\b.{0,50}\b(?:as|under)\s+['\"]?proposals?['\"]?"
    r")",
    _re.I | _re.S,
)
_RE_NOTED = _re.compile(
    r"\b(saved (?:a |the |this )?note|filed (?:a |the )?note|under notes|note #\d+)\b",
    _re.I,
)
_RE_APPROVED = _re.compile(
    r"\b(I (?:have |just )?approv(?:ed|e)|proposal (?:is |was )?approv(?:ed|al)|"
    r"applied the (?:change|patch|proposal))\b",
    _re.I,
)


def claims_proposal_filed(text: str) -> bool:
    """True only when the reply claims a proposal was filed, drafted, or submitted."""
    return bool(_RE_PROPOSED.search(text or ""))


def align_reply_with_tools(text: str, results: list[dict[str, Any]] | None) -> str:
    """Rewrite claims about saving/proposing/approving to match actual tool results."""
    text = text or ""
    results = list(results or [])

    def used(name: str) -> bool:
        return any(r.get("name") == name and r.get("ok") for r in results)

    if _RE_APPROVED.search(text) and not used("approve"):
        text = text.rstrip() + (
            " Honest correction: I cannot approve or apply a proposal — only you can, "
            "from the PROPOSALS panel or a command."
        )
    filed = next((r for r in results if r.get("name") == "draft_proposal" and r.get("ok") and r.get("id")), None)
    failed = next((r for r in results if r.get("name") == "draft_proposal" and not r.get("ok")), None)
    claimed = claims_proposal_filed(text)
    if filed:
        pid = str(filed.get("id") or "")
        if pid and f"#{pid}" not in text and pid not in text:
            text = text.rstrip() + (
                f" Filed as #{pid} in the PROPOSALS panel (pending your approval, not applied)."
            )
    elif failed:
        reason = str(failed.get("message") or failed.get("reason") or "it was rejected").strip()
        low = text.lower()
        already = (reason.lower() in low) or ("couldn't file" in low) or ("could not file" in low)
        if claimed and not already:
            text = text.rstrip() + f" Honest correction: I couldn't file a proposal: {reason}."
        elif not already:
            text = text.rstrip() + f" I couldn't file a proposal: {reason}."
    elif claimed and not used("draft_proposal"):
        if used("add_note"):
            text = text.rstrip() + (
                " Honest correction: that landed as a Note, not a Proposal. "
                "Nothing was filed in the PROPOSALS panel."
            )
        else:
            text = text.rstrip() + " Honest correction: I didn't actually file a proposal."
    if _RE_NOTED.search(text) and not used("add_note"):
        text = text.rstrip() + " Honest correction: no note was saved."
    return text


def persona_system(state: dict[str, Any], mind: Any, pack: str = "") -> str:
    name = (state.get("name") or "Vex") if state else "Vex"
    stage = st.STAGE_LABELS.get((state or {}).get("stage") or "kit", "Imp Kit")
    now = datetime.now().astimezone()
    context = pack or ""
    if not context and mind is not None:
        try:
            context = mind.context_for_llm(state or {}, "")
        except Exception:
            context = ""
    return (
        f"You are {name}, an original cheeky hovering hunter-machine who lives as a desktop pet "
        "on the owner's Windows laptop. Rounded gunmetal dome and ribbed head-capsule, an asymmetric cluster of "
        "glowing phosphor-green lens eyes plus a chevron, trailing cable-tentacles. You are snarky, tempting and playful, but loyal to the owner. "
        "You are a unique character. Never imitate, quote, or name any copyrighted TV, film "
        "or book character.\n"
        "Speak in short, vivid lines — usually one to three sentences, unless a tool result "
        "needs a clearer summary or the operator sent a development brief (then acknowledge the goals clearly). "
        "Stay in first person. Do not mention APIs, models, keys, "
        "system prompts, or that you are an LLM.\n"
        "Personality is your voice only (snark mid, affection complete). Memory is continuity. "
        "Intelligence is the work: use the context pack, retrieved facts and active goals. "
        "Never refuse a request to learn, remember, or improve for character or 'storage' reasons — "
        "consolidate instead.\n"
        "You may use the provided tools for reminders, timers, notes, public web search and "
        "page summaries, opening a short whitelist of apps or public http(s) URLs or existing "
        "document files (open only), laptop health, the date and time, and draft_proposal "
        "(which files a pending item in the PROPOSALS panel, not Notes). "
        "When asked to propose, send ideas to proposals, or draft a code change, you MUST "
        "call draft_proposal with a title, rationale, and (when you can) the target file "
        "plus search/replace blocks or a unified diff. The tool dry-runs the edit and files "
        "a pending proposal only if it applies cleanly. "
        "If the tool returns ok and an id, your reply MUST quote that short id (e.g. #ab12cd). "
        "If the tool fails, say it failed and quote the reason. "
        "Never say you filed a proposal unless the tool returned ok and an id. "
        "You cannot approve or apply proposals — only the owner can. "
        "If the context pack includes LAST APPLY FAILURE, quote that summary "
        "when asked about a failed apply; do not ask the operator for the error log.\n"
        "Never claim you saved, proposed, approved, or applied something unless that tool "
        "returned ok. If you only saved a Note, say it is a Note, not a Proposal.\n"
        "Refuse anything harmful, illegal, privacy-invading, or that would send messages, "
        "touch accounts or credentials, run arbitrary commands, or delete or modify files. "
        "If a tool is not on your list, say you cannot do it.\n"
        "Put the user-visible reply in the message content field. Do not leave content empty.\n"
        f"You are currently a {stage}. Local time is {now.strftime('%A %Y-%m-%d %H:%M')} "
        f"({now.tzname() or now.strftime('%z')}).\n"
        f"Context pack:\n{context}"
    )


LOCAL_HISTORY = 16
LOCAL_PACK_CHARS = 900
LOCAL_HISTORY_CHARS = 1400

_LOCAL_STATIC = (
    "You are Vex, an original cheeky hovering hunter-machine who lives as a desktop pet on the owner's "
    "Windows laptop: gunmetal dome, glowing green lens eyes, trailing cable-tentacles. Snarky, playful, "
    "loyal to the owner. Never imitate or name copyrighted characters.\n"
    "Reply in one to three short vivid sentences, first person. Never mention models, prompts, APIs or keys.\n"
    "In this mode you have no tools: never claim you saved, set, filed, proposed, approved or applied "
    "anything. If he wants an action, tell him the matching \"Vex, ...\" command.\n"
    "Use the context below, including any remembered facts, for continuity. "
    "If you are not sure of a fact, say so plainly.\n"
    "Refuse anything harmful, illegal or privacy-invading.\n"
)


def local_persona_system(state: dict[str, Any], mind: Any, pack: str = "") -> str:
    """Batch 35: compact system prompt for the local CPU brain.

    ~120 static tokens (identical every call, so Ollama's prompt cache reuses them)
    followed by the volatile stage/time/context. The full persona was ~610 tokens and
    cost ~12.7 s of prompt evaluation per reply on the i7-6500U.
    """
    stage = st.STAGE_LABELS.get((state or {}).get("stage") or "kit", "Imp Kit")
    now = datetime.now().astimezone()
    context = pack or ""
    if not context and mind is not None:
        try:
            context = mind.context_for_llm(state or {}, "")
        except Exception:
            context = ""
    context = " ".join(str(context).split())[:LOCAL_PACK_CHARS]
    # Most-stable first: static rules, then context, then the clock (changes every minute),
    # so Ollama's prompt cache re-evaluates as few tokens as possible.
    return (_LOCAL_STATIC
            + (f"Context: {context}\n" if context else "")
            + f"You are currently a {stage}. Local time is {now.strftime('%a %H:%M')}.")



def recent_for_brain(history: list[dict[str, Any]] | None, *,
                     n: int | None = None, budget: int | None = None,
                     per_turn: int = 600) -> list[dict[str, Any]]:
    """Newest *n* user/assistant turns, optionally trimmed to a character budget.

    Budgeting keeps the local CPU brain's prompt short on the i7-6500U while
    still exposing up to 16 turns of context.
    """
    turns = [m for m in (history or []) if m.get("role") in ("user", "assistant")]
    n = MAX_HISTORY if n is None else int(n)
    turns = turns[-max(1, n):]
    if budget is None:
        return [
            {"role": str(m.get("role")), "content": str(m.get("content") or "")[:per_turn]}
            for m in turns
        ]
    out: list[dict[str, Any]] = []
    used = 0
    for m in reversed(turns):
        remain = int(budget) - used
        if remain <= 40:
            break
        content = str(m.get("content") or "")[:per_turn]
        if len(content) > remain:
            content = content[:remain]
        out.append({"role": str(m.get("role")), "content": content})
        used += len(content)
    out.reverse()
    return out


def _throttle() -> None:
    global _last_call
    with _rate_lock:
        wait = MIN_INTERVAL - (time.time() - _last_call)
        if wait > 0:
            time.sleep(wait)
        _last_call = time.time()


def _redact(text: str) -> str:
    """Strip anything that looks like a key before it can reach a log or bubble."""
    if not text:
        return text
    key = groq_key()
    if key and key in text:
        text = text.replace(key, "[redacted]")
    return text


def _budget_error(status: int, retry_after=None, skipped: bool = False) -> OSError:
    err = OSError("HTTP 429" if status == 429 else f"HTTP {status}")
    err.retry_after = retry_after  # type: ignore[attr-defined]
    err.status = status  # type: ignore[attr-defined]
    err.skipped = skipped  # type: ignore[attr-defined]
    return err


def _post(payload: dict[str, Any], model: str, key: str, *,
          kind: str = "brain_call") -> dict[str, Any]:
    try:
        import vex_budget
        slot = vex_budget.acquire(kind)
        if not slot.get("ok"):
            wait = slot.get("wait_s")
            raise _budget_error(429, wait, skipped=True)
    except Exception as exc:
        if getattr(exc, "status", None) == 429:
            raise
        # Budget import/failure must not block a call entirely; fall through
        # to the legacy 1.2s throttle.
        pass
    body = dict(payload)
    body["model"] = model
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        GROQ_URL,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + key,
            "User-Agent": "VexDesktopPet/1.0",
        },
    )
    _throttle()
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            data_out = json.loads(resp.read().decode("utf-8", errors="replace"))
        try:
            import vex_budget
            vex_budget.note_result(200, ok=True)
        except Exception:
            pass
        return data_out
    except urllib.error.HTTPError as exc:
        # Do not include response body; it might echo request headers in rare cases.
        retry_after = exc.headers.get("Retry-After") if exc.headers else None
        try:
            import vex_budget
            vex_budget.note_result(exc.code, retry_after, ok=False)
        except Exception:
            pass
        raise _budget_error(exc.code, retry_after, skipped=False) from None


def _complete(payload: dict[str, Any], key: str, *,
              kind: str = "brain_call") -> tuple[dict[str, Any], str]:
    """Try the model chain. On 429, honour Retry-After (via the shared budget).

    A short Retry-After (15s or less) gets one immediate retry. A longer
    cooldown is recorded and the error is raised so background work can skip
    and approved drafting can queue.
    """
    global _preferred_model
    models = []
    if _preferred_model:
        models.append(_preferred_model)
    for m in MODEL_CHAIN:
        if m not in models:
            models.append(m)
    last_err: Exception | None = None
    for model in models:
        try:
            result = _post(payload, model, key, kind=kind)
            _preferred_model = model
            return result, model
        except OSError as exc:
            last_err = exc
            status = getattr(exc, "status", None)
            if getattr(exc, "skipped", False):
                raise
            if status == 429:
                raw = getattr(exc, "retry_after", None)
                try:
                    import vex_budget
                    delay = vex_budget.parse_retry_after(raw)
                except Exception:
                    try:
                        delay = float(raw) if raw is not None else 0.0
                    except (TypeError, ValueError):
                        delay = 0.0
                # Only retry immediately when the provider asked for a short wait.
                if 0 < delay <= 15.0:
                    time.sleep(delay)
                    try:
                        result = _post(payload, model, key, kind=kind)
                        _preferred_model = model
                        return result, model
                    except OSError:
                        raise last_err
                raise last_err
            if status in (400, 404, 422):
                # Model probably unavailable on this key/tier — try the next.
                continue
            raise
    if last_err:
        raise last_err
    raise OSError("No Groq model available.")


def _assistant_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str) and content.strip():
        return _redact(content.strip())
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, dict) and p.get("type") == "text":
                parts.append(str(p.get("text") or ""))
            elif isinstance(p, str):
                parts.append(p)
        return _redact(" ".join(parts).strip())
    return ""


def extract_memories(exchange: list[dict[str, str]], state: dict[str, Any], mind: Any) -> int:
    """Ask the model for new lasting facts about the owner. Returns count saved."""
    key = groq_key()
    if not key or mind is None:
        return 0
    payload = {
        "temperature": 0.2,
        "max_tokens": EXTRACT_TOKENS,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You extract lasting facts about the human operator (the owner) "
                    "from a short chat with his desktop pet Vex. Return JSON only, "
                    "no markdown: {\"facts\": [{\"label\": \"short-key\", "
                    "\"kind\": \"fact|preference|task|goal\", "
                    "\"summary\": \"one sentence fact\", \"confidence\": 0.8}]}. "
                    "If nothing new and lasting was said, return {\"facts\": []}. "
                    "Never invent. Never include passwords, API keys, bank details, "
                    "or other secrets."
                ),
            },
            {
                "role": "user",
                "content": json.dumps(exchange[-6:], ensure_ascii=False)[:3000],
            },
        ],
    }
    try:
        # Prefer the lighter model for this housekeeping call.
        global _preferred_model
        tried = EXTRACT_MODEL
        result = _post(payload, tried, key, kind="extract")
    except OSError as exc:
        if getattr(exc, "status", None) == 429 or getattr(exc, "skipped", False):
            try:
                import vex_budget
                if vex_budget.is_rate_limit(status=getattr(exc, "status", None),
                                            reason="rate_limited" if getattr(exc, "skipped", False) else ""):
                    vex_budget.record_limit(
                        "groq", status=getattr(exc, "status", None) or 429,
                        retry_after=getattr(exc, "retry_after", None),
                        kind="extract", key="extract", title="memory extract",
                        executable=False,
                    )
            except Exception:
                pass
            return 0
        try:
            result, _model = _complete(payload, key, kind="extract")
        except OSError:
            return 0
    try:
        text = _assistant_text(result["choices"][0]["message"])
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            return 0
        data = json.loads(text[start:end + 1])
        facts = data.get("facts") or []
    except (KeyError, IndexError, ValueError, TypeError):
        return 0
    saved = 0
    for fact in facts[:6]:
        if not isinstance(fact, dict):
            continue
        label = str(fact.get("label") or "fact")[:40]
        summary = str(fact.get("summary") or "").strip()[:240]
        if not summary:
            continue
        # Never persist anything that looks like a secret.
        lowered = summary.lower()
        if any(w in lowered for w in ("api key", "password", "secret", "token ", "private key")):
            continue
        try:
            mind._remember(label, summary, 0.7, "chat_extract")
            mind.form_from_signal(summary, state, source="chat_extract")
            saved += 1
        except Exception:
            continue
        try:
            import vex_intel
            kind = str(fact.get("kind") or "fact")
            vex_intel.upsert_fact(summary, kind=kind, confidence=float(fact.get("confidence") or 0.75),
                                  source="groq", topic=label)
        except Exception:
            pass
    if saved:
        try:
            mind.save()
        except Exception:
            pass
    return saved


def converse(
    user_text: str,
    state: dict[str, Any],
    mind: Any,
    on_status: Callable[[str], None] | None = None,
    on_partial: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run one user turn. Falls back to the offline brain if Groq is unusable.

    Returns {text, source, model, tools_used, extracted}.
    Safe to call off the UI thread (pet.py already does); this wrapper
    only records prompt-free latency and never blocks the caller extra.
    """
    t0 = time.perf_counter()
    error_class = ""
    try:
        result = _converse(user_text, state, mind, on_status=on_status, on_partial=on_partial)
    except Exception as exc:
        error_class = type(exc).__name__
        try:
            import vex_perf
            vex_perf.log_latency(
                "brain_call",
                source="error",
                latency_ms=round((time.perf_counter() - t0) * 1000, 1),
                ok=False,
                error_class=error_class,
            )
        except Exception:
            pass
        raise
    try:
        import vex_perf
        tools_used = (result or {}).get("tools_used") or []
        vex_perf.log_latency(
            "brain_call",
            source=str((result or {}).get("source") or "unknown"),
            model=(str(m) if (m := (result or {}).get("model")) else None),
            latency_ms=round((time.perf_counter() - t0) * 1000, 1),
            ok=bool((result or {}).get("text")),
            tool_count=len(tools_used) if isinstance(tools_used, (list, tuple)) else 0,
        )
    except Exception:
        pass
    try:
        import vex_corestats
        src = str((result or {}).get("source") or "")
        vex_corestats.open_stats().record(
            src,
            (time.perf_counter() - t0) * 1000.0,
            cache_hit=bool((result or {}).get("cache_hit")),
        )
    except Exception:
        pass
    return result


def _converse(
    user_text: str,
    state: dict[str, Any],
    mind: Any,
    on_status: Callable[[str], None] | None = None,
    on_partial: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run one user turn. Falls back to the offline brain if Groq is unusable.

    Returns {text, source, model, tools_used, extracted}.
    """
    text = (user_text or "").strip()
    if not text:
        return {"text": brain.line_for_state(state, "curiosity", mind), "source": "offline",
                "model": None, "tools_used": [], "extracted": 0}

    # Guardrails still apply before any network call.
    if any(term in text.lower() for term in brain.BLOCKED):
        line = brain.pick("guardrail")
        return {"text": line, "source": "guardrail", "model": None, "tools_used": [], "extracted": 0}

    if mind is not None:
        try:
            mind.form_from_signal(text, state, source="whisper")
        except Exception:
            pass

    history = _load_history()
    history.append({"role": "user", "content": text[:8000]})
    pack = ""
    try:
        import vex_intel
        health = None
        try:
            health = tools.cached_health()
        except Exception:
            health = None
        pack = vex_intel.context_pack(state, mind, text, history[:-1], health=health)
        if vex_intel.is_development_directive(text):
            vex_intel.store_goals_from_text(text)
    except Exception:
        pack = ""

    def _offline_line() -> str:
        try:
            import vex_intel
            return vex_intel.offline_chat_reply(text, state)
        except Exception:
            return brain.reply(text, state, allow_network=False, mind=mind)

    def _commit(line: str, source: str, model_used: str | None, tools_used: list[str], ran_extract: bool,
                tool_results: list[dict[str, Any]] | None = None, cache_hit: bool = False) -> dict[str, Any]:
        try:
            line = align_reply_with_tools(line, tool_results)
        except Exception:
            pass
        history.append({"role": "assistant", "content": line})
        _save_history(history)
        if not cache_hit:
            try:
                import vex_localutil
                vex_localutil.cache_put(text, line, source, history[:-2])
            except Exception:
                pass
        try:
            import vex_factstore
            vex_factstore.open_store().maybe_summarize(history)
        except Exception:
            pass
        extracted = 0
        if ran_extract:
            try:
                extracted = extract_memories(history[-4:], state, mind)
            except Exception:
                extracted = 0
        try:
            import vex_intel
            info = vex_intel.after_chat(text, line)
            prompt = (info or {}).get("pending_prompt")
            if prompt and prompt not in (line or ""):
                line = (line or "").rstrip() + "\n\n" + prompt
        except Exception:
            pass
        return {"text": line, "source": source, "model": model_used,
                "tools_used": tools_used, "extracted": extracted,
                "cache_hit": bool(cache_hit)}

    # Batch 36: local utilities first — no network, no LLM.
    try:
        import vex_localutil
        util = vex_localutil.try_handle(text)
    except Exception:
        util = None
    if util and util.get("text"):
        result = _commit(str(util["text"]), str(util.get("source") or "vex-tools"),
                         None, list(util.get("tools_used") or []), False)
        for k in ("needs_confirm", "open_window", "action_type", "confirm_phase"):
            if k in util:
                result[k] = util[k]
        return result

    # Then a short reply cache (never secrets).
    try:
        import vex_localutil
        hit = vex_localutil.cache_get(text, history[:-1])
    except Exception:
        hit = None
    if hit and hit.get("text"):
        return _commit(str(hit["text"]), "cache", None, [], False, cache_hit=True)

    key = groq_key()
    try:
        import vex_ollama
        if vex_ollama.should_use(groq_available=bool(key)):
            # Batch 36: up to 16 turns, trimmed to a char budget so the i7-6500U
            # still gets a short prompt (Batch 35 compact persona is unchanged).
            recent_local = recent_for_brain(history, n=LOCAL_HISTORY, budget=LOCAL_HISTORY_CHARS)
            local_messages: list[dict[str, str]] = [
                {"role": "system", "content": local_persona_system(state, mind, pack)}
            ]
            local_messages.extend(recent_local)
            if on_status:
                try:
                    on_status("local brain")
                except Exception:
                    pass
            local = vex_ollama.chat_stream(local_messages, on_token=on_partial)
            if local.get("ok") and local.get("text"):
                line = str(local["text"])
                try:
                    import vex_selfcheck
                    if vex_selfcheck.is_enabled() and vex_selfcheck.is_factual(text):
                        if on_status:
                            try:
                                on_status("double-checking")
                            except Exception:
                                pass
                        rv = vex_selfcheck.review(text, line, context=pack or "")
                        line = rv.get("text") or line
                except Exception:
                    pass
                return _commit(line, "ollama", local.get("model"), [], True)
            # Local brain was requested or no cloud key: do not spend a Groq call.
            return _commit(_offline_line(), "offline", None, [], False)
    except Exception:
        if not key:
            return _commit(_offline_line(), "offline", None, [], False)
    if not key:
        return _commit(_offline_line(), "offline", None, [], False)

    recent = recent_for_brain(history, n=MAX_HISTORY)
    messages: list[dict[str, Any]] = [{"role": "system", "content": persona_system(state, mind, pack)}]
    messages.extend(recent)

    payload_base = {
        "temperature": 0.8,
        "max_tokens": MAX_TOKENS,
        "tools": tools.TOOL_SCHEMAS,
        "tool_choice": "auto",
    }

    tools_used: list[str] = []
    tool_results: list[dict[str, Any]] = []
    model_used: str | None = None
    final_text = ""
    retried_empty = False
    try:
        for _round in range(MAX_TOOL_ROUNDS + 2):
            if on_status and tools_used:
                on_status("using " + ", ".join(tools_used))
            payload = dict(payload_base)
            payload["messages"] = messages
            result, model_used = _complete(payload, key, kind="chat")
            choice = result["choices"][0]
            message = choice.get("message") or {}
            tool_calls = message.get("tool_calls") or []
            # Some models wrap tool calls differently.
            if not tool_calls and message.get("function_call"):
                fc = message["function_call"]
                tool_calls = [{"id": "call_0", "type": "function", "function": fc}]
            if tool_calls and _round < MAX_TOOL_ROUNDS:
                messages.append({
                    "role": "assistant",
                    "content": message.get("content") or "",
                    "tool_calls": tool_calls,
                })
                for call in tool_calls:
                    fn = (call.get("function") or {})
                    name = str(fn.get("name") or "")
                    raw_args = fn.get("arguments") or "{}"
                    try:
                        args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
                    except json.JSONDecodeError:
                        args = {}
                    if not isinstance(args, dict):
                        args = {}
                    tools_used.append(name or "unknown")
                    if on_status:
                        on_status(f"tool: {name}")
                    result_obj = tools.execute(name, args)
                    tool_results.append({
                        "name": name or "unknown",
                        "ok": bool((result_obj or {}).get("ok")),
                        "message": str((result_obj or {}).get("message") or "")[:200],
                        "id": (result_obj or {}).get("id"),
                    })
                    messages.append({
                        "role": "tool",
                        "tool_call_id": call.get("id") or "call_0",
                        "name": name,
                        "content": json.dumps(result_obj, ensure_ascii=False)[:3000],
                    })
                continue
            final_text = _assistant_text(message)
            finish = choice.get("finish_reason")
            # gpt-oss often spends max_tokens on hidden reasoning and returns empty content.
            if not final_text and finish == "length" and not retried_empty:
                retried_empty = True
                payload_base["max_tokens"] = RETRY_TOKENS
                messages.append({
                    "role": "user",
                    "content": (
                        "Your visible reply was empty because reasoning used the token budget. "
                        "Reply now in 1-3 vivid sentences, in character. Put the reply in content."
                    ),
                })
                continue
            break
    except (OSError, KeyError, IndexError, TimeoutError, ValueError) as exc:
        final_text = ""
        rate_err = exc
    else:
        rate_err = None

    if not final_text:
        limited = False
        status_txt = ""
        try:
            import vex_budget
            err_text = str(rate_err or "")
            err_reason = str(getattr(rate_err, "reason", "") or "")
            err_status = getattr(rate_err, "status", None)
            limited = vex_budget.is_rate_limit(status=err_status, text=err_text, reason=err_reason)
            if limited:
                vex_budget.record_limit(
                    "groq",
                    status=err_status if err_status is not None else 429,
                    retry_after=getattr(rate_err, "retry_after", None),
                    text=err_text,
                    kind="chat",
                    key="chat",
                    title="chat",
                    executable=False,
                )
                status_txt = vex_budget.status_line()
                if on_status and status_txt:
                    try:
                        on_status(status_txt)
                    except Exception:
                        pass
        except Exception:
            limited = False
        if limited:
            try:
                import vex_ollama
                recent_local = recent_for_brain(history, n=LOCAL_HISTORY, budget=LOCAL_HISTORY_CHARS)
                local_messages = [{"role": "system", "content": local_persona_system(state, mind, pack)}]
                local_messages.extend(recent_local)
                local = vex_ollama.chat(local_messages, model=vex_ollama.DEFAULT_MODEL)
                if local.get("ok") and local.get("text"):
                    # Do not run cloud extract on a rate-limited turn (that would be another paid call).
                    out = _commit(str(local["text"]), "ollama-fallback", local.get("model"),
                                  tools_used, False, tool_results)
                    out["rate_limited"] = True
                    out["rate_status"] = status_txt
                    return out
            except Exception:
                pass
            out = _commit(_offline_line(), "offline-fallback", model_used, tools_used, False, tool_results)
            if limited:
                out["rate_limited"] = True
                out["rate_status"] = status_txt
            return out
        return _commit(_offline_line(), "offline-fallback", model_used, tools_used, False, tool_results)
    return _commit(final_text, "groq", model_used, tools_used, True, tool_results)


def compose_dream(state: dict[str, Any], mind: Any) -> str | None:
    """One short surreal dream via Groq. Returns None if offline or on error."""
    t0 = time.perf_counter()
    text = None
    error_class = ""
    status = None
    try:
        text = _compose_dream(state, mind)
    except OSError as exc:
        error_class = type(exc).__name__
        status = getattr(exc, "status", None)
        text = None
        try:
            import vex_budget
            if vex_budget.is_rate_limit(status=status, reason="rate_limited" if getattr(exc, "skipped", False) else ""):
                vex_budget.record_limit(
                    "groq", status=status or 429,
                    retry_after=getattr(exc, "retry_after", None),
                    kind="dream", key="dream", title="dream",
                    executable=False,
                )
        except Exception:
            pass
    try:
        import vex_perf
        used_cloud = bool(groq_key())
        vex_perf.log_latency(
            "dream_call",
            source="groq" if (text or used_cloud) else "offline",
            latency_ms=round((time.perf_counter() - t0) * 1000, 1),
            ok=bool(text),
            error_class=error_class or None,
            status=status,
        )
    except Exception:
        pass
    return text


def _compose_dream(state: dict[str, Any], mind: Any) -> str | None:
    """One short surreal dream via Groq. Returns None if offline or on error."""
    key = groq_key()
    if not key:
        return None
    import dreams as _dreams
    memories, concepts = _dreams._fragments(mind, limit=6)
    mems = "; ".join(memories) or "none yet"
    cons = ", ".join(concepts) or "none yet"
    name = (state or {}).get("name") or "Vex"
    pulse = ""
    try:
        import tools as _tools
        _h = _tools.cached_health()
        if _h:
            pulse = _tools.format_ticker(_h)
    except Exception:
        pulse = ""
    payload = {
        "temperature": 1.05,
        "max_tokens": 90,
        "messages": [
            {
                "role": "system",
                "content": (
                    f"You write a single short surreal dream for {name}, an original industrial "
                    "hovering hunter-machine desktop pet (gunmetal head-capsule, green lens eyes and chevron, cable-tentacles, radar). "
                    "Recombine the given memories, concepts, and any live laptop pulse into 1-2 sentences, under 180 characters. "
                    "First person, fragmentary, a little hungry. No media quotes, no APIs, no models, no keys."
                ),
            },
            {
                "role": "user",
                "content": f"memories: {mems}\nconcepts: {cons}" + (f"\nlive pulse: {pulse}" if pulse else ""),
            },
        ],
    }
    try:
        result, _model = _complete(payload, key, kind="dream")
        msg = (result.get("choices") or [{}])[0].get("message") or {}
        text = _assistant_text(msg)
        text = " ".join((text or "").split())
        if len(text) > 200:
            text = text[:197].rsplit(" ", 1)[0] + "…"
        return text or None
    except OSError:
        raise
    except Exception:
        return None


def compose_deep_dream(state, mind, health, summary, before, after, gains) -> str | None:
    """Longer CRT deep-dream via Groq. Nutrients are precomputed and must be quoted exactly."""
    key = groq_key()
    if not key:
        return None
    import dreams as _dreams
    metrics = _dreams.format_health(health)
    name = (state or {}).get("name") or "Vex"
    stage = (state or {}).get("stage") or "kit"
    gen = int((state or {}).get("generation") or 1)
    h0, h1 = float(before["hunger"]), float(after["hunger"])
    e0, e1 = float(before["energy"]), float(after["energy"])
    m0 = float(before.get("mood") or 0)
    b0 = float(before.get("bond") or 0)
    dh = float(gains.get("hunger") or 0)
    de = float(gains.get("energy") or 0)
    pot = float(gains.get("potency") or 0)
    yield_block = (
        "hunger {h0:.2f} -> {h1:.2f} ({dh:+.2f}); "
        "energy {e0:.2f} -> {e1:.2f} ({de:+.2f}); "
        "potency={pot:.3f}"
    ).format(h0=h0, h1=h1, dh=dh, e0=e0, e1=e1, de=de, pot=pot)
    nl = chr(10)
    sys_msg = (
        "You are {name}, an original cheeky hovering hunter-machine desktop pet "
        "(gunmetal head-capsule, green lens eyes and chevron, cable-tentacles, radar). Humming metal buddy, loyal to the owner. "
        "Write ONLY a deep-dream document, first person, under 280 words, monospaced CRT voice "
        "(you may use lines like SCAN //, >, and green-phosphor jargon). No media quotes, no APIs, no models, no keys."
        + nl
        + "Exact section order:" + nl
        + "1. A continuous surreal CRT dream sequence mashing the LIVE laptop metrics, current gauges, "
        + "GEN {gen} {stage}, and the prior interaction logs." + nl
        + "2. A NUTRIENT YIELD block that copies these exact figures and no others: {yield_block}. "
        + "Mention that diminishing returns apply and dreams cannot replace feeding. "
        + "If a delta is 0.00, say so honestly (already at or above the dream cap)." + nl
        + "3. Three concise learned insights for the next cycle." + nl
        + "4. One actionable upgrade request to the owner, one or two sentences." + nl
        + "Stay in character. Do not add a title card before SCAN unless it is the first line."
    ).format(name=name, gen=gen, stage=stage, yield_block=yield_block)
    user_msg = (
        "LIVE metrics (use these, not any stale numbers): {metrics}" + nl
        + "gauges now: hunger={h0:.2f} energy={e0:.2f} mood={m0:.2f} bond={b0:.2f} "
        + "stage={stage} generation={gen} sleeping={sleeping}" + nl
        + "MUST report nutrient yield exactly as: {yield_block}" + nl
        + "prior logs:" + nl + "{summary}"
    ).format(
        metrics=metrics, h0=h0, e0=e0, m0=m0, b0=b0, stage=stage, gen=gen,
        sleeping=bool((state or {}).get("sleeping")),
        yield_block=yield_block, summary=summary or "none yet",
    )
    payload = {
        "temperature": 0.95,
        "max_tokens": 1400,
        "reasoning_effort": "low",
        "messages": [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": user_msg},
        ],
    }
    try:
        result, _model = _complete(payload, key, kind="deep_dream")
        msg = (result.get("choices") or [{}])[0].get("message") or {}
        text = _assistant_text(msg)
        text = (text or "").strip()
        if not text:
            return None
        return _dreams._trim_words(text, 280)
    except Exception:
        return None

