"""Optional local brain via Ollama on localhost only.

Default model is qwen2.5:1.5b. On an i7-6500U with 8 GB RAM, that model
loads in about 1.0-1.2 GB, which still leaves room for Windows, Vex, and
optional voice. llama3.2:3b (about 2-2.5 GB) is a quality upgrade if the
wake phrase is off and you have the headroom; set local_brain.model in
vex_config.json to switch.

Used when no Groq key is present (and Ollama is reachable), or when the
operator says "Vex, local brain on". keep_alive is short; the model is
unloaded after a few idle minutes. If Ollama is missing, chat falls back
to the existing offline lines. No cloud calls are made from this module.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlparse

DEFAULT_MODEL = "qwen2.5:1.5b"
DEFAULT_HOST = "http://127.0.0.1:11434"
DEFAULT_KEEP_ALIVE = "2m"  # Batch 35: was 15s; cold reloads cost ~9 s on the laptop. Idle unload at 3 min stays.
IDLE_UNLOAD_S = 3 * 60
PROBE_TIMEOUT = 0.6
CHAT_TIMEOUT = 60.0
CLOUD_TIMEOUT = 90.0
KV_ENABLED = "local_brain_enabled"
SIGNIN_REASON = "signin_required"
SIGNIN_MESSAGE = "Run ollama signin to use cloud models"

_HOST_OVERRIDE: str | None = None
_enabled: bool | None = None
_last_used = 0.0
_reachable_until = 0.0
_reachable = False


def reset_for_tests() -> None:
    global _HOST_OVERRIDE, _enabled, _last_used, _reachable_until, _reachable
    _HOST_OVERRIDE = None
    _enabled = None
    _last_used = 0.0
    _reachable_until = 0.0
    _reachable = False


def _cfg() -> dict[str, Any]:
    try:
        import vex_config
        row = vex_config.load().get("local_brain") or {}
        return row if isinstance(row, dict) else {}
    except Exception:
        return {}


def _host() -> str:
    if _HOST_OVERRIDE:
        return _HOST_OVERRIDE.rstrip("/")
    raw = str(_cfg().get("host") or DEFAULT_HOST).strip().rstrip("/")
    return raw or DEFAULT_HOST


def model_name() -> str:
    return str(_cfg().get("model") or DEFAULT_MODEL).strip() or DEFAULT_MODEL


def keep_alive() -> str:
    return str(_cfg().get("keep_alive") or DEFAULT_KEEP_ALIVE).strip() or DEFAULT_KEEP_ALIVE


def _allowed_host(url: str) -> bool:
    """Localhost only. Never follow a configured host off this machine."""
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"}:
        return False
    return host in {"127.0.0.1", "localhost", "::1"}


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


def _default_store() -> Any | None:
    """Live (or test) memory store, so the kv flag is honored when no store is passed."""
    try:
        import vex_memory
        return vex_memory.get_store()
    except Exception:
        return None


def is_enabled(store: Any | None = None) -> bool:
    global _enabled
    if _enabled is not None:
        return bool(_enabled)
    st = store if store is not None else _default_store()
    val = _kv(st, KV_ENABLED, None)
    if val is None:
        try:
            val = bool(_cfg().get("enabled"))
        except Exception:
            val = False
    _enabled = bool(val)
    return _enabled


def set_enabled(on: bool, store: Any | None = None) -> bool:
    global _enabled
    _enabled = bool(on)
    _set_kv(store, KV_ENABLED, _enabled)
    if not _enabled:
        try:
            unload()
        except Exception:
            pass
    return _enabled


def _post(path: str, payload: dict[str, Any], *, timeout: float) -> dict[str, Any]:
    base = _host()
    url = base + path
    if not _allowed_host(url):
        return {"ok": False, "reason": "host_not_local"}
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            http_code = int(getattr(resp, "status", 200) or 200)
    except urllib.error.HTTPError as exc:
        raw = b""
        try:
            raw = exc.read() or b""
        except Exception:
            raw = b""
        retry_after = None
        try:
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
        except Exception:
            retry_after = None
        return _decode_error(raw, http=int(exc.code), retry_after=retry_after)
    except urllib.error.URLError:
        return {"ok": False, "reason": "unreachable"}
    except (TimeoutError, OSError):
        return {"ok": False, "reason": "unreachable"}
    return _decode_body(raw, http=http_code)


def _get(path: str, *, timeout: float) -> dict[str, Any]:
    base = _host()
    url = base + path
    if not _allowed_host(url):
        return {"ok": False, "reason": "host_not_local"}
    req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except (urllib.error.URLError, TimeoutError, OSError):
        return {"ok": False, "reason": "unreachable"}
    try:
        body = json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return {"ok": False, "reason": "bad_json"}
    if isinstance(body, dict):
        body["ok"] = True
        return body
    return {"ok": True, "data": body}


def is_cloud_model(name: str | None) -> bool:
    low = str(name or "").strip().lower()
    return low.endswith(":cloud") or low.endswith("-cloud") or ":cloud" in low


def signin_error_text(text: str) -> bool:
    """True when a local :cloud call failed because the operator is signed out.

    Official CLI wording (also seen through the local API) is:
    'You need to be signed in to Ollama to run Cloud models.'
    See docs.ollama.com/api/authentication.md and GitHub issue ollama/ollama#12827.
    """
    low = " ".join((text or "").lower().split())
    if not low:
        return False
    if "you need to be signed in to ollama to run cloud models" in low:
        return True
    if "signed in to ollama" in low and "cloud" in low:
        return True
    if "sign in" in low and "cloud" in low:
        return True
    if "signin" in low and "cloud" in low:
        return True
    return False


def _decode_error(raw: bytes, *, http: int, retry_after=None) -> dict[str, Any]:
    err = ""
    try:
        parsed = json.loads((raw or b"").decode("utf-8", errors="replace") or "null")
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, dict):
        err = str(parsed.get("error") or parsed.get("message") or "")
    if not err:
        err = (raw or b"").decode("utf-8", errors="replace").strip()[:400]
    try:
        import vex_budget
        if vex_budget.is_rate_limit(status=http, text=err):
            return {
                "ok": False, "reason": "rate_limited", "error": err, "http": http,
                "retry_after": retry_after, "message": "The model is rate-limited.",
            }
    except Exception:
        if http == 429:
            return {
                "ok": False, "reason": "rate_limited", "error": err, "http": http,
                "retry_after": retry_after, "message": "The model is rate-limited.",
            }
    if signin_error_text(err) or (http in {401, 403} and signin_error_text(err + " cloud")):
        return {"ok": False, "reason": SIGNIN_REASON, "error": err, "http": http, "message": SIGNIN_MESSAGE}
    # 401/403 on a cloud request without a clear message still means sign-in.
    if http in {401, 403}:
        return {"ok": False, "reason": SIGNIN_REASON, "error": err, "http": http, "message": SIGNIN_MESSAGE}
    return {"ok": False, "reason": f"http_{http}", "error": err, "http": http}


def _decode_body(raw: bytes, *, http: int = 200) -> dict[str, Any]:
    try:
        body = json.loads((raw or b"").decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return {"ok": False, "reason": "bad_json"}
    if not isinstance(body, dict):
        return {"ok": False, "reason": "bad_json"}
    err = str(body.get("error") or "")
    if err or http >= 400:
        classified = _decode_error(raw, http=http if http >= 400 else 400)
        if err and signin_error_text(err):
            return classified
        if http >= 400:
            return classified
        return {"ok": False, "reason": "upstream_error", "error": err, "message": err}
    body["ok"] = True
    return body


def is_reachable(*, force: bool = False) -> bool:
    global _reachable, _reachable_until
    now = time.time()
    if not force and now < _reachable_until:
        return _reachable
    result = _get("/api/tags", timeout=PROBE_TIMEOUT)
    _reachable = bool(result.get("ok"))
    _reachable_until = now + (30.0 if _reachable else 5.0)
    return _reachable


def should_use(store: Any | None = None, *, groq_available: bool | None = None) -> bool:
    """True when the local brain should handle this turn."""
    if is_enabled(store):
        return True
    if groq_available is None:
        try:
            import cloud
            groq_available = bool(cloud.groq_available())
        except Exception:
            groq_available = False
    if groq_available:
        return False
    return is_reachable()


def chat(messages: list[dict[str, str]], *, model: str | None = None,
         timeout: float | None = None) -> dict[str, Any]:
    """One non-streaming /api/chat call. Never logs message text."""
    global _last_used
    if not is_reachable():
        return {
            "ok": False,
            "reason": "unreachable",
            "message": "Ollama is not running on this PC.",
            "text": "",
        }
    chosen = model or model_name()
    payload = {
        "model": chosen,
        "messages": messages,
        "stream": False,
        "keep_alive": keep_alive(),
        "options": chat_options(num_predict=-1),  # no cap: drafts/code need room
    }
    wait = timeout
    if wait is None:
        wait = CLOUD_TIMEOUT if is_cloud_model(chosen) else CHAT_TIMEOUT
    result = _post("/api/chat", payload, timeout=wait)
    if not result.get("ok"):
        reason = result.get("reason") or "error"
        hint = "Ollama did not answer."
        if reason == "rate_limited" or (result.get("http") == 429):
            try:
                import vex_budget
                vex_budget.record_limit(
                    "ollama",
                    status=int(result.get("http") or 429),
                    retry_after=result.get("retry_after"),
                    text=str(result.get("error") or ""),
                    kind="ollama_cloud" if is_cloud_model(chosen) else "ollama",
                    key="ollama:" + chosen,
                    title="ollama " + chosen,
                    executable=False,
                )
            except Exception:
                pass
            # Cloud (paid) models: fall back immediately to local qwen. Do not replay the cloud call.
            if is_cloud_model(chosen) and chosen != DEFAULT_MODEL:
                local = chat(messages, model=DEFAULT_MODEL, timeout=CHAT_TIMEOUT)
                if local.get("ok"):
                    local["fallback"] = True
                    local["rate_limited"] = True
                    local["requested_model"] = chosen
                    try:
                        import vex_budget
                        local["rate_status"] = vex_budget.status_line()
                    except Exception:
                        pass
                    return local
            return {
                "ok": False, "reason": "rate_limited",
                "message": "The model is rate-limited.", "text": "", "model": chosen,
            }
        if reason == SIGNIN_REASON or signin_error_text(str(result.get("error") or result.get("message") or "")):
            return {
                "ok": False, "reason": SIGNIN_REASON, "message": SIGNIN_MESSAGE,
                "text": "", "model": chosen,
            }
        if reason in {"unreachable", "http_404"}:
            hint = "Ollama is not installed or not running. See README for install steps."
        return {"ok": False, "reason": reason, "message": hint, "text": "", "model": chosen}
    msg = result.get("message") or {}
    text = ""
    if isinstance(msg, dict):
        text = str(msg.get("content") or "").strip()
    if not text:
        text = str(result.get("response") or "").strip()
    if not text:
        return {"ok": False, "reason": "empty", "message": "The local model returned an empty reply.", "text": ""}
    _last_used = time.time()
    return {"ok": True, "text": text, "model": chosen, "source": "ollama"}


def chat_with_fallback(messages: list[dict[str, str]], *, model: str,
                       fallback: str | None = None,
                       timeout: float | None = None) -> dict[str, Any]:
    """Try model (often a :cloud name). If signed out, try a local fallback."""
    primary = (model or "").strip() or model_name()
    result = chat(messages, model=primary, timeout=timeout)
    if result.get("ok"):
        return result
    if result.get("reason") not in {SIGNIN_REASON, "rate_limited"}:
        return result
    alt = (fallback or "").strip()
    if alt and alt != primary:
        local = chat(messages, model=alt, timeout=timeout)
        if local.get("ok"):
            local["fallback"] = True
            local["requested_model"] = primary
            if result.get("reason") == SIGNIN_REASON:
                local["signin_required"] = True
                local["note"] = SIGNIN_MESSAGE
            else:
                local["rate_limited"] = True
            return local
    result["message"] = SIGNIN_MESSAGE
    return result


def unload(model: str | None = None) -> dict[str, Any]:
    chosen = model or model_name()
    result = _post("/api/generate", {"model": chosen, "prompt": "", "keep_alive": 0}, timeout=5.0)
    return {"ok": bool(result.get("ok") or result.get("reason") == "unreachable"), "reason": result.get("reason")}


def maybe_unload(now: float | None = None, *, background: bool = True) -> bool:
    """Unload once after IDLE_UNLOAD_S of local-brain idleness.

    Batch 35 fix: this used to fire every plugin tick (5 s) forever once the idle
    window passed, unloading the model under any other caller and doing a blocking
    HTTP POST on the Tk thread. Now it resets _last_used and posts off-thread.
    """
    global _last_used
    ts = time.time() if now is None else now
    if _last_used and (ts - _last_used) >= IDLE_UNLOAD_S:
        _last_used = 0.0
        if background:
            import threading
            threading.Thread(target=unload, name="vex-ollama-unload", daemon=True).start()
        else:
            unload()
        return True
    return False


def status_line(store: Any | None = None) -> str:
    on = is_enabled(store)
    reach = is_reachable()
    name = model_name()
    if on and reach:
        return f"Local brain on · {name} via Ollama"
    if on and not reach:
        return f"Local brain on, but Ollama is not running (want {name} at {_host()})."
    if reach:
        return f"Local brain off · Ollama is running ({name} available if you turn it on, or if there is no cloud key)."
    return "Local brain off · Ollama is not installed or not running."


def install_hint() -> str:
    return (
        "To use the local brain: install Ollama from https://ollama.com/download , "
        f"then run: ollama pull {model_name()}. Keep it on this PC only "
        f"(it should listen at {DEFAULT_HOST}). Then say: Vex, local brain on."
    )


# ---------------------------------------------------------------------------
# Batch 35: speed (streaming, tuned options), embeddings, model presence
# ---------------------------------------------------------------------------

CHAT_NUM_PREDICT = 160     # short-answer cap for chat bubbles (~2-4 sentences)
_TAGS_CACHE: dict[str, Any] = {"at": 0.0, "names": set()}
TAGS_TTL = 60.0


def chat_options(*, num_predict: int | None = None) -> dict[str, Any]:
    """Options used for every local chat. num_thread only if configured (Ollama picks physical cores)."""
    cfg = _cfg()
    opts: dict[str, Any] = {"num_ctx": int(cfg.get("num_ctx") or 2048), "temperature": 0.8}
    try:
        nt = int(cfg.get("num_thread") or 0)
    except (TypeError, ValueError):
        nt = 0
    if nt > 0:
        opts["num_thread"] = nt
    npred = num_predict if num_predict is not None else cfg.get("num_predict", CHAT_NUM_PREDICT)
    try:
        if int(npred) > 0:
            opts["num_predict"] = int(npred)
    except (TypeError, ValueError):
        pass
    return opts


def has_model(name: str, *, force: bool = False) -> bool:
    """True if `name` (or name:latest) is installed locally. Cached 60 s. Never pulls."""
    now = time.time()
    if force or now - float(_TAGS_CACHE.get("at") or 0) > TAGS_TTL:
        r = _get("/api/tags", timeout=PROBE_TIMEOUT * 3)
        names: set[str] = set()
        if r.get("ok"):
            for m in r.get("models") or []:
                n = str(m.get("name") or m.get("model") or "")
                if n:
                    names.add(n)
                    if n.endswith(":latest"):
                        names.add(n[:-7])
        _TAGS_CACHE.update(at=now, names=names)
    want = str(name or "").strip()
    return bool(want) and (want in _TAGS_CACHE["names"] or (want + ":latest") in _TAGS_CACHE["names"])


def embed(texts: list[str], *, model: str, keep_alive: str = "20s",
          timeout: float = 20.0) -> dict[str, Any]:
    """POST /api/embed on localhost. Returns {ok, embeddings}. Never logs text."""
    if not texts:
        return {"ok": True, "embeddings": []}
    if is_cloud_model(model):
        return {"ok": False, "reason": "cloud_model_refused"}
    r = _post("/api/embed", {"model": model, "input": list(texts), "keep_alive": keep_alive,
                             "truncate": True}, timeout=timeout)
    if not r.get("ok"):
        return {"ok": False, "reason": r.get("reason") or "error"}
    embs = r.get("embeddings")
    if not isinstance(embs, list) or len(embs) != len(texts):
        return {"ok": False, "reason": "bad_embeddings"}
    return {"ok": True, "embeddings": embs}


def chat_stream(messages: list[dict[str, str]], *, model: str | None = None,
                on_token: Any = None, timeout: float | None = None,
                options: dict[str, Any] | None = None) -> dict[str, Any]:
    """Streaming /api/chat. Calls on_token(text_so_far) as tokens arrive (from the
    calling thread; the caller marshals to Tk). Returns the chat() result shape plus
    ttfw_s / tok_s. Local models only: cloud names go through chat()."""
    global _last_used
    chosen = model or model_name()
    if is_cloud_model(chosen):
        return chat(messages, model=chosen, timeout=timeout)
    if not is_reachable():
        return chat(messages, model=chosen, timeout=timeout)  # same unreachable handling as before
    url = _host() + "/api/chat"
    if not _allowed_host(url):
        return {"ok": False, "reason": "host_not_local", "text": ""}
    body = {"model": chosen, "messages": messages, "stream": True,
            "keep_alive": keep_alive(), "options": options or chat_options()}
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    first = None
    parts: list[str] = []
    final: dict[str, Any] = {}
    try:
        with urllib.request.urlopen(req, timeout=timeout or CHAT_TIMEOUT) as resp:
            for raw in resp:
                if not raw.strip():
                    continue
                try:
                    d = json.loads(raw.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                if d.get("error"):
                    return {"ok": False, "reason": "error", "message": "Ollama did not answer.", "text": ""}
                piece = str((d.get("message") or {}).get("content") or "")
                if piece:
                    parts.append(piece)
                    if first is None and piece.strip():
                        first = time.perf_counter() - t0
                    if on_token is not None:
                        try:
                            on_token("".join(parts))
                        except Exception:
                            pass
                if d.get("done"):
                    final = d
                    break
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read() or b""
        except Exception:
            raw = b""
        err = _decode_error(raw, http=int(exc.code))
        return {"ok": False, "reason": err.get("reason") or "error", "message": "Ollama did not answer.", "text": ""}
    except (urllib.error.URLError, TimeoutError, OSError):
        if parts:
            text = "".join(parts).strip()
            _last_used = time.time()
            return {"ok": True, "text": text, "model": chosen, "source": "ollama", "partial": True}
        return {"ok": False, "reason": "unreachable", "message": "Ollama did not answer.", "text": ""}
    text = "".join(parts).strip()
    if not text:
        return {"ok": False, "reason": "empty", "message": "The local model returned an empty reply.", "text": ""}
    _last_used = time.time()
    ec = int(final.get("eval_count") or 0)
    ed = float(final.get("eval_duration") or 0) / 1e9
    return {"ok": True, "text": text, "model": chosen, "source": "ollama",
            "ttfw_s": round(first or 0.0, 2), "tok_s": round(ec / ed, 2) if ec and ed else 0.0,
            "truncated": final.get("done_reason") == "length"}
