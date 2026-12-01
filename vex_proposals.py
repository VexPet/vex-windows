"""Code-change proposals that only the operator can approve.

Vex (the Groq brain, plus diagnostics/feedback signals) may draft a proposal.
He cannot approve it. Approval requires a user command or a UI click, and
the phone POST also requires a one-time approval nonce. Guardrails in this
file are not themselves editable via proposals.
"""
from __future__ import annotations

import ast
import difflib
import hashlib
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

MAX_PENDING = 3  # unused legacy alias; code cap is MAX_PENDING_CODE
MAX_PENDING_CODE = 10
MAX_PENDING_IDEA = 10
MAX_CHANGED_LINES = 300
STATUSES = ("pending", "approved", "denied", "applied", "failed", "rolled_back")

PROTECTED_NAMES = {
    "vex_proposals.py",
    "vex_execution.py",
    "vex_audit.py",
    "vex_memory.py",
    "vex_crypto_gcm.py",
    "watchdog.ps1",
    "watchdog.vbs",
    "launch.bat",
    "SECURITY.md",
    "rollback_batch02.ps1", "rollback_batch03.ps1", "rollback_batch04.ps1",
    "rollback_batch05.ps1", "rollback_batch06.ps1", "rollback_batch07.ps1",
    "rollback_batch08.ps1", "rollback_batch09.ps1",
    "VexLaunch.vbs",
}

FORBIDDEN_REGEX = [
    r"\bsubprocess\b",
    r"os\.system\b",
    r"os\.popen\b",
    r"\beval\s*\(",
    r"\bexec\s*\(",
    r"\bctypes\b",
    r"socket\.socket",
    r"HTTPServer",
    r"ThreadingHTTPServer",
    r"https?://",
    r"pip install",
    r"ALLOWLIST",
    r"modify_own_safeguards",
    r"modify_security_permissions",
    r"CryptProtectData",
    r"BCrypt",
    r"quit\.flag",
]

FORBIDDEN_IMPORTS = {"subprocess", "ctypes", "socket"}


def app_dir() -> Path:
    return Path(__file__).resolve().parent


def _store(store: Any | None = None):
    if store is not None:
        return store
    import vex_memory
    return vex_memory.get_store()


def _load(store: Any | None = None) -> dict[str, Any]:
    raw = _store(store).get_kv("proposals") or {}
    if not isinstance(raw, dict):
        raw = {}
    raw.setdefault("items", [])
    raw.setdefault("nonce", "")
    return raw


def _save(data: dict[str, Any], store: Any | None = None) -> None:
    _store(store).set_kv("proposals", data)


def _audit(action: str, ok: bool = True, detail: str = "") -> None:
    try:
        import vex_audit
        vex_audit.append("proposal", action, ok=ok, detail=detail[:200], actor="operator")
    except Exception:
        pass


def new_nonce(store: Any | None = None) -> str:
    data = _load(store)
    data["nonce"] = secrets.token_urlsafe(18)
    _save(data, store)
    return data["nonce"]


def current_nonce(store: Any | None = None) -> str:
    data = _load(store)
    if not data.get("nonce"):
        return new_nonce(store)
    return str(data["nonce"])


def implementation_reason(item: dict[str, Any] | None,
                          store: Any | None = None) -> str:
    """Idea-card note: show the child's actual failure, not just 'filed as'."""
    if not item:
        return ""
    child_id = str(item.get("implementation_id") or "").strip()
    if child_id:
        child = get(child_id, store)
        if child:
            st = str(child.get("status") or "")
            note = (child.get("note") or "").strip()
            if st == "failed":
                return f"#{child_id} failed: {note}" if note else f"#{child_id} failed"
            if st == "applied":
                return f"#{child_id} applied"
            if st == "rolled_back":
                return f"#{child_id} rolled back" + (f": {note}" if note else "")
            if st == "pending":
                return f"implementation filed as #{child_id} (pending approval)"
            if st in {"denied", "approved"}:
                return f"implementation filed as #{child_id} ({st})"
    return (item.get("note") or "").strip()


def present_item(item: dict[str, Any], store: Any | None = None) -> dict[str, Any]:
    """Copy used by the panel and PWA. Ideas surface the child's failure reason."""
    out = dict(item)
    if is_idea(out) or out.get("implementation_id"):
        reason = implementation_reason(out, store)
        if reason:
            out["note"] = reason
    return out


def list_proposals(store: Any | None = None, status: str | None = None,
                   include_failed: bool = True) -> list[dict[str, Any]]:
    items = list(_load(store).get("items") or [])
    if status:
        items = [i for i in items if i.get("status") == status]
    if not include_failed:
        items = [i for i in items if i.get("status") != "failed"]
    return [present_item(i, store) for i in items]


def failed_count(store: Any | None = None) -> int:
    return sum(1 for i in (_load(store).get("items") or []) if i.get("status") == "failed")


def pending_proposals(store: Any | None = None) -> list[dict[str, Any]]:
    """Pending items only. Failed, denied, applied, and approved are excluded."""
    return [i for i in list_proposals(store, status="pending", include_failed=False)
            if (i.get("status") or "") == "pending"]


def approve_all_prompt(count: int) -> str:
    n = max(0, int(count))
    noun = "proposal" if n == 1 else "proposals"
    return f"Approve and apply {n} {noun}?"


def compose_edit_text(*, path: str = "", search: str = "", replace: str = "",
                      edits: str = "", diff: str = "") -> str:
    """Join search/replace blocks and/or a unified diff into one editor payload."""
    chunks: list[str] = []
    if (edits or "").strip():
        chunks.append(str(edits).strip())
    if (search or "").strip() or (replace or "").strip():
        fname = (path or "").strip() or "FILE"
        chunks.append(
            f"FILE: {fname}\n<<<<<<< SEARCH\n{search or ''}\n=======\n{replace or ''}\n>>>>>>> REPLACE\n"
        )
    if (diff or "").strip():
        chunks.append(str(diff).strip())
    return "\n\n".join(chunks).strip()


def file_from_brain(title: str, rationale: str = "", *,
                    diff: str = "", path: str = "", search: str = "",
                    replace: str = "", edits: str = "",
                    risk: str = "low", test_plan: str = "",
                    source: str = "brain", store: Any | None = None,
                    root: Path | None = None, parent_id: str = "") -> dict[str, Any]:
    """Grounded wrapper used by the chat tool.

    Accepts a unified diff or search/replace blocks (optionally with a target
    file), converts them against the live tree, dry-runs, and files a pending
    proposal. Never approves or applies. Returns ok only when a real id exists.
    """
    title = (title or "").strip() or "untitled"
    rationale = (rationale or title).strip()
    raw = compose_edit_text(path=path, search=search, replace=replace, edits=edits, diff=diff)
    unified = ""
    if raw:
        converted = reply_to_diff(raw, root=root)
        if not converted.get("ok"):
            reason = str(converted.get("reason") or "could not turn that into a usable diff")
            record_last_error("draft", reason)
            return {"ok": False, "reason": reason}
        unified = str(converted.get("diff") or "")
        if not unified.strip():
            reason = "the edit produced an empty diff"
            record_last_error("draft", reason)
            return {"ok": False, "reason": reason}
    result = draft(
        title, rationale, unified,
        risk=risk or "low", test_plan=test_plan or "",
        source=source or "brain", store=store, allow_idea=not bool(unified),
        root=root,
    )
    item = result.get("item") if isinstance(result.get("item"), dict) else {}
    pid = str((item or {}).get("id") or "")
    if result.get("ok") and not pid:
        return {"ok": False, "reason": "the filing call did not return a proposal id"}
    if result.get("ok") and pid and (parent_id or "").strip():
        parent = str(parent_id).strip()
        _patch_item(pid, {"parent_id": parent}, store)
        idea = get(parent, store)
        if idea:
            _patch_item(parent, {
                "implementation_id": pid,
                "note": f"implementation filed as #{pid} (pending approval)",
            }, store)
        result["item"] = get(pid, store) or item
    return result


def get(pid: str, store: Any | None = None) -> dict[str, Any] | None:
    pid = str(pid or "").strip()
    for item in (_load(store).get("items") or []):
        if str(item.get("id")) == pid or str(item.get("id")).startswith(pid):
            return item
    return None


def proposal_stats(store: Any | None = None) -> dict[str, int]:
    stats = (_load(store).get("stats") or {})
    return {
        "ok": int(stats.get("ok") or 0),
        "fail": int(stats.get("fail") or 0),
    }


def _record_proposal_stat(ok: bool, store: Any | None = None) -> None:
    data = _load(store)
    stats = data.setdefault("stats", {"ok": 0, "fail": 0})
    key = "ok" if ok else "fail"
    stats[key] = int(stats.get(key) or 0) + 1
    data["stats"] = stats
    _save(data, store)


_LAST_ERROR_OVERRIDE: Path | None = None


def last_error_path() -> Path:
    if _LAST_ERROR_OVERRIDE is not None:
        return Path(_LAST_ERROR_OVERRIDE)
    try:
        import state as st
        return st.save_dir() / "last_error.json"
    except Exception:
        return app_dir() / "last_error.json"


def record_last_error(where: str, reason: str, **extra: Any) -> None:
    payload = {
        "at": time.time(),
        "where": (where or "unknown")[:64],
        "reason": (reason or "")[:400],
    }
    if extra.get("proposal_id"):
        payload["proposal_id"] = str(extra["proposal_id"])[:16]
    if extra.get("summary"):
        payload["summary"] = str(extra["summary"])[:400]
    if extra.get("step"):
        payload["step"] = str(extra["step"])[:64]
    if extra.get("detail"):
        payload["detail"] = str(extra["detail"])[-800:]
    try:
        path = last_error_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(__import__("json").dumps(payload, ensure_ascii=False) + "\n",
                        encoding="utf-8")
    except Exception:
        pass


def get_last_error() -> dict[str, Any] | None:
    path = last_error_path()
    try:
        raw = __import__("json").loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(raw, dict) or not (raw.get("reason") or raw.get("where")):
        return None
    return raw


def recent_apply_failure() -> dict[str, Any] | None:
    """Last apply/test failure, if any, for brain context and the chat line."""
    err = get_last_error()
    if not err:
        return None
    where = str(err.get("where") or "")
    if where not in {"apply", "apply_tests", "apply_failed"}:
        return None
    summary = str(err.get("summary") or err.get("reason") or "").strip()
    if not summary:
        return None
    return {
        "id": str(err.get("proposal_id") or ""),
        "summary": summary[:240],
        "where": where,
        "at": err.get("at"),
    }


SOURCE_MAX_LINES = 400
SOURCE_MAX_CHARS = 40_000
SOURCE_SUFFIXES = {".py", ".md", ".txt", ".html", ".css", ".js", ".json"}
SOURCE_DENIED_NAMES = {
    "phone_token.json", "phone_url.txt", "vex_memory.sqlite",
    "pet.lock", "quit.flag", "show.flag",
}


def resolve_app_source(rel: str, root: Path | None = None) -> dict[str, Any]:
    """Resolve a path to a readable app-folder source file, or a reason."""
    root = Path(root) if root else app_dir()
    raw = (rel or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or raw.startswith("~"):
        return {"ok": False, "reason": "unknown target file: path must be a file in the app folder"}
    path = _diff_path(raw)
    if not path or ".." in Path(path).parts or path.startswith("/"):
        return {"ok": False, "reason": "unknown target file: illegal path"}
    name = Path(path).name
    if name in SOURCE_DENIED_NAMES or name.endswith(".dpapi") or name.endswith(".sqlite"):
        return {"ok": False, "reason": f"unknown target file: {name} is not readable source"}
    suffix = Path(path).suffix.lower()
    if suffix not in SOURCE_SUFFIXES:
        return {"ok": False, "reason": f"unknown target file: {name} is not a readable source type"}
    dest = (root / path)
    try:
        resolved = dest.resolve()
        if not str(resolved).startswith(str(root.resolve())):
            return {"ok": False, "reason": "unknown target file: path escapes the app folder"}
    except OSError:
        return {"ok": False, "reason": "unknown target file: cannot resolve path"}
    if not resolved.is_file():
        return {"ok": False, "reason": f"unknown target file: {path} does not exist"}
    return {"ok": True, "path": path, "resolved": resolved}


def read_app_source(rel: str, start: int = 1, end: int = 0,
                    root: Path | None = None) -> dict[str, Any]:
    """Read current text of an app-folder file, with optional 1-based line range."""
    found = resolve_app_source(rel, root=root)
    if not found.get("ok"):
        return found
    path = str(found["path"])
    resolved: Path = found["resolved"]
    try:
        text = resolved.read_bytes().decode("utf-8")
    except Exception as exc:
        return {"ok": False, "reason": f"could not read {path}: {type(exc).__name__}"}
    lines = text.splitlines()
    total = len(lines)
    try:
        start_i = int(start or 1)
    except (TypeError, ValueError):
        start_i = 1
    try:
        end_i = int(end or 0)
    except (TypeError, ValueError):
        end_i = 0
    if start_i < 1:
        start_i = 1
    if end_i < 1 or end_i > total:
        end_i = total
    if end_i < start_i:
        end_i = start_i
    if (end_i - start_i + 1) > SOURCE_MAX_LINES:
        end_i = start_i + SOURCE_MAX_LINES - 1
        if end_i > total:
            end_i = total
    chunk_lines = lines[start_i - 1:end_i]
    numbered = [f"{start_i + i:4d}|{ln}" for i, ln in enumerate(chunk_lines)]
    body = "\n".join(numbered)
    truncated = False
    if len(body) > SOURCE_MAX_CHARS:
        body = body[:SOURCE_MAX_CHARS]
        truncated = True
    if end_i < total:
        truncated = True
    return {
        "ok": True,
        "path": path,
        "start": start_i,
        "end": end_i,
        "total": total,
        "text": body,
        "truncated": truncated,
    }


def list_app_sources(root: Path | None = None) -> list[str]:
    root = Path(root) if root else app_dir()
    names: list[str] = []
    try:
        for path in sorted(root.iterdir()):
            if not path.is_file():
                continue
            if path.suffix.lower() not in SOURCE_SUFFIXES:
                continue
            if path.name in SOURCE_DENIED_NAMES:
                continue
            names.append(path.name)
    except OSError:
        pass
    return names


def guess_target_files(item: dict[str, Any] | None, root: Path | None = None) -> list[str]:
    """Pick existing app files mentioned in a proposal, plus content/keyword matches."""
    root = Path(root) if root else app_dir()
    available = {n.lower(): n for n in list_app_sources(root)}
    found: list[str] = []
    skip_auto = {"test_core.py", "vex_selftest.py", "CHANGELOG_BATCHES.md", "cloud.py", "phone_link.py"}

    def add(name: str, explicit: bool = False) -> None:
        key = Path(str(name or "")).name.lower()
        real = available.get(key)
        if not real or real in found or real in PROTECTED_NAMES:
            return
        if (not explicit) and real in skip_auto:
            return
        found.append(real)

    for rel in (item or {}).get("files") or []:
        add(str(rel), explicit=True)
    blob = proposal_query(item)
    low = blob.lower()
    for key, real in available.items():
        if key in low or Path(real).stem.lower() in low:
            add(real, explicit=True)
    for tokens, names in _QUERY_FILE_HINTS:
        if any(tok in low for tok in tokens):
            for name in names:
                add(name)
    scored = _score_sources_for_query(blob, root)
    for name, _score in scored:
        add(name)
        if len(found) >= 4:
            break
    return found[:4]


_QUERY_STOP = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "when", "then", "than",
    "into", "your", "you", "are", "was", "were", "will", "not", "but", "can",
    "may", "should", "about", "after", "before", "idea", "add", "added",
    "implement", "implementation", "feature", "support", "please", "just",
    "only", "also", "using", "use", "used", "via", "onto", "onto", "into",
    "a", "an", "of", "to", "in", "on", "or", "if", "it", "as", "by", "be",
    "is", "at", "we", "they", "them", "our", "his", "her", "its", "their",
    "approved", "proposal", "change", "make", "need", "needs", "able",
})

# Hint tokens that should pull in likely modules even when the idea
# never names a file (e.g. "CPU >80% whisper a reminder").
_QUERY_FILE_HINTS: list[tuple[tuple[str, ...], tuple[str, ...]]] = [
    (("cpu", "processor", "loadavg", "laptop", "health", "ram", "battery"),
     ("tools.py", "vex_diagnostics.py", "vex_governor.py", "vex_commands.py")),
    (("nudge", "nudges", "whisper", "reminder", "reminders", "suggest",
      "suggestion", "suggestions", "nag", "cadence"),
     ("vex_governor.py", "vex_commands.py", "tools.py", "pet.py", "vex_triggers.py")),
    (("mood", "tone", "snark", "affection", "personality"),
     ("vex_governor.py", "vex_feedback.py", "learn.py")),
    (("memory", "snapshot", "snapshots", "remember"),
     ("vex_memory.py", "vex_intelligence.py", "vex_commands.py")),
    (("swim", "glide", "stroke", "damping", "movement", "locomotion"),
     ("vex_movement.py", "vex_config.py", "vex_play.py")),
    (("trigger", "triggers", "phrase", "command", "protocol", "eyes", "eye"),
     ("vex_triggers.py", "vex_commands.py", "vex_movement.py", "pet.py")),
]


def proposal_query(item: dict[str, Any] | None) -> str:
    return " ".join([
        str((item or {}).get("title") or ""),
        str((item or {}).get("rationale") or ""),
        str((item or {}).get("test_plan") or ""),
    ])


def query_tokens(text: str) -> list[str]:
    toks: list[str] = []
    for raw in re.findall(r"[A-Za-z][A-Za-z0-9_]{2,}", text or ""):
        word = raw.lower()
        if word in _QUERY_STOP or word in toks:
            continue
        toks.append(word)
    return toks


def _score_sources_for_query(query: str, root: Path | None = None) -> list[tuple[str, int]]:
    root = Path(root) if root else app_dir()
    tokens = query_tokens(query)
    if not tokens:
        return []
    scored: list[tuple[str, int]] = []
    for name in list_app_sources(root):
        if name in PROTECTED_NAMES:
            continue
        src = resolve_app_source(name, root=root)
        if not src.get("ok"):
            continue
        try:
            text = Path(src["resolved"]).read_bytes().decode("utf-8", errors="replace").lower()
        except Exception:
            continue
        score = 0
        for tok in tokens:
            count = text.count(tok)
            if count:
                score += min(count, 8)
        if score:
            scored.append((name, score))
    scored.sort(key=lambda row: (-row[1], row[0]))
    return scored




def source_bundle(paths: list[str], root: Path | None = None) -> str:
    parts: list[str] = []
    for rel in paths:
        src = read_app_source(rel, root=root)
        if not src.get("ok"):
            continue
        flag = " (truncated)" if src.get("truncated") else ""
        parts.append(
            f"----- {src['path']} lines {src['start']}-{src['end']} of {src['total']}{flag} -----\n"
            + str(src.get("text") or "")
        )
    return "\n\n".join(parts)

def relevant_source_bundle(paths: list[str], query: str = "",
                           root: Path | None = None,
                           max_lines: int = 250,
                           max_total_chars: int = 24_000) -> str:
    """Numbered excerpts, with keyword windows for long files."""
    tokens = query_tokens(query)
    parts: list[str] = []
    used = 0
    for rel in paths:
        src = read_relevant_source(rel, tokens=tokens, root=root, max_lines=max_lines)
        if not src.get("ok"):
            continue
        text = str(src.get("text") or "")
        if used and used + len(text) > max_total_chars:
            break
        flag = " (truncated)" if src.get("truncated") else ""
        ranges = src.get("ranges") or f"{src.get('start')}-{src.get('end')}"
        block = (
            "----- " + str(src["path"]) + " lines " + str(ranges)
            + " of " + str(src["total"]) + flag + " -----\n"
            + text
        )
        parts.append(block)
        used += len(block)
        if used >= max_total_chars:
            break
    return "\n\n".join(parts)


def read_relevant_source(rel: str, tokens: list[str] | None = None,
                         root: Path | None = None,
                         max_lines: int = 250) -> dict[str, Any]:
    found = resolve_app_source(rel, root=root)
    if not found.get("ok"):
        return found
    path = str(found["path"])
    resolved: Path = found["resolved"]
    try:
        raw = resolved.read_bytes().decode("utf-8")
    except Exception as exc:
        return {"ok": False, "reason": f"could not read {path}: {type(exc).__name__}"}
    lines = raw.splitlines()
    total = len(lines)
    if total <= max_lines:
        return {
            "ok": True, "path": path, "start": 1, "end": total, "total": total,
            "text": "\n".join(lines), "truncated": False,
            "ranges": f"1-{total}",
        }
    keep: set[int] = set(range(min(40, total)))  # imports / header
    pad = 20
    for tok in tokens or []:
        if not tok:
            continue
        low_tok = tok.lower()
        for i, ln in enumerate(lines):
            if low_tok in ln.lower():
                for j in range(max(0, i - pad), min(total, i + pad + 1)):
                    keep.add(j)
    # If keywords missed, still keep the tail so callers see recent helpers.
    if len(keep) < 120:
        keep.update(range(max(0, total - 80), total))
    ordered = sorted(keep)[:max_lines]
    chunks: list[str] = []
    ranges: list[str] = []
    run: list[int] = []
    def flush() -> None:
        if not run:
            return
        ranges.append(f"{run[0] + 1}-{run[-1] + 1}")
        if chunks:
            chunks.append("...")
        for idx in run:
            chunks.append(lines[idx])
        run.clear()
    for idx in ordered:
        if run and idx != run[-1] + 1:
            flush()
        run.append(idx)
    flush()
    return {
        "ok": True, "path": path, "start": ordered[0] + 1 if ordered else 1,
        "end": (ordered[-1] + 1) if ordered else 0, "total": total,
        "text": "\n".join(chunks), "truncated": True,
        "ranges": ",".join(ranges),
    }


def _strip_copied_line_numbers(text: str) -> str:
    """Drop prompt line-number prefixes the model copied into OLD/NEW.

    Handles Batch 13's padded `  12|code` ruler, mixed blocks where only some
    lines kept the ruler, and the common `12: code` rewrite. Lines without
    a ruler are left unchanged. Never treats this as a fuzzy content match.
    """
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = raw.split("\n")
    nonempty = [ln for ln in lines if ln.strip()]
    if not nonempty:
        return raw
    pipe_re = re.compile(r"^[ ]{0,8}\d+\|")
    pipe_sp_re = re.compile(r"^[ ]{0,8}\d+[ ]*\|[ ]?")
    colon_re = re.compile(r"^[ ]{0,8}\d+:[ ]?")
    pipe_n = sum(1 for ln in nonempty if pipe_re.match(ln) or pipe_sp_re.match(ln))
    colon_n = sum(1 for ln in nonempty if colon_re.match(ln))
    n = len(nonempty)

    def _strip_pipe(ln: str) -> str:
        if pipe_re.match(ln):
            return pipe_re.sub("", ln, count=1)
        if pipe_sp_re.match(ln):
            return pipe_sp_re.sub("", ln, count=1)
        return ln

    # Our own ruler (`  12|`) is stripped per-line even in mixed blocks.
    if pipe_n:
        return "\n".join(_strip_pipe(ln) for ln in lines)
    # Colon rulers are stripped only when they clearly dominate the block,
    # so a real source line like `timeout: 12` is not eaten.
    if colon_n == n or (colon_n >= 2 and colon_n * 3 >= n * 2):
        return "\n".join(colon_re.sub("", ln, count=1) if colon_re.match(ln) else ln
                         for ln in lines)
    return raw


def _normalize_edit_path(rel: str, root: Path | None = None) -> str:
    """Accept 'vex triggers.py' as vex_triggers.py when that file exists."""
    path = _diff_path(rel)
    found = resolve_app_source(path, root=root)
    if found.get("ok"):
        return str(found.get("path") or path)
    alt = path.replace(" ", "_")
    if alt != path:
        found = resolve_app_source(alt, root=root)
        if found.get("ok"):
            return str(found.get("path") or alt)
    return path


def _line_offsets(text: str) -> list[int]:
    offs = [0]
    start = 0
    while True:
        i = text.find("\n", start)
        if i < 0:
            break
        offs.append(i + 1)
        start = i + 1
    return offs


def _looks_like_placeholder(text: str) -> bool:
    """Reject invented snippets (ellipsis / 'existing ...' stubs)."""
    raw = text or ""
    ellipsis = chr(0x2026)
    if ellipsis in raw:
        return True
    for ln in raw.splitlines():
        s = ln.strip()
        if s in {"...", "....", "# ...", "#..."}:
            return True
        if s.startswith("#") and "existing" in s.lower() and (
            "..." in s or ellipsis in s
        ):
            return True
    return False


def find_unique_snippet(hay: str, needle: str) -> dict[str, Any]:
    """Locate a unique snippet in hay.

    Exact substring first (with trailing-newline flexibility), then a
    unique trailing-whitespace-normalized line-sequence match. Never fuzzy:
    two normalized hits are rejected as ambiguous.
    """
    hay = (hay or "").replace("\r\n", "\n").replace("\r", "\n")
    needle = (needle or "").replace("\r\n", "\n").replace("\r", "\n")
    if not needle.strip():
        return {"ok": False, "reason": "not found", "count": 0}
    count = hay.count(needle)
    old = needle
    if count == 0 and needle.endswith("\n") and hay.count(needle[:-1]) == 1:
        old = needle[:-1]
        count = 1
    elif count == 0 and (not needle.endswith("\n")) and hay.count(needle + "\n") == 1:
        old = needle + "\n"
        count = 1
    if count == 1:
        return {"ok": True, "old": old, "count": 1, "how": "exact"}
    if count > 1:
        return {"ok": False, "reason": "not unique", "count": count}
    hay_lines = hay.split("\n")
    needle_lines = needle.split("\n")
    if needle_lines and needle_lines[-1] == "":
        needle_lines = needle_lines[:-1]
    if not needle_lines or not any(ln.strip() for ln in needle_lines):
        return {"ok": False, "reason": "not found", "count": 0}
    norm_hay = [ln.rstrip() for ln in hay_lines]
    norm_n = [ln.rstrip() for ln in needle_lines]
    nlen = len(norm_n)
    hits: list[int] = []
    for i in range(0, len(norm_hay) - nlen + 1):
        if norm_hay[i:i + nlen] == norm_n:
            hits.append(i)
    if len(hits) > 1:
        return {"ok": False, "reason": "not unique", "count": len(hits)}
    if not hits:
        return {"ok": False, "reason": "not found", "count": 0}
    i = hits[0]
    offs = _line_offsets(hay)
    start = offs[i] if i < len(offs) else len(hay)
    end_line = i + nlen
    if end_line < len(offs):
        end = offs[end_line]
    else:
        end = len(hay)
    return {"ok": True, "old": hay[start:end], "count": 1, "how": "trailing-ws"}


def _is_trivial_source_line(line: str) -> bool:
    s = (line or "").strip()
    if not s:
        return True
    if s.startswith("#") or s.startswith("//") or s.startswith("/*"):
        return True
    if s.startswith("*") or s.startswith("<!--"):
        return True
    if s.startswith('"""') or s.startswith("'''"):
        return True
    return False


def diff_is_substantive(diff: str) -> dict[str, Any]:
    """Reject no-op and comment-only diffs. Does not apply anything."""
    added: list[str] = []
    removed: list[str] = []
    for line in _split_diff_lines(diff or ""):
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            added.append(line[1:])
        elif line.startswith("-"):
            removed.append(line[1:])
    sig_add = [ln for ln in added if not _is_trivial_source_line(ln)]
    sig_rem = [ln for ln in removed if not _is_trivial_source_line(ln)]
    if not sig_add and not sig_rem:
        return {"ok": False, "reason": "edit is comment-only or makes no code change"}
    return {"ok": True}


def search_miss_hint(rel: str, old: str, root: Path | None = None,
                     radius: int = 15) -> str:
    """When search text misses, show the real file around the intended symbol."""
    path = _normalize_edit_path(rel, root=root)
    found = resolve_app_source(path, root=root)
    if not found.get("ok"):
        return ""
    try:
        text = Path(found["resolved"]).read_bytes().decode("utf-8")
    except Exception:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    defs = re.findall(r"\b(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)", old or "")
    tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]{3,}", old or "")
    keys: list[str] = []
    for tok in defs + tokens:
        if tok.lower() in _QUERY_STOP or tok in keys:
            continue
        keys.append(tok)
    hit: int | None = None
    used = ""
    for key in keys:
        for i, ln in enumerate(lines):
            if key in ln:
                hit = i
                used = key
                break
        if hit is not None:
            break
    if hit is None:
        start, end = 0, min(40, len(lines))
        label = "start of file"
    else:
        start, end = max(0, hit - radius), min(len(lines), hit + radius + 1)
        label = f"around {used} (line {hit + 1})"
    chunk = "\n".join(lines[start:end])
    return (
        "Real current text of " + path + " " + label
        + ". Copy OLD from this exactly, with no line numbers:\n"
        + "----- " + path + " lines " + str(start + 1) + "-" + str(end)
        + " of " + str(len(lines)) + " -----\n"
        + chunk
    )



def parse_edit_blocks(text: str) -> list[dict[str, str]]:
    """Parse search/replace edit blocks from a model reply."""
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if "```" in raw:
        # Prefer fenced bodies when present, but still scan the full text
        # so a fence language tag cannot hide a block.
        pass
    lines = raw.split("\n")
    blocks: list[dict[str, str]] = []
    current_file = ""
    i = 0
    file_re = re.compile(
        r"(?:Update File:|Update:|FILE:|file:|path:)\s*"
        r"([A-Za-z0-9_./\\-]+(?:[ ][A-Za-z0-9_./\\-]+)*\.(?:py|md|txt|html|css|js|json))",
        re.I,
    )
    bare_file_re = re.compile(
        r"^(?:[\s*`>#-]+)?([A-Za-z0-9_./\\-]+(?:[ ][A-Za-z0-9_./\\-]+)*\.(?:py|md|txt|html|css|js|json))\s*$"
    )
    search_re = re.compile(r"^<{3,}\s*(?:SEARCH\b)?\s*(\S+)?\s*$")
    mid_re = re.compile(r"^={3,}\s*(?:NEW\b)?\s*$")
    end_re = re.compile(r"^>{3,}\s*(?:REPLACE\b)?\s*$")

    def _name_from(value: str) -> str:
        return _diff_path((value or "").strip().strip("`").replace("\\", "/"))

    while i < len(lines):
        line = lines[i]
        stripped = line.strip().strip("`")
        m = file_re.search(line)
        if m:
            current_file = _name_from(m.group(1))
        else:
            bm = bare_file_re.match(stripped)
            if bm and "<<" not in stripped:
                current_file = _name_from(bm.group(1))
        sm = search_re.match(stripped)
        if sm:
            header_file = _name_from(sm.group(1) or "") if sm.group(1) and "." in (sm.group(1) or "") else ""
            i += 1
            old_lines: list[str] = []
            while i < len(lines) and not mid_re.match(lines[i].strip()):
                if end_re.match(lines[i].strip()):
                    break
                old_lines.append(lines[i])
                i += 1
            if i < len(lines) and mid_re.match(lines[i].strip()):
                i += 1
            new_lines: list[str] = []
            while i < len(lines) and not end_re.match(lines[i].strip()):
                if search_re.match(lines[i].strip()):
                    break
                new_lines.append(lines[i])
                i += 1
            if i < len(lines) and end_re.match(lines[i].strip()):
                i += 1
            fname = header_file or current_file
            if fname:
                blocks.append({
                    "path": fname,
                    "old": _strip_copied_line_numbers("\n".join(old_lines)),
                    "new": _strip_copied_line_numbers("\n".join(new_lines)),
                })
            continue
        i += 1
    return blocks


def apply_edit_blocks(edits: list[dict[str, str]], root: Path | None = None) -> dict[str, Any]:
    """Apply exact search/replace blocks to a copy of the live files.

    Never writes the app folder. Returns a unified LF diff, or a reason.
    """
    import difflib
    root = Path(root) if root else app_dir()
    if not edits:
        return {"ok": False, "reason": "no edit blocks"}
    originals: dict[str, str] = {}
    updated: dict[str, str] = {}
    for ed in edits:
        rel = _normalize_edit_path(ed.get("path") or "", root=root)
        if not rel or ".." in Path(rel).parts or rel.startswith("/"):
            return {"ok": False, "reason": f"illegal path: {rel or '(empty)'}"}
        if Path(rel).name in PROTECTED_NAMES:
            return {"ok": False, "reason": f"protected file: {rel}"}
        if rel not in originals:
            src = resolve_app_source(rel, root=root)
            if not src.get("ok"):
                return {"ok": False, "reason": src.get("reason") or f"unknown target file: {rel}"}
            try:
                text = Path(src["resolved"]).read_bytes().decode("utf-8")
            except Exception as exc:
                return {"ok": False, "reason": f"could not read {rel}: {type(exc).__name__}"}
            originals[rel] = text
            updated[rel] = text.replace("\r\n", "\n").replace("\r", "\n")
        old = _strip_copied_line_numbers((ed.get("old") or "").replace("\r\n", "\n").replace("\r", "\n"))
        new = _strip_copied_line_numbers((ed.get("new") or "").replace("\r\n", "\n").replace("\r", "\n"))
        if not old.strip():
            return {"ok": False, "reason": f"empty search text for {rel}"}
        if _looks_like_placeholder(old):
            return {
                "ok": False,
                "reason": (
                    f"search text looks like a placeholder in {rel}; "
                    "copy the real file contents exactly"
                ),
                "path": rel,
                "old": old,
                "hint": search_miss_hint(rel, old, root=root),
            }
        hay = updated[rel]
        found = find_unique_snippet(hay, old)
        if not found.get("ok"):
            why = found.get("reason") or "not found"
            if why == "not unique":
                n = int(found.get("count") or 0)
                return {
                    "ok": False,
                    "reason": (
                        f"search text is not unique in {rel} ({n} matches); "
                        "add more surrounding context"
                    ),
                }
            return {
                "ok": False,
                "reason": f"search text not found in {rel}",
                "path": rel,
                "old": old,
                "hint": search_miss_hint(rel, old, root=root),
            }
        old = str(found.get("old") or old)
        # If the match added a trailing newline the model omitted, keep it on NEW too.
        if old.endswith("\n") and not new.endswith("\n"):
            new = new + "\n"
        updated[rel] = hay.replace(old, new, 1)
    chunks: list[str] = []
    for rel in originals:
        before_lines = originals[rel].replace("\r\n", "\n").replace("\r", "\n").splitlines(keepends=True)
        after_lines = updated[rel].splitlines(keepends=True)
        # unified_diff needs a trailing newline on the last line to look like git.
        def _ensure(lines: list[str]) -> list[str]:
            if not lines:
                return lines
            if not lines[-1].endswith("\n"):
                lines = list(lines)
                lines[-1] = lines[-1] + "\n"
            return lines
        before_lines = _ensure(before_lines)
        after_lines = _ensure(after_lines)
        piece = "".join(difflib.unified_diff(
            before_lines, after_lines,
            fromfile="a/" + rel, tofile="b/" + rel, lineterm="\n", n=3,
        ))
        if piece:
            chunks.append(piece if piece.endswith("\n") else piece + "\n")
    if not chunks:
        return {"ok": False, "reason": "edit blocks made no change"}
    diff = "".join(chunks)
    if not diff.endswith("\n"):
        diff += "\n"
    return {"ok": True, "diff": diff, "files": list(originals.keys()), "method": "edits"}


def reply_to_diff(text: str, root: Path | None = None) -> dict[str, Any]:
    """Turn a model reply into a unified diff from the live files."""
    edits = parse_edit_blocks(text)
    if edits:
        return apply_edit_blocks(edits, root=root)
    diff = extract_unified_diff(text)
    if diff:
        return {"ok": True, "diff": diff, "method": "unified", "files": []}
    return {"ok": False, "reason": "the brain did not return a usable edit or diff"}


def last_implement_path() -> Path:
    return last_error_path().with_name("last_implement.json")


def record_last_implement(payload: dict[str, Any]) -> None:
    """Persist a redacted trace of the last implementation draft. No secrets."""
    data = {
        "at": time.time(),
        "idea_id": str(payload.get("idea_id") or "")[:16],
        "title": str(payload.get("title") or "")[:80],
        "targets": list(payload.get("targets") or [])[:12],
        "attempts": [],
        "ok": bool(payload.get("ok")),
        "reason": str(payload.get("reason") or "")[:300],
        "method": str(payload.get("method") or "")[:32],
    }
    for row in list(payload.get("attempts") or [])[:4]:
        if not isinstance(row, dict):
            continue
        data["attempts"].append({
            "raw": str(row.get("raw") or "")[:8000],
            "diff": str(row.get("diff") or "")[:4000],
            "reason": str(row.get("reason") or "")[:300],
            "method": str(row.get("method") or "")[:32],
        })
    try:
        path = last_implement_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(__import__("json").dumps(data, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
    except Exception:
        pass


def get_last_implement() -> dict[str, Any] | None:
    try:
        raw = __import__("json").loads(last_implement_path().read_text(encoding="utf-8"))
    except Exception:
        return None
    return raw if isinstance(raw, dict) else None



def dry_run_apply(diff: str, root: Path | None = None) -> dict[str, Any]:
    """Apply a diff to a throwaway copy of the live tree. Never writes the app folder."""
    root = Path(root) if root else app_dir()
    files = parse_unified_diff(diff)
    if not files:
        return {"ok": False, "reason": "empty or unparseable diff"}
    rels: list[str] = []
    missing: list[str] = []
    for f in files:
        rel = _diff_path(f.get("path") or "")
        if not rel or ".." in Path(rel).parts or rel.startswith("/"):
            return {"ok": False, "reason": f"illegal path: {rel or '(empty)'}"}
        rels.append(rel)
        if not (root / rel).is_file():
            missing.append(rel)
    if missing:
        return {"ok": False, "reason": "unknown target file: " + ", ".join(missing)}
    stage = Path(tempfile.mkdtemp(prefix="vex-dry-"))
    try:
        _copy_touched(root, stage, rels)
        applied = apply_diff_to_tree(stage, diff)
        if not applied.get("ok"):
            return {
                "ok": False,
                "reason": applied.get("reason") or "diff does not apply to the current files",
            }
        return {"ok": True, "method": applied.get("method") or "dry-run"}
    except Exception as exc:
        return {"ok": False, "reason": f"dry-run failed: {type(exc).__name__}"}
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def can_redraft(item: dict[str, Any] | None, store: Any | None = None) -> bool:
    """Approved ideas may be re-drafted when no pending or applied child exists."""
    if not item or not is_idea(item):
        return False
    if item.get("status") != "approved":
        return False
    child_id = item.get("implementation_id")
    if not child_id:
        return True
    child = get(str(child_id), store)
    if not child:
        return True
    return child.get("status") not in {"pending", "applied"}




def _count_pending(store: Any | None = None, kind: str | None = None) -> int:
    n = 0
    for i in list_proposals(store):
        if i.get("status") != "pending":
            continue
        if kind and (i.get("kind") or "code") != kind:
            continue
        n += 1
    return n


def _diff_path(raw: str) -> str:
    """Normalize a path from a unified-diff header. Strips a/ b/ and timestamps."""
    path = (raw or "").strip()
    path = path.split("\t", 1)[0].strip()
    if path in {"/dev/null", "dev/null"}:
        return ""
    if path.startswith("a/") or path.startswith("b/"):
        path = path[2:]
    return path.replace("\\", "/").lstrip("./")


def _split_diff_lines(diff: str) -> list[str]:
    return (diff or "").replace("\r\n", "\n").replace("\r", "\n").splitlines()


def _detect_newline(text: str) -> str:
    if "\r\n" in text:
        return "\r\n"
    return "\n"


def _join_lines(lines: list[str], original: str) -> str:
    nl = _detect_newline(original) if original else "\n"
    body = nl.join(lines)
    if not original or original.endswith(("\n", "\r")):
        if body and not body.endswith(("\n", "\r")):
            body += nl
        elif not body:
            body = nl
    return body


def _same_rel(name: str, rel: str) -> bool:
    a, b = _diff_path(name), _diff_path(rel)
    if not a or not b:
        return False
    return a == b or a.endswith("/" + b) or Path(a).name == Path(b).name


def _is_header_line(line: str) -> bool:
    return (
        line.startswith("diff --git ")
        or line.startswith("--- ")
        or line.startswith("+++ ")
        or line.startswith("index ")
        or line.startswith("new file mode ")
        or line.startswith("deleted file mode ")
        or line.startswith("old mode ")
        or line.startswith("new mode ")
        or line.startswith("similarity index ")
        or line.startswith("rename from ")
        or line.startswith("rename to ")
        or line.startswith("copy from ")
        or line.startswith("copy to ")
    )


def _find_old_block(lines: list[str], old_block: list[str], claimed: int) -> int | None:
    """Exact-content search only. Prefer the claimed offset, else the closest match."""
    if not old_block:
        return max(0, min(claimed, len(lines)))
    n = len(old_block)
    if n > len(lines):
        return None
    if 0 <= claimed <= len(lines) - n and lines[claimed:claimed + n] == old_block:
        return claimed
    matches = [i for i in range(0, len(lines) - n + 1)
               if lines[i:i + n] == old_block]
    if not matches:
        return None
    return min(matches, key=lambda i: abs(i - claimed))


def parse_unified_diff(diff: str) -> list[dict[str, Any]]:
    """Parse a simple unified diff into {path, added, removed, new_content?} file hunks."""
    files: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    new_lines: list[str] = []
    old_name = new_name = ""
    for line in _split_diff_lines(diff):
        if line.startswith("diff --git "):
            if current:
                current["new_lines"] = new_lines
                files.append(current)
            parts = line.split()
            old_name = _diff_path(parts[2]) if len(parts) > 2 else ""
            new_name = _diff_path(parts[3]) if len(parts) > 3 else old_name
            current = {"path": new_name or old_name, "added": 0, "removed": 0}
            new_lines = []
            continue
        if line.startswith("--- "):
            old_name = _diff_path(line[4:])
            continue
        if line.startswith("+++ "):
            new_name = _diff_path(line[4:])
            if current is None:
                current = {"path": new_name, "added": 0, "removed": 0}
                new_lines = []
            current["path"] = new_name
            continue
        if current is None:
            continue
        if line.startswith("+") and not line.startswith("+++"):
            current["added"] = int(current.get("added") or 0) + 1
            new_lines.append(line[1:])
        elif line.startswith("-") and not line.startswith("---"):
            current["removed"] = int(current.get("removed") or 0) + 1
        elif line.startswith("\\") or line.startswith("@@"):
            continue
        else:
            # context line
            if line.startswith(" "):
                new_lines.append(line[1:])
            else:
                new_lines.append(line)
    if current:
        current["new_lines"] = new_lines
        files.append(current)
    return files


def _changed_lines(files: list[dict[str, Any]]) -> int:
    return sum(int(f.get("added") or 0) + int(f.get("removed") or 0) for f in files)


def validate_diff(diff: str, root: Path | None = None) -> dict[str, Any]:
    """Return {ok, reasons, files}. Guardrails are not bypassable via a proposal."""
    reasons: list[str] = []
    files = parse_unified_diff(diff)
    if not files:
        reasons.append("empty or unparseable diff")
    if _changed_lines(files) > MAX_CHANGED_LINES:
        reasons.append(f"diff exceeds {MAX_CHANGED_LINES} changed lines")
    for f in files:
        path = (f.get("path") or "").replace("\\", "/").lstrip("./")
        name = Path(path).name
        if not path or path.startswith("/") or ".." in Path(path).parts:
            reasons.append(f"illegal path: {path}")
            continue
        if name in PROTECTED_NAMES or path in PROTECTED_NAMES:
            reasons.append(f"protected path: {path}")
        if path.endswith((".ps1", ".vbs", ".bat", ".exe", ".dll")) and name in PROTECTED_NAMES or path.startswith("rollback"):
            reasons.append(f"protected path: {path}")
        body = "\n".join(f.get("new_lines") or [])
        # Also scan the raw hunks including added lines only
        added = "\n".join(ln for ln in (f.get("new_lines") or []))
        blob = added
        for rx in FORBIDDEN_REGEX:
            if re.search(rx, blob):
                reasons.append(f"forbidden pattern {rx} in {path}")
        if path.endswith(".py") and blob.strip():
            try:
                tree = ast.parse(blob)
                for node in ast.walk(tree):
                    if isinstance(node, (ast.Import, ast.ImportFrom)):
                        names = []
                        if isinstance(node, ast.Import):
                            names = [a.name.split(".")[0] for a in node.names]
                        else:
                            names = [(node.module or "").split(".")[0]]
                        for n in names:
                            if n in FORBIDDEN_IMPORTS:
                                reasons.append(f"forbidden import {n} in {path}")
                    if isinstance(node, ast.Call):
                        func = node.func
                        idn = getattr(func, "id", None) or getattr(getattr(func, "attr", None), "lower", lambda: "")()
                        if idn in {"eval", "exec"}:
                            reasons.append(f"forbidden call {idn} in {path}")
            except SyntaxError:
                # Applying a partial file body to AST may fail; scan added lines as a module if they look complete
                pass
    return {"ok": not reasons, "reasons": reasons, "files": files, "changed_lines": _changed_lines(files)}


def draft(title: str, rationale: str, diff: str = "", *,
          risk: str = "low", test_plan: str = "",
          source: str = "brain", store: Any | None = None,
          allow_idea: bool = True, root: Path | None = None) -> dict[str, Any]:
    """File a pending proposal. A valid unified diff is a code proposal;
    otherwise (if allow_idea) an idea that needs implementation and cannot
    be applied until a diff exists. Forbidden diffs are rejected outright.
    """
    provided = bool((diff or "").strip())
    verdict = validate_diff(diff) if provided else {
        "ok": False, "reasons": ["no diff"], "files": [], "changed_lines": 0,
    }
    reasons = list(verdict.get("reasons") or [])
    forbidden = any(("forbidden" in r) or ("protected" in r) for r in reasons)
    if provided and verdict.get("ok"):
        dry = dry_run_apply(diff, root=root)
        if not dry.get("ok"):
            reason = str(dry.get("reason") or "diff does not apply to the current files")
            record_last_error("draft", reason)
            _audit("draft_rejected", ok=False, detail=reason[:200])
            return {"ok": False, "reason": reason}
    if provided and (not verdict.get("ok")) and (not forbidden):
        # A supplied diff that does not validate is rejected, not filed as an idea.
        reason = "; ".join(reasons) or "diff did not validate"
        record_last_error("draft", reason)
        _audit("draft_rejected", ok=False, detail=reason[:200])
        return {"ok": False, "reason": reason}
    kind = "code" if verdict.get("ok") else "idea"
    if forbidden:
        kind = "code"  # not stashed as an idea
    cap_kind = kind if not forbidden else "code"
    cap = MAX_PENDING_CODE if cap_kind == "code" else MAX_PENDING_IDEA
    if not forbidden and _count_pending(store, cap_kind) >= cap:
        return {"ok": False, "reason": f"rate limit: already {cap} pending {cap_kind} proposals"}
    files = [f.get("path") for f in verdict.get("files") or []]
    item = {
        "id": secrets.token_hex(4),
        "title": (title or "untitled")[:80],
        "rationale": (rationale or "")[:400],
        "risk": (risk or "low")[:16],
        "files": files,
        "diff": (diff or "") if verdict.get("ok") else (diff or ""),
        "test_plan": (test_plan or "")[:400],
        "source": source,
        "kind": kind if (verdict.get("ok") or (allow_idea and not forbidden)) else "code",
        "needs_implementation": not bool(verdict.get("ok")),
        "status": "pending",
        "created_at": time.time(),
        "validation": {"ok": verdict["ok"], "reasons": reasons,
                       "changed_lines": verdict.get("changed_lines") or 0},
    }
    if forbidden or (not verdict.get("ok") and not allow_idea):
        item["status"] = "failed"
        item["kind"] = "code"
        item["needs_implementation"] = True
        item["note"] = "; ".join(reasons) or "guardrail"
        data = _load(store)
        data["items"].append(item)
        _save(data, store)
        _audit("draft_rejected", ok=False, detail="; ".join(reasons)[:200])
        return {"ok": False, "reason": "guardrail", "item": item}
    if not verdict.get("ok"):
        item["kind"] = "idea"
        item["needs_implementation"] = True
        item["status"] = "pending"
        # Ideas must not carry a rejected/forbidden-looking diff.
        item["diff"] = ""
        item["files"] = []
    data = _load(store)
    data["items"].append(item)
    _save(data, store)
    _audit("draft", ok=True, detail=item["id"] + " " + item["kind"] + " " + item["title"])
    return {"ok": True, "item": item}


def deny(pid: str, *, actor: str, store: Any | None = None) -> dict[str, Any]:
    if (actor or "").lower() in {"vex", "self", "pet", "assistant", "model"}:
        return {"ok": False, "reason": "vex cannot deny/approve his own proposal"}
    item = get(pid, store)
    if not item or item.get("status") != "pending":
        return {"ok": False, "reason": "no pending proposal"}
    _set_status(item["id"], "denied", store)
    _audit("deny", True, item["id"])
    return {"ok": True, "item": get(item["id"], store)}


def approve(pid: str, *, actor: str, nonce: str | None = None,
            require_nonce: bool = False, store: Any | None = None,
            apply_now: bool = False, root: Path | None = None,
            restart: bool = False, run_tests: bool = True) -> dict[str, Any]:
    if (actor or "").lower() in {"vex", "self", "pet", "assistant", "model"}:
        return {"ok": False, "reason": "vex cannot approve his own proposal"}
    if require_nonce:
        expected = current_nonce(store)
        if not nonce or not secrets.compare_digest(str(nonce), str(expected)):
            _audit("approve_rejected_nonce", False, str(pid))
            return {"ok": False, "reason": "bad or missing approval nonce"}
        new_nonce(store)
    item = get(pid, store)
    if not item or item.get("status") != "pending":
        return {"ok": False, "reason": "no pending proposal"}
    if item.get("kind") == "idea" or item.get("needs_implementation") or not (item.get("diff") or "").strip():
        return {"ok": False, "reason": "idea has no diff yet; needs implementation"}
    # Re-validate at approval time.
    verdict = validate_diff(item.get("diff") or "")
    if not verdict["ok"]:
        _set_status(item["id"], "failed", store, note="; ".join(verdict["reasons"]))
        return {"ok": False, "reason": "guardrail", "item": get(item["id"], store)}
    _set_status(item["id"], "approved", store)
    _audit("approve", True, item["id"])
    if apply_now:
        return apply(item["id"], store=store, root=root, restart=restart, run_tests=run_tests)
    return {"ok": True, "item": get(item["id"], store)}


def _set_status(pid: str, status: str, store: Any | None = None, note: str = "") -> None:
    data = _load(store)
    for item in data["items"]:
        if item.get("id") == pid:
            item["status"] = status
            item["updated_at"] = time.time()
            if note:
                item["note"] = note[:400]
    _save(data, store)


def _snapshot_dir(root: Path, pid: str) -> Path:
    d = root / ".vex_proposals" / pid / "snapshot"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _stage_dir(root: Path, pid: str) -> Path:
    d = root / ".vex_proposals" / pid / "stage"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _copy_touched(root: Path, dest: Path, files: list[str]) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for rel in files:
        src = (root / rel).resolve()
        if not str(src).startswith(str(root.resolve())):
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if src.exists():
            shutil.copy2(src, target)


def apply_diff_to_tree(root: Path, diff: str) -> dict[str, Any]:
    """Apply a unified diff onto files under root (already a staging copy)."""
    # Pass bytes with LF endings. On Windows, text=True would translate the
    # patch to CRLF and git would fail to match LF working-tree files.
    payload = (diff or "").replace("\r\n", "\n").replace("\r", "\n")
    if payload and not payload.endswith("\n"):
        payload += "\n"
    try:
        proc = subprocess.run(
            ["git", "apply", "--unsafe-paths", "-p0"],
            input=payload.encode("utf-8"),
            capture_output=True,
            cwd=str(root),
            timeout=15,
        )
        if proc.returncode == 0:
            return {"ok": True, "method": "git-apply"}
    except Exception:
        pass
    files = parse_unified_diff(diff)
    for f in files:
        rel = _diff_path(f.get("path") or "")
        if not rel or rel.startswith("/") or ".." in Path(rel).parts:
            return {"ok": False, "reason": f"illegal path: {rel}"}
        path = root / rel
        try:
            resolved = path.resolve()
            if not str(resolved).startswith(str(root.resolve())):
                return {"ok": False, "reason": f"illegal path: {rel}"}
        except OSError:
            return {"ok": False, "reason": f"illegal path: {rel}"}
        if path.exists():
            original = path.read_bytes().decode("utf-8")
        else:
            original = ""
        patched = _apply_file_patch(original, diff, rel)
        if patched is None:
            return {"ok": False, "reason": f"could not apply hunks to {rel}"}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(patched.encode("utf-8"))
    return {"ok": True, "method": "builtin"}


def _apply_file_patch(original: str, diff: str, rel: str) -> str | None:
    """Best-effort unified hunk applier for one file.

    Tolerates CRLF/LF in the file or the diff, and small line-number
    offsets, but only with exact content matches (no fuzzy context).
    File headers (`---` / `+++` / `diff --git`) end a hunk; they are
    never treated as deleted lines.
    """
    lines = original.splitlines()
    hunks: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    in_file = False
    for line in _split_diff_lines(diff):
        if _is_header_line(line):
            if current is not None:
                hunks.append(current)
                current = None
            if line.startswith("+++ "):
                in_file = _same_rel(line[4:], rel)
            else:
                in_file = False
            continue
        if not in_file:
            continue
        if line.startswith("@@"):
            m = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
            if not m:
                return None
            if current:
                hunks.append(current)
            current = {"old_start": int(m.group(1)), "lines": []}
            continue
        if current is not None and line[:1] in {" ", "+", "-", "\\"}:
            current["lines"].append(line)
    if current:
        hunks.append(current)
    if not hunks:
        return None
    # Apply from the end so earlier offsets stay valid.
    for h in reversed(hunks):
        claimed = max(0, int(h["old_start"]) - 1)
        old_block: list[str] = []
        new_block: list[str] = []
        for ln in h["lines"]:
            if ln.startswith("\\"):
                continue
            typ, body = ln[0], ln[1:]
            if typ in {" ", "-"}:
                old_block.append(body)
            if typ in {" ", "+"}:
                new_block.append(body)
        start = _find_old_block(lines, old_block, claimed)
        if start is None:
            return None
        end = start + len(old_block)
        lines = lines[:start] + new_block + lines[end:]
    return _join_lines(lines, original)



_HARNESS_FILES = {
    "vex_selftest.py", "selftest.py", "test_core.py", "unittest.py",
    "case.py", "runner.py",
}
_RE_EXC = re.compile(
    r"^([A-Za-z_][\w.]*(?:Error|Exception|Warning|Exit|Failure)): (.*)$",
    re.M,
)
_RE_FILE_LINE = re.compile(r'File "(?:[^"\n]*[\\/])?([^"\n\\/]+\.py)", line (\d+)')
_RE_PY_COMPILE = re.compile(
    r"(?:Sorry:\s*)?(\w+(?:Error|Exception)):\s*(.+?)\s+\(([^,()]+),\s*line\s*(\d+)\)"
)
_RE_FAILED_TEST = re.compile(
    r"(?:^FAILED\s+\d+:\s+(\S+))|(?:^(?:FAIL|ERROR):\s+(\S+))",
    re.M,
)


def summarize_test_failure(step: str = "", detail: str = "") -> str:
    """One-line apply failure: stage, test, exception, file:line."""
    step = str(step or "tests").strip()
    detail = str(detail or "").replace("\r\n", "\n")
    test = ""
    matched = _RE_FAILED_TEST.search(detail)
    if matched:
        test = matched.group(1) or matched.group(2) or ""
    exc = ""
    loc = ""
    pc = _RE_PY_COMPILE.search(detail)
    hits = list(_RE_EXC.finditer(detail))
    if hits:
        last = hits[-1]
        msg = (last.group(2) or "").strip()
        if len(msg) > 160:
            msg = msg[:157] + "..."
        exc = f"{last.group(1)}: {msg}" if msg else last.group(1)
    elif pc:
        exc = f"{pc.group(1)}: {pc.group(2).strip()}"
        loc = f"{Path(pc.group(3)).name}:{pc.group(4)}"
    frames = list(_RE_FILE_LINE.finditer(detail))
    if frames and not loc:
        name, line = frames[-1].group(1), frames[-1].group(2)
        if name in _HARNESS_FILES:
            for fr in reversed(frames[:-1]):
                if fr.group(1) not in _HARNESS_FILES:
                    name, line = fr.group(1), fr.group(2)
                    break
        loc = f"{name}:{line}"
    head = f"{step} / {test}" if test else step
    if exc and loc:
        return f"{head}: {exc} ({loc})"
    if exc:
        return f"{head}: {exc}"
    if loc:
        return f"{head} failed ({loc})"
    compact = " ".join(detail.split())
    if compact:
        return f"{head}: {compact[:180]}"
    return f"{head}: failed"


def _sync_parent_after_child(child_id: str, store: Any | None = None) -> None:
    """Keep the idea card's note in sync with the child's actual outcome."""
    child = get(child_id, store)
    if not child:
        return
    parent_id = str(child.get("parent_id") or "").strip()
    if not parent_id:
        return
    parent = get(parent_id, store)
    if not parent:
        return
    note = implementation_reason(parent, store)
    if note and note != (parent.get("note") or ""):
        _set_status(parent_id, str(parent.get("status") or "approved"), store, note=note)


def _run_tests(stage: Path, timeout: int = 120) -> dict[str, Any]:

    py = sys.executable
    errors: list[str] = []
    # py_compile all staged py files
    py_files = list(stage.glob("*.py"))
    if py_files:
        proc = subprocess.run([py, "-m", "py_compile", *[str(p) for p in py_files]],
                              capture_output=True, text=True, timeout=timeout, cwd=str(stage))
        if proc.returncode != 0:
            return {"ok": False, "step": "py_compile", "detail": (proc.stderr or proc.stdout)[:800]}
    env = os.environ.copy()
    # Isolate tests from the live data dir.
    tmp = tempfile.mkdtemp(prefix="vex-prop-test-")
    env["VEX_MEMORY_DB"] = str(Path(tmp) / "vex_memory.sqlite")
    env["LOCALAPPDATA"] = tmp
    env["XDG_STATE_HOME"] = tmp
    env["PYTHONPATH"] = str(stage) + os.pathsep + env.get("PYTHONPATH", "")
    for script, args in (("vex_selftest.py", [py, str(stage / "vex_selftest.py")]),
                         ("test_core.py", [py, "-m", "unittest", "test_core", "-q"])):
        if not (stage / script).exists() and script != "test_core.py":
            continue
        if script == "test_core.py" and not (stage / "test_core.py").exists():
            continue
        try:
            proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                                  cwd=str(stage), env=env)
        except subprocess.TimeoutExpired:
            return {"ok": False, "step": script, "detail": "timeout"}
        if proc.returncode != 0:
            return {"ok": False, "step": script, "detail": (proc.stderr or proc.stdout)[-2500:]}
    return {"ok": True}


_STAGE_ASSET_DIRS = ("phone", "sprites")


def _populate_stage(root: Path, stage: Path) -> None:
    """Copy app modules and test-needed assets into a stage dir.

    Staged test_core imports phone_link and art, which resolve
    phone/ and sprites/ next to the staged module. Copying only *.py
    made GET / and /api/sprite 404 and art pose tests fail.
    """
    stage.mkdir(parents=True, exist_ok=True)
    for src in root.glob("*.py"):
        shutil.copy2(src, stage / src.name)
    ignore = shutil.ignore_patterns("__pycache__")
    for name in _STAGE_ASSET_DIRS:
        src = root / name
        if not src.is_dir():
            continue
        dest = stage / name
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(src, dest, ignore=ignore)


def apply(pid: str, *, store: Any | None = None, root: Path | None = None,
          restart: bool = False, run_tests: bool = True) -> dict[str, Any]:
    item = get(pid, store)
    if not item or item.get("status") not in {"approved", "applied", "failed"}:
        if not item or item.get("status") != "approved":
            return {"ok": False, "reason": "proposal is not approved"}
    if item.get("kind") == "idea" or item.get("needs_implementation") or not (item.get("diff") or "").strip():
        return {"ok": False, "reason": "idea has no diff yet; needs implementation"}
    root = Path(root) if root else app_dir()
    files = list(item.get("files") or [])
    snap = _snapshot_dir(root, item["id"])
    stage = _stage_dir(root, item["id"])
    # Snapshot + stage start as copies of the live touched files, plus tests if present.
    extras = [n for n in ("vex_selftest.py", "test_core.py") if (root / n).exists()]
    _copy_touched(root, snap, files)
    # Stage needs modules *and* PWA assets: test_core serves phone/index.html
    # from Path(__file__).parent / "phone". Copying only *.py made GET / 404.
    if (root / "vex_selftest.py").exists() or (root / "test_core.py").exists():
        _populate_stage(root, stage)
    else:
        _copy_touched(root, stage, files)
    applied = apply_diff_to_tree(stage, item.get("diff") or "")
    if not applied.get("ok"):
        reason = applied.get("reason") or "apply failed"
        _set_status(item["id"], "failed", store, note=reason)
        record_last_error("apply", f"#{item['id']}: {reason}",
                          proposal_id=item["id"], summary=reason)
        _record_proposal_stat(False, store)
        _audit("apply_failed", False, item["id"])
        _sync_parent_after_child(item["id"], store)
        return {"ok": False, "reason": applied.get("reason"), "summary": reason, "rolled_back": False}
    if run_tests:
        result = _run_tests(stage)
        if not result.get("ok"):
            summary = summarize_test_failure(str(result.get("step") or "tests"),
                                             str(result.get("detail") or ""))
            _set_status(item["id"], "failed", store, note=summary)
            record_last_error(
                "apply_tests", f"#{item['id']}: {summary}",
                proposal_id=item["id"], summary=summary,
                step=result.get("step"), detail=result.get("detail") or "",
            )
            _record_proposal_stat(False, store)
            _audit("apply_tests_failed", False, item["id"])
            _sync_parent_after_child(item["id"], store)
            return {"ok": False, "reason": "tests failed", "detail": result,
                    "summary": summary, "rolled_back": True}
    # Swap staged files into root (only touched paths).
    for rel in files:
        src = stage / rel
        dest = root / rel
        if src.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
    _set_status(item["id"], "applied", store)
    _record_proposal_stat(True, store)
    _audit("apply", True, item["id"])
    marker = root / ".vex_proposals" / item["id"] / "healthcheck.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(
        __import__("json").dumps({"id": item["id"], "applied_at": time.time(), "deadline": time.time() + 60}),
        encoding="utf-8",
    )
    if restart:
        _restart_via_watchdog()
    return {"ok": True, "item": get(item["id"], store), "restart": restart}


def undo(pid: str, *, store: Any | None = None, root: Path | None = None,
         restart: bool = False) -> dict[str, Any]:
    item = get(pid, store)
    if not item:
        return {"ok": False, "reason": "unknown proposal"}
    root = Path(root) if root else app_dir()
    snap = _snapshot_dir(root, item["id"])
    if not snap.exists():
        return {"ok": False, "reason": "no snapshot to restore"}
    for src in snap.rglob("*"):
        if src.is_file():
            rel = src.relative_to(snap)
            dest = root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
    _set_status(item["id"], "rolled_back", store)
    _audit("undo", True, item["id"])
    if restart:
        _restart_via_watchdog()
    return {"ok": True, "item": get(item["id"], store)}


def _restart_via_watchdog() -> None:
    """Kill pythonw running pet.py; do not write quit.flag."""
    if os.name != "nt":
        return
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe'\" |"
             " Where-Object { $_.CommandLine -like '*pet.py*' } |"
             " ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"],
            capture_output=True, timeout=8,
        )
    except Exception:
        pass


def healthcheck_after_restart(root: Path | None = None, store: Any | None = None,
                              now: float | None = None, crash_path: Path | None = None,
                              pid: int | None = None) -> dict[str, Any]:
    """If crash.log shows a startup crash within 60s of apply, auto-rollback.

    Only the current process's start section of crash.log is scanned, so a
    historical traceback cannot false-trigger a rollback. The 90s window,
    60s deadline, POST_APPLY_CRASH marker, and Traceback+mtime rule are
    otherwise unchanged.
    """
    root = Path(root) if root else app_dir()
    now = time.time() if now is None else now
    base = root / ".vex_proposals"
    if not base.exists():
        return {"ok": True, "checked": 0}
    candidates: list[Path] = []
    if crash_path is not None:
        candidates.append(Path(crash_path))
    candidates.append(root / "crash.log")
    try:
        import state as st
        candidates.append(st.save_dir() / "crash.log")
    except Exception:
        pass
    crash_text = ""
    crash_mtime = 0.0
    for clog in candidates:
        try:
            if clog.exists():
                crash_text += "\n" + clog.read_text(encoding="utf-8", errors="replace")
                crash_mtime = max(crash_mtime, float(clog.stat().st_mtime))
        except Exception:
            continue
    try:
        import vex_perf
        scan_pid = int(pid) if pid is not None else __import__("os").getpid()
        crash_text = vex_perf.crash_section(crash_text, scan_pid)
    except Exception:
        # If scoping fails, keep the concatenated text (previous behaviour).
        pass
    checked = 0
    rolled = []
    for marker in base.glob("*/healthcheck.json"):
        try:
            data = __import__("json").loads(marker.read_text(encoding="utf-8"))
        except Exception:
            continue
        checked += 1
        applied_at = float(data.get("applied_at") or 0)
        deadline = float(data.get("deadline") or (applied_at + 60))
        recent = (now - applied_at) <= 90
        crashed = False
        if recent:
            if "POST_APPLY_CRASH" in crash_text:
                crashed = True
            elif "Traceback" in crash_text and crash_mtime >= (applied_at - 1):
                crashed = True
        if crashed:
            pid = str(data.get("id") or marker.parent.name)
            undo(pid, store=store, root=root, restart=False)
            rolled.append(pid)
            _audit("auto_rollback_crash", True, pid)
        try:
            if now > deadline:
                marker.unlink()
        except Exception:
            pass
    return {"ok": True, "checked": checked, "rolled_back": rolled}


def summary_text(item: dict[str, Any]) -> str:
    files = ", ".join(item.get("files") or []) or "(none)"
    kind = item.get("kind") or "code"
    status = item.get("status")
    if kind == "idea" or item.get("needs_implementation"):
        child = item.get("implementation_id")
        if status == "approved" and child:
            child_item = get(child)
            child_st = (child_item or {}).get("status") or "filed"
            if child_st == "failed":
                status = f"{status}, idea, implementation #{child} failed"
            elif child_st == "pending":
                status = f"{status}, idea, implementation filed as #{child} (pending)"
            else:
                status = f"{status}, idea, implementation filed as #{child}"
        elif status == "approved":
            status = f"{status}, idea, awaiting implementation"
        else:
            status = f"{status}, idea, needs implementation"
    line = (
        f"#{item.get('id')} [{status}] {item.get('title')} "
        f"(risk {item.get('risk')}, files: {files})"
    )
    note = implementation_reason(item) or (item.get("note") or "").strip()
    if note and (item.get("status") == "failed" or item.get("implementation_id")):
        if f" — {note}" not in line:
            line += f" — {note}"
    return line

def is_idea(item: dict[str, Any] | None) -> bool:
    if not item:
        return False
    if item.get("kind") == "idea" or item.get("needs_implementation"):
        return True
    return not bool((item.get("diff") or "").strip())


def extract_unified_diff(text: str) -> str:
    """Pull a unified diff out of a model reply (fenced or raw)."""
    raw = (text or "").strip()
    if not raw:
        return ""
    if "```" in raw:
        parts = raw.split("```")
        for chunk in parts[1::2]:
            body = chunk.lstrip()
            first, _, rest = body.partition("\n")
            if first.lower().strip() in {"diff", "patch", "text", "plain", "udiff"}:
                body = rest
            if "--- " in body or "diff --git" in body or body.lstrip().startswith("+++ "):
                return body.strip()
    for marker in ("diff --git", "--- "):
        i = raw.find(marker)
        if i >= 0:
            return raw[i:].strip()
    return ""


def resolve_selection(selected_id: str | None) -> dict[str, Any]:
    """UI helper: APPROVE/DENY require a visibly selected proposal."""
    pid = str(selected_id or "").strip()
    if not pid:
        return {
            "ok": False,
            "reason": "no_selection",
            "message": "Select a proposal first.",
        }
    return {"ok": True, "id": pid}


def _consume_nonce(nonce: str | None, store: Any | None, require: bool) -> dict[str, Any] | None:
    if not require:
        return None
    expected = current_nonce(store)
    if not nonce or not secrets.compare_digest(str(nonce), str(expected)):
        _audit("approve_rejected_nonce", False, "bad nonce")
        return {"ok": False, "reason": "bad or missing approval nonce",
                "message": "That approval expired. Refresh the panel and try once more."}
    new_nonce(store)
    return None


def _patch_item(pid: str, fields: dict[str, Any], store: Any | None = None) -> None:
    data = _load(store)
    for item in data["items"]:
        if item.get("id") == pid:
            item.update(fields)
            item["updated_at"] = time.time()
    _save(data, store)



def _files_mentioned(reason: str, root: Path | None = None) -> list[str]:
    text = (reason or "")
    found: list[str] = []
    for name in list_app_sources(root):
        if name in text and name not in found:
            found.append(name)
    return found


def draft_implementation_diff(item: dict[str, Any], store: Any | None = None,
                              root: Path | None = None) -> dict[str, Any]:
    """Ask the brain for search/replace edits, convert them to a dry-run-checked diff.

    The prompt includes numbered excerpts of likely target files (found by
    name and by content/keywords, not only by a filename mention). The model
    is asked for exact old/new snippets; Vex builds the unified diff from the
    live file with difflib so hunk headers cannot drift. Up to two retries
    feed back the dry-run or search error and the current file. Never prints
    the API key. Failures come back as a reason string.
    """
    root = Path(root) if root else app_dir()
    try:
        import cloud
    except Exception:
        return {"ok": False, "reason": "the brain module is unavailable"}
    if not cloud.groq_available():
        return {"ok": False, "reason": "I'm running offline, so I can't write a diff yet"}
    names = list_app_sources(root)
    writable = [n for n in names if n not in PROTECTED_NAMES]
    query = proposal_query(item)
    targets = [n for n in guess_target_files(item, root=root) if n not in PROTECTED_NAMES]
    bundle = relevant_source_bundle(targets, query=query, root=root)
    title = str(item.get("title") or "untitled")[:80]
    rationale = str(item.get("rationale") or "")[:400]
    format_help = (
        "Reply with one or more search/replace edit blocks, not a unified diff. "
        "Copy the OLD snippet EXACTLY from the current source below, including "
        "indentation, but do not copy the leading line numbers. Format:\n"
        "FILE: some_file.py\n"
        "<<<<<<< SEARCH\n"
        "exact old snippet\n"
        "=======\n"
        "replacement snippet\n"
        ">>>>>>> REPLACE\n"
        "You may only change existing non-protected files"
        + (f" among: {', '.join(writable[:40])}" if writable else "")
        + ". Do not invent files. Do not touch secrets, network, subprocess, ctypes, "
        "or security modules. Output only the edit blocks, no commentary."
    )
    prompt = (
        "Implement this approved idea for the Vex desktop pet with a minimal edit.\n"
        f"Title: {title}\nRationale: {rationale}\n" + format_help + "\n\n"
    )
    if bundle:
        prompt += "Current source of likely files (numbers are a ruler only):\n" + bundle
    else:
        prompt += (
            "No file content was auto-attached. Name an existing file from the list "
            "above and I will reject the edit unless the OLD snippet matches that file."
        )

    def _ask(user_prompt: str) -> str:
        payload = {
            "messages": [
                {"role": "system", "content": (
                    "You are a careful code editor for a stdlib-only Python desktop pet. "
                    "Output only search/replace edit blocks. The OLD text must be copied "
                    "exactly from the provided current source, without line-number prefixes."
                )},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.2,
            "max_tokens": 2500,
        }
        key = cloud.groq_key()
        t0 = time.perf_counter()
        error_class = ""
        status = None
        try:
            try:
                result, _model = cloud._complete(payload, key, kind="implement")
            except TypeError:
                result, _model = cloud._complete(payload, key)
            choices = result.get("choices") or []
            message = (choices[0] or {}).get("message") if choices else {}
            return cloud._assistant_text(message or {})
        except Exception as exc:
            error_class = type(exc).__name__
            status = getattr(exc, "status", None)
            raise
        finally:
            try:
                import vex_perf
                vex_perf.log_latency(
                    "implement",
                    source="groq",
                    latency_ms=round((time.perf_counter() - t0) * 1000, 1),
                    ok=not error_class,
                    error_class=error_class or None,
                    status=status,
                )
            except Exception:
                pass

    attempts: list[dict[str, Any]] = []
    last_reason = "the brain did not return a usable edit or diff"
    failing: list[str] = list(targets)
    max_tries = 3  # first try plus up to two retries
    idea_id = str(item.get("id") or "")
    for attempt in range(max_tries):
        user_prompt = prompt
        if attempt > 0:
            # Slim retry: do not resend the full first-prompt bundle (that 413s).
            named = _files_mentioned(last_reason, root) or failing or targets
            extra = relevant_source_bundle(named, query=query, root=root,
                                           max_lines=220, max_total_chars=12_000)
            user_prompt = (
                "Implement this approved idea for the Vex desktop pet with a minimal edit.\n"
                f"Title: {title}\nRationale: {rationale}\n"
                + format_help
                + "\n\nPrevious attempt failed: "
                + last_reason
                + "\nThe OLD snippet must be unique in the file. Include more surrounding lines.\n"
            )
            if extra:
                user_prompt += "Current source of the file(s) that failed (copy exact text, no line numbers):\n" + extra
            if attempts:
                hint = str(attempts[-1].get("hint") or "").strip()
                if hint:
                    user_prompt += "\n\n" + hint + "\n"
        try:
            text = _ask(user_prompt)
        except Exception as exc:
            status = getattr(exc, "status", None)
            extra = f" HTTP {status}" if status else ""
            last_reason = "the brain did not answer (" + type(exc).__name__ + extra + ")"
            attempts.append({"raw": "", "diff": "", "reason": last_reason, "method": ""})
            if status == 429 or getattr(exc, "skipped", False):
                record_last_error("implement", "rate_limited")
                record_last_implement({
                    "idea_id": idea_id, "title": title, "targets": targets,
                    "attempts": attempts, "ok": False, "reason": "rate_limited", "method": "",
                })
                return {"ok": False, "reason": "rate_limited", "queued": True}
            if status in (400, 413) or type(exc).__name__ == "OSError":
                if failing and len(failing) > 1:
                    failing = failing[: max(1, len(failing) // 2)]
                continue
            break
        parsed = reply_to_diff(text, root=root)
        method = str(parsed.get("method") or "")
        diff = str(parsed.get("diff") or "")
        if not parsed.get("ok"):
            last_reason = str(parsed.get("reason") or last_reason)
            attempts.append({"raw": text, "diff": diff, "reason": last_reason, "method": method,
                             "hint": parsed.get("hint") or ""})
            mentioned = _files_mentioned(last_reason, root)
            if mentioned:
                failing = mentioned
            continue
        verdict = validate_diff(diff)
        if not verdict.get("ok"):
            last_reason = "; ".join(verdict.get("reasons") or ["rejected"])[:200]
            attempts.append({"raw": text, "diff": diff, "reason": last_reason, "method": method})
            continue
        dry = dry_run_apply(diff, root=root)
        if not dry.get("ok"):
            last_reason = str(dry.get("reason") or "diff does not apply to the current files")
            attempts.append({"raw": text, "diff": diff, "reason": last_reason, "method": method,
                             "hint": parsed.get("hint") or ""})
            mentioned = _files_mentioned(last_reason, root)
            if mentioned:
                failing = mentioned
            continue
        substantive = diff_is_substantive(diff)
        if not substantive.get("ok"):
            last_reason = str(substantive.get("reason") or "edit is comment-only or makes no code change")
            attempts.append({"raw": text, "diff": diff, "reason": last_reason, "method": method})
            continue
        attempts.append({"raw": text, "diff": diff, "reason": "", "method": method})
        record_last_implement({
            "idea_id": idea_id, "title": title, "targets": targets,
            "attempts": attempts, "ok": True, "reason": "", "method": method,
        })
        return {"ok": True, "diff": diff, "validation": verdict, "method": method}

    record_last_error("implement", last_reason)
    record_last_implement({
        "idea_id": idea_id, "title": title, "targets": targets,
        "attempts": attempts, "ok": False, "reason": last_reason, "method": "",
    })
    return {"ok": False, "reason": last_reason}




def _implementation_failure(item: dict[str, Any], store: Any | None, reason: str, *,
                            approved_first: bool = False) -> dict[str, Any]:
    """User-facing draft failure. Queue rate-limits; never ask for the idea again."""
    import vex_budget
    raw = str(reason or "")
    low = raw.lower()
    rate = (
        "429" in low or "rate_limited" in low or "rate limit" in low
        or "rate-limit" in low
    )
    if rate:
        vex_budget.queue_draft(
            str(item.get("id") or ""),
            title=str(item.get("title") or ""),
            reason="rate_limited",
        )
        note = "rate-limited — I'll retry drafting automatically"
        reason_out = "rate_limited"
        msg = vex_budget.format_user_error(raw, queued=True)
        if approved_first:
            msg = "The idea is approved. " + msg
        queued = True
    else:
        note = raw[:200]
        reason_out = raw[:200]
        queued = False
        if approved_first:
            msg = "I marked that idea approved, but I couldn't draft a safe implementation."
        else:
            msg = vex_budget.format_user_error(raw, queued=False)
    _set_status(item["id"], "approved", store, note=note)
    record_last_error("implement", reason_out)
    _audit("implement_failed", False, str(item.get("id") or "") + " " + reason_out)
    return {
        "ok": False,
        "reason": reason_out,
        "queued": queued,
        "idea_approved": True,
        "item": get(item["id"], store),
        "message": msg,
    }


def redraft_implementation(pid: str, *, actor: str, store: Any | None = None,
                           implementer: Any | None = None,
                           root: Path | None = None) -> dict[str, Any]:
    """Re-run grounded implementation drafting for an already-approved idea."""
    if (actor or "").lower() in {"vex", "self", "pet", "assistant", "model"}:
        return {"ok": False, "reason": "vex cannot deny/approve his own proposal",
                "message": "I can't approve my own ideas. That's your call."}
    item = get(pid, store)
    if not item or not is_idea(item) or item.get("status") != "approved":
        return {"ok": False, "reason": "no approved idea",
                "message": "There's no approved idea by that id to draft from."}
    if not can_redraft(item, store):
        child = get(str(item.get("implementation_id") or ""), store)
        cid = (child or {}).get("id") or item.get("implementation_id")
        st = (child or {}).get("status") or ""
        return {
            "ok": False,
            "reason": "already has a " + (st or "code") + " implementation",
            "message": (
                f"Idea #{item.get('id')} already has code proposal #{cid} "
                f"({st or 'on file'})."
            ),
            "item": item,
        }
    fn = implementer or draft_implementation_diff
    try:
        drafted = fn(item, store=store)
    except TypeError:
        drafted = fn(item)
    except Exception as exc:
        drafted = {"ok": False, "reason": type(exc).__name__}
    drafted = drafted or {"ok": False, "reason": "empty draft"}
    if not drafted.get("ok") or not (drafted.get("diff") or "").strip():
        reason = str(drafted.get("reason") or "the draft came back empty")[:200]
        if drafted.get("queued"):
            reason = "rate_limited"
        return _implementation_failure(item, store, reason, approved_first=False)
    filed = draft(
        "Implement: " + str(item.get("title") or "idea")[:68],
        "Implementation of approved idea #" + str(item.get("id")) + ". "
        + str(item.get("rationale") or "")[:280],
        drafted.get("diff") or "",
        source="implementation",
        store=store,
        allow_idea=False,
        risk=str(item.get("risk") or "low"),
        test_plan=str(item.get("test_plan") or ""),
        root=root,
    )
    if not filed.get("ok"):
        reason = str(filed.get("reason") or "could not file the code proposal")[:200]
        _set_status(item["id"], "approved", store, note=reason)
        record_last_error("implement", reason)
        return {
            "ok": False,
            "reason": reason,
            "idea_approved": True,
            "item": get(item["id"], store),
            "message": (
                "I couldn't file a code proposal for that approved idea: "
                + reason + "."
            ),
        }
    child = filed["item"]
    _patch_item(child["id"], {"parent_id": item["id"]}, store)
    _patch_item(item["id"], {"implementation_id": child["id"],
                             "note": "implementation filed as #" + str(child["id"])}, store)
    _audit("implement", True, f"{item['id']} -> {child['id']}")
    child = get(child["id"], store) or child
    idea = get(item["id"], store) or item
    return {
        "ok": True,
        "item": idea,
        "code_proposal": child,
        "message": (
            f"I filed grounded code proposal #{child.get('id')} for idea #{idea.get('id')} "
            "— it is not applied yet."
        ),
    }



def implement_idea(pid: str, *, actor: str, store: Any | None = None,
                   implementer: Any | None = None,
                   root: Path | None = None) -> dict[str, Any]:
    """Mark an idea approved and file a child code proposal with a drafted diff."""
    if (actor or "").lower() in {"vex", "self", "pet", "assistant", "model"}:
        return {"ok": False, "reason": "vex cannot deny/approve his own proposal",
                "message": "I can't approve my own ideas. That's your call."}
    item = get(pid, store)
    if not item or item.get("status") != "pending":
        return {"ok": False, "reason": "no pending proposal",
                "message": "There's no pending proposal by that id."}
    if not is_idea(item):
        return {"ok": False, "reason": "not an idea",
                "message": "That one already has a diff. Approve it as a code change."}
    _set_status(item["id"], "approved", store, note="awaiting implementation diff")
    idea = get(item["id"], store) or item
    fn = implementer or draft_implementation_diff
    try:
        drafted = fn(idea, store=store)
    except TypeError:
        drafted = fn(idea)
    except Exception as exc:
        drafted = {"ok": False, "reason": type(exc).__name__}
    drafted = drafted or {"ok": False, "reason": "empty draft"}
    if not drafted.get("ok") or not (drafted.get("diff") or "").strip():
        reason = str(drafted.get("reason") or "the draft came back empty")[:200]
        if drafted.get("queued"):
            reason = "rate_limited"
        return _implementation_failure(idea, store, reason, approved_first=True)
    filed = draft(
        "Implement: " + str(idea.get("title") or "idea")[:68],
        "Implementation of approved idea #" + str(idea.get("id")) + ". "
        + str(idea.get("rationale") or "")[:280],
        drafted.get("diff") or "",
        source="implementation",
        store=store,
        allow_idea=False,
        root=root,
    )
    if not filed.get("ok"):
        reason = str(filed.get("reason") or "could not file the code proposal")[:200]
        _set_status(item["id"], "approved", store, note=reason)
        return {
            "ok": False,
            "reason": reason,
            "idea_approved": True,
            "item": get(item["id"], store),
            "message": (
                "I marked that idea approved, but I couldn't file a code proposal: "
                + reason + "."
            ),
        }
    child = filed["item"]
    _patch_item(child["id"], {"parent_id": idea["id"]}, store)
    _patch_item(idea["id"], {"implementation_id": child["id"]}, store)
    _audit("implement", True, f"{idea['id']} -> {child['id']}")
    child = get(child["id"], store) or child
    idea = get(idea["id"], store) or idea
    return {
        "ok": True,
        "item": idea,
        "code_proposal": child,
        "message": (
            f"Idea approved. I filed code proposal #{child.get('id')} for a final look "
            "— it is not applied yet."
        ),
    }


def handle_deny(pid: str | None, *, actor: str, store: Any | None = None,
                nonce: str | None = None, require_nonce: bool = False) -> dict[str, Any]:
    sel = resolve_selection(pid)
    if not sel.get("ok"):
        return sel
    bad = _consume_nonce(nonce, store, require_nonce)
    if bad:
        return bad
    r = deny(sel["id"], actor=actor, store=store)
    if r.get("ok"):
        item = r.get("item") or {}
        r["message"] = f"Denied #{item.get('id') or sel['id']}."
    else:
        r["message"] = "I couldn't deny that: " + (r.get("reason") or "refused") + "."
    return r


def handle_approve(pid: str | None, *, actor: str, store: Any | None = None,
                   nonce: str | None = None, require_nonce: bool = False,
                   apply_now: bool = True, root: Path | None = None,
                   restart: bool = False, run_tests: bool = True,
                   implementer: Any | None = None,
                   on_progress: Any | None = None) -> dict[str, Any]:
    """Operator approve from the CRT/phone/command UI.

    Ideas are marked approved and a child code proposal is drafted for a
    second approval. Code proposals run the staged-test apply pipeline.
    """
    sel = resolve_selection(pid)
    if not sel.get("ok"):
        return sel
    bad = _consume_nonce(nonce, store, require_nonce)
    if bad:
        return bad
    item = get(sel["id"], store)
    if item and is_idea(item) and item.get("status") == "approved":
        if on_progress:
            try:
                on_progress("Drafting a grounded implementation diff…")
            except Exception:
                pass
        return redraft_implementation(item["id"], actor=actor, store=store,
                                      implementer=implementer, root=root)
    if not item or item.get("status") != "pending":
        return {"ok": False, "reason": "no pending proposal",
                "message": "There's no pending proposal selected."}
    if is_idea(item):
        if on_progress:
            try:
                on_progress("Idea approved. Drafting an implementation diff…")
            except Exception:
                pass
        return implement_idea(item["id"], actor=actor, store=store, implementer=implementer,
                              root=root)
    if on_progress:
        try:
            on_progress("Applying that patch — staging and testing…")
        except Exception:
            pass
    r = approve(
        item["id"], actor=actor, store=store, apply_now=apply_now, root=root,
        restart=restart, run_tests=run_tests, require_nonce=False,
    )
    item2 = r.get("item") or get(item["id"], store) or item
    if r.get("ok"):
        status = (item2 or {}).get("status") or "approved"
        if status == "applied":
            r["message"] = f"Applied #{item['id']}. Tests passed."
        else:
            r["message"] = f"Approved #{item['id']}."
        if on_progress:
            try:
                on_progress(r["message"])
            except Exception:
                pass
        return r
    reason = r.get("reason") or "refused"
    if reason == "tests failed":
        summary = (r.get("summary") or (item.get("note") or "")).strip()
        r["message"] = (
            f"I didn't apply #{item['id']}: tests failed — {summary}."
            if summary else f"I didn't apply #{item['id']}: tests failed."
        )
    elif reason == "guardrail":
        r["message"] = f"I didn't apply #{item['id']}: it failed the guardrail."
    else:
        summary = (r.get("summary") or "").strip()
        r["message"] = "I couldn't approve that: " + reason + (
            f" — {summary}." if summary and summary != reason else "."
        )
    if on_progress:
        try:
            on_progress(r["message"])
        except Exception:
            pass
    return r




def handle_approve_all(*, actor: str, store: Any | None = None,
                       nonce: str | None = None, require_nonce: bool = False,
                       apply_now: bool = True, root: Path | None = None,
                       restart: bool = False, run_tests: bool = True,
                       implementer: Any | None = None,
                       on_progress: Any | None = None) -> dict[str, Any]:
    """Operator bulk-approve of every currently pending proposal.

    Processes a snapshot of pending ids so a newly drafted child is not
    applied in the same click. Each item goes through handle_approve
    (ideas are drafted; code runs the full staged-test apply pipeline).
    A failure is marked FAILED and the rest still run. Never restarts.
    """
    if (actor or "").lower() in {"vex", "self", "pet", "assistant", "model"}:
        return {"ok": False, "reason": "vex cannot approve his own proposal",
                "message": "I can't approve my own proposals. That click has to be yours.",
                "applied": [], "failed": [], "drafted": []}
    bad = _consume_nonce(nonce, store, require_nonce)
    if bad:
        bad.setdefault("applied", [])
        bad.setdefault("failed", [])
        bad.setdefault("drafted", [])
        return bad
    snapshot = list(pending_proposals(store))
    ids = [str(i.get("id") or "") for i in snapshot if i.get("id")]
    if not ids:
        return {
            "ok": True, "applied": [], "failed": [], "drafted": [],
            "applied_count": 0, "failed_count": 0, "count": 0,
            "message": "No pending proposals to approve.",
        }
    applied: list[str] = []
    failed: list[dict[str, Any]] = []
    drafted: list[str] = []
    total = len(ids)
    for n, pid in enumerate(ids, 1):
        if on_progress:
            try:
                on_progress(f"Approving #{pid} ({n} of {total})…")
            except Exception:
                pass
        try:
            r = handle_approve(
                pid, actor=actor, store=store, require_nonce=False,
                apply_now=apply_now, root=root, restart=False,
                run_tests=run_tests, implementer=implementer,
            )
        except Exception as exc:
            r = {"ok": False, "reason": type(exc).__name__,
                 "message": f"I couldn't approve #{pid}: {type(exc).__name__}."}
        item = (r.get("item") if isinstance(r.get("item"), dict) else None) or get(pid, store) or {}
        status = str(item.get("status") or "")
        reason = str(r.get("reason") or item.get("note") or "refused")
        if r.get("ok") and status == "applied":
            applied.append(pid)
        elif r.get("ok") and (is_idea(item) or r.get("code_proposal") or r.get("idea_approved") or status == "approved"):
            drafted.append(pid)
        else:
            failed.append({
                "id": pid,
                "reason": reason,
                "message": r.get("message") or reason,
            })
    parts = [f"{len(applied)} applied", f"{len(failed)} failed"]
    if drafted:
        parts.append(f"{len(drafted)} idea{'s' if len(drafted) != 1 else ''} approved (code draft filed)")
    summary = ", ".join(parts) + "."
    if failed:
        bits = [f"#{row['id']}: {row.get('reason') or 'failed'}" for row in failed]
        summary += " " + "; ".join(bits) + "."
    if on_progress:
        try:
            on_progress(summary)
        except Exception:
            pass
    try:
        _audit("approve_all", not failed, f"{len(applied)} applied, {len(failed)} failed, {len(drafted)} drafted")
    except Exception:
        pass
    return {
        "ok": not failed,
        "applied": applied,
        "failed": failed,
        "drafted": drafted,
        "applied_count": len(applied),
        "failed_count": len(failed),
        "count": total,
        "message": summary,
    }
