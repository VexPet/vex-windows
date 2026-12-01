"""Batch 34: long-term memory index (local only).

Pure stdlib: SQLite FTS5 with BM25 ranking. Nothing leaves the PC.

Privacy: the index never stores plaintext. Each chunk's text is DPAPI
encrypted through the existing MemoryStore (store._enc/_dec), and the FTS5
column holds keyed (HMAC) word tokens instead of words. The HMAC key is a
random 32-byte value kept in the DPAPI-encrypted kv table, so the index file
alone reveals nothing readable. Queries are tokenised + hashed the same way,
so BM25 ranking still works.

Sources: Vex's own memories/notes, chat history, and an opt-in watched folder
(off by default; default folder <data dir>/notes). Secret-looking text and
files are skipped. Answers are composed by the LOCAL brain only
(qwen2.5:1.5b on localhost) and fall back to listing snippets.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import math
import operator
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

LOCAL_MODEL = "qwen2.5:1.5b"
DB_NAME = "vex_ltm.sqlite"
KV_KEY = "ltm_hmac_key"
KV_FOLDER_ON = "ltm_folder_on"
KV_FOLDER_PATH = "ltm_folder_path"
KV_LAST_SYNC = "ltm_last_sync"
KV_FORGOTTEN = "ltm_forgotten"
CHUNK_CHARS = 600
MAX_DOCS = 6000
MAX_FILES = 200
MAX_FILE_BYTES = 256 * 1024
FILE_EXTS = {".txt", ".md", ".markdown", ".log", ".csv"}
SECRET_NAME = re.compile(r"(secret|password|passwd|token|credential|apikey|api_key|\.env$|\.key$|\.pem$|phone_url|wallet|seed)", re.I)
_WORD = re.compile(r"[a-z0-9][a-z0-9'_-]{1,40}", re.I)
_STOP = {
    "the", "and", "for", "you", "your", "are", "was", "that", "this", "with", "what",
    "about", "know", "have", "has", "had", "from", "but", "not", "can", "will", "just",
    "vex", "its", "it's", "our", "his", "her", "they", "them", "who", "how", "why",
    "when", "where", "did", "does", "any", "all", "out", "get", "got", "into", "than",
}

_lock = threading.RLock()
_sync_busy = threading.Event()


# ---------------------------------------------------------------------------
# plumbing
# ---------------------------------------------------------------------------

def db_path(store: Any) -> Path:
    override = os.environ.get("VEX_LTM_DB")
    if override:
        return Path(override)
    base = getattr(store, "path", None)
    if base:
        return Path(base).with_name(DB_NAME)
    import vex_memory
    return vex_memory._save_dir() / DB_NAME


def fts5_available() -> bool:
    try:
        con = sqlite3.connect(":memory:")
        try:
            con.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
            return True
        finally:
            con.close()
    except Exception:
        return False


def _connect(store: Any) -> sqlite3.Connection:
    path = db_path(store)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=10)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA cache_size=-512")  # ~512 KB page cache: keep RAM low
    con.execute(
        "CREATE TABLE IF NOT EXISTS docs (id INTEGER PRIMARY KEY, source TEXT NOT NULL, "
        "ref TEXT NOT NULL, chunk INTEGER NOT NULL DEFAULT 0, mtime REAL NOT NULL DEFAULT 0, "
        "added REAL NOT NULL, blob BLOB NOT NULL)"
    )
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS docs_ref ON docs(source, ref, chunk)")
    con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(tok)")
    con.execute("CREATE TABLE IF NOT EXISTS vecs (doc_id INTEGER PRIMARY KEY, model TEXT NOT NULL, blob BLOB NOT NULL)")
    return con


def _key(store: Any) -> bytes:
    raw = store.get_kv(KV_KEY) if store is not None else None
    if isinstance(raw, str) and len(raw) >= 32:
        return bytes.fromhex(raw)
    k = secrets.token_hex(32)
    store.set_kv(KV_KEY, k)
    return bytes.fromhex(k)


def words(text: str) -> list[str]:
    out = []
    for w in _WORD.findall((text or "").lower()):
        w = w.strip("'_-")
        if len(w) < 2 or w in _STOP:
            continue
        if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return out


def hashed_tokens(text: str, key: bytes) -> list[str]:
    return ["t" + hmac.new(key, w.encode("utf-8"), hashlib.sha256).hexdigest()[:16] for w in words(text)]


def _looks_secret(text: str) -> bool:
    try:
        import vex_clipboard
        flagged, _ = vex_clipboard.looks_like_secret(text)
        if flagged:
            return True
    except Exception:
        pass
    return bool(re.search(r"(sk|rk|pk)_(live|test)_[A-Za-z0-9]{8,}|gsk_[A-Za-z0-9]{10,}|-----BEGIN", text or ""))


def chunks(text: str, size: int = CHUNK_CHARS) -> list[str]:
    text = " ".join((text or "").split())
    if not text:
        return []
    if len(text) <= size:
        return [text]
    out, i = [], 0
    while i < len(text) and len(out) < 40:
        piece = text[i:i + size]
        if i + size < len(text):
            cut = piece.rfind(". ")
            if cut > size * 0.5:
                piece = piece[:cut + 1]
        out.append(piece.strip())
        i += max(1, len(piece))
    return [c for c in out if c]


def _ref_hash(text: str) -> str:
    return hashlib.sha1(" ".join((text or "").lower().split()).encode("utf-8")).hexdigest()[:20]


def _forgotten(store: Any) -> set[str]:
    raw = store.get_kv(KV_FORGOTTEN, []) if store is not None else []
    return set(raw if isinstance(raw, list) else [])


# ---------------------------------------------------------------------------
# indexing
# ---------------------------------------------------------------------------

def add_text(store: Any, text: str, *, source: str = "note", ref: str = "",
             mtime: float = 0.0, con: sqlite3.Connection | None = None) -> int:
    """Index text (chunked). Returns chunks added. Skips secrets and forgotten items."""
    text = (text or "").strip()
    if not text or store is None or _looks_secret(text):
        return 0
    ref = ref or _ref_hash(text)
    gone = _forgotten(store)
    own = con is None
    con = con or _connect(store)
    key = _key(store)
    added = 0
    try:
        with _lock:
            for i, piece in enumerate(chunks(text)):
                if _ref_hash(piece) in gone or _looks_secret(piece):
                    continue
                row = con.execute("SELECT id FROM docs WHERE source=? AND ref=? AND chunk=?",
                                  (source, ref, i)).fetchone()
                if row:
                    continue
                cur = con.execute(
                    "INSERT INTO docs(source, ref, chunk, mtime, added, blob) VALUES (?,?,?,?,?,?)",
                    (source, ref, i, float(mtime or 0), time.time(),
                     store._enc({"text": piece, "source": source})),
                )
                con.execute("INSERT INTO docs_fts(rowid, tok) VALUES (?, ?)",
                            (cur.lastrowid, " ".join(hashed_tokens(piece, key))))
                added += 1
            con.commit()
            _cap(con)
    finally:
        if own:
            con.close()
    return added


def _cap(con: sqlite3.Connection) -> None:
    n = con.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
    if n <= MAX_DOCS:
        return
    extra = n - MAX_DOCS
    ids = [r[0] for r in con.execute(
        "SELECT id FROM docs WHERE source='chat' ORDER BY added ASC LIMIT ?", (extra,))]
    if len(ids) < extra:
        ids += [r[0] for r in con.execute(
            "SELECT id FROM docs WHERE source!='chat' ORDER BY added ASC LIMIT ?", (extra - len(ids),))]
    _delete_ids(con, ids)
    con.commit()


def _delete_ids(con: sqlite3.Connection, ids: list[int]) -> None:
    for i in ids:
        con.execute("DELETE FROM docs WHERE id=?", (i,))
        con.execute("DELETE FROM docs_fts WHERE rowid=?", (i,))
        con.execute("DELETE FROM vecs WHERE doc_id=?", (i,))
        _VEC_CACHE.pop(int(i), None)


def folder_enabled(store: Any) -> bool:
    return bool(store.get_kv(KV_FOLDER_ON, False)) if store is not None else False


def folder_path(store: Any) -> Path:
    raw = store.get_kv(KV_FOLDER_PATH, "") if store is not None else ""
    if raw:
        return Path(str(raw))
    try:
        import vex_memory
        return vex_memory._save_dir() / "notes"
    except Exception:
        return Path.home() / "VexNotes"


def set_folder(store: Any, on: bool, path: str = "") -> str:
    store.set_kv(KV_FOLDER_ON, bool(on))
    if path:
        store.set_kv(KV_FOLDER_PATH, str(Path(path).expanduser()))
    p = folder_path(store)
    if on:
        try:
            p.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        return f"Watching {p} for .txt/.md notes (up to {MAX_FILES} files, secrets skipped)."
    return "Folder watching is off. Notes and chat still go in the memory index."


def _sync_folder(store: Any, con: sqlite3.Connection) -> int:
    if not folder_enabled(store):
        return 0
    root = folder_path(store)
    if not root.is_dir():
        return 0
    added = 0
    seen: set[str] = set()
    count = 0
    for p in sorted(root.rglob("*")):
        if count >= MAX_FILES:
            break
        try:
            if not p.is_file() or p.suffix.lower() not in FILE_EXTS or SECRET_NAME.search(p.name):
                continue
            st = p.stat()
            if st.st_size > MAX_FILE_BYTES:
                continue
        except OSError:
            continue
        count += 1
        ref = "file:" + hashlib.sha1(str(p).encode("utf-8")).hexdigest()[:20]
        seen.add(ref)
        row = con.execute("SELECT MAX(mtime) FROM docs WHERE source='file' AND ref=?", (ref,)).fetchone()
        if row and row[0] and abs(float(row[0]) - st.st_mtime) < 0.5:
            continue
        ids = [r[0] for r in con.execute("SELECT id FROM docs WHERE source='file' AND ref=?", (ref,))]
        _delete_ids(con, ids)
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        added += add_text(store, f"[{p.name}] " + text, source="file", ref=ref, mtime=st.st_mtime, con=con)
    stale = [r[0] for r in con.execute("SELECT id, ref FROM docs WHERE source='file'") if r[1] not in seen]
    if stale:
        _delete_ids(con, stale)
        con.commit()
    return added


def _iter_memories(store: Any) -> list[str]:
    try:
        rows = store.list_memories(limit=400)
    except Exception:
        return []
    out = []
    for r in rows:
        if r.get("sensitive") or r.get("pending"):
            continue
        t = (r.get("text") or "").strip()
        if t:
            out.append(t)
    return out


def _iter_chat(limit: int = 300) -> list[str]:
    try:
        import cloud
        hist = cloud._load_history()
    except Exception:
        return []
    out = []
    for m in hist[-limit:]:
        if m.get("role") not in ("user", "assistant"):
            continue
        c = (m.get("content") or "").strip()
        if len(c) >= 12:
            out.append(("You: " if m.get("role") == "user" else "Vex: ") + c[:1200])
    return out


def sync(store: Any, *, chat_fn: Callable[[], list[str]] | None = None,
         embed_fn: Callable[[list[str]], list[list[float]] | None] | None = None) -> dict[str, int]:
    """Incremental index refresh. Safe to call from a background thread."""
    if store is None or not fts5_available():
        return {"notes": 0, "chat": 0, "files": 0}
    if _sync_busy.is_set():
        return {"notes": 0, "chat": 0, "files": 0, "busy": 1}
    _sync_busy.set()
    try:
        con = _connect(store)
        try:
            n = sum(add_text(store, t, source="note", con=con) for t in _iter_memories(store))
            c = sum(add_text(store, t, source="chat", con=con) for t in (chat_fn or _iter_chat)())
            f = _sync_folder(store, con)
        finally:
            con.close()
        store.set_kv(KV_LAST_SYNC, time.time())
        e = embed_pending(store, embed_fn=embed_fn)
        return {"notes": n, "chat": c, "files": f, "embedded": e}
    finally:
        _sync_busy.clear()


# ---------------------------------------------------------------------------
# retrieval / forget / status
# ---------------------------------------------------------------------------

def _bm25_search(store: Any, query: str, k: int = 5) -> list[dict[str, Any]]:
    if store is None or not fts5_available():
        return []
    key = _key(store)
    toks = sorted(set(hashed_tokens(query, key)))
    if not toks:
        return []
    match = " OR ".join(toks)
    con = _connect(store)
    try:
        rows = con.execute(
            "SELECT d.id, d.source, d.blob, bm25(docs_fts) AS score FROM docs_fts "
            "JOIN docs d ON d.id = docs_fts.rowid WHERE docs_fts MATCH ? "
            "ORDER BY score LIMIT ?", (match, int(max(1, k)) * 2),
        ).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        con.close()
    out, seen = [], set()
    for rid, src, blob, score in rows:
        try:
            text = (store._dec(blob) or {}).get("text") or ""
        except Exception:
            continue
        h = _ref_hash(text)
        if not text or h in seen:
            continue
        seen.add(h)
        out.append({"id": rid, "source": src, "text": text, "score": round(float(score), 3)})
        if len(out) >= k:
            break
    return out


def forget(store: Any, query: str) -> int:
    """Delete best-matching index chunks and remember not to re-index them."""
    hits = _bm25_search(store, query, k=3)  # never blocks on Ollama (UI-thread safe)
    if not hits:
        return 0
    top = hits[0]["score"]
    chosen = [h for h in hits if h["score"] <= top * 0.6 or h is hits[0]]  # bm25 is negative; lower = better
    gone = _forgotten(store)
    con = _connect(store)
    try:
        with _lock:
            _delete_ids(con, [h["id"] for h in chosen])
            con.commit()
    finally:
        con.close()
    for h in chosen:
        gone.add(_ref_hash(h["text"]))
    store.set_kv(KV_FORGOTTEN, sorted(gone)[-2000:])
    return len(chosen)



# ---------------------------------------------------------------------------
# Batch 35: semantic search (Ollama embeddings, localhost only) + hybrid ranking
# ---------------------------------------------------------------------------

EMBED_MODEL = "all-minilm"       # ~46 MB, 384-dim; fits an 8 GB laptop with room to spare
EMBED_KEEP_ALIVE = "20s"         # unload quickly; never sits in RAM
EMBED_BATCH = 16
EMBED_PER_SYNC = 96
EMBED_TIMEOUT = 20.0
QUERY_EMBED_TIMEOUT = 6.0
MAX_VECS = MAX_DOCS
MIN_COSINE = 0.30
RRF_K = 60
KV_SEMANTIC = "ltm_semantic_on"

_VEC_CACHE: dict[int, tuple[Any, float]] = {}   # doc_id -> (int8 array, norm)
_VEC_LOADED: dict[str, Any] = {"path": "", "model": ""}


def semantic_enabled(store: Any) -> bool:
    return bool(store.get_kv(KV_SEMANTIC, True)) if store is not None else False


def embed_model() -> str:
    try:
        import vex_ollama
        return str(vex_ollama._cfg().get("embed_model") or EMBED_MODEL).strip() or EMBED_MODEL
    except Exception:
        return EMBED_MODEL


def _default_embed(texts: list[str], *, timeout: float = EMBED_TIMEOUT) -> list[list[float]] | None:
    import vex_ollama
    r = vex_ollama.embed(texts, model=embed_model(), keep_alive=EMBED_KEEP_ALIVE, timeout=timeout)
    return r.get("embeddings") if r.get("ok") else None


def model_available() -> bool:
    if os.environ.get("VEX_TEST_NO_OLLAMA"):
        return False
    try:
        import vex_ollama
        return bool(vex_ollama.has_model(embed_model()))
    except Exception:
        return False


def quantize(vec: list[float]) -> tuple[bytes, float]:
    """int8 quantise (per-vector scale). 384 floats -> 384 bytes."""
    m = max((abs(x) for x in vec), default=0.0) or 1.0
    scale = m / 127.0
    q = bytes((int(round(x / scale)) & 0xFF) for x in vec)
    return q, scale


def _to_array(q: bytes):
    import array
    a = array.array("b")
    a.frombytes(q)
    return a


def _norm(a) -> float:
    return math.sqrt(sum(x * x for x in a)) or 1.0


def _store_vec(store: Any, con: sqlite3.Connection, doc_id: int, vec: list[float], model: str) -> None:
    q, scale = quantize(vec)
    blob = store._enc({"q": base64.b64encode(q).decode("ascii"), "s": scale, "d": len(vec)})
    con.execute("INSERT OR REPLACE INTO vecs(doc_id, model, blob) VALUES (?,?,?)", (doc_id, model, blob))
    a = _to_array(q)
    _VEC_CACHE[int(doc_id)] = (a, _norm(a))


def embed_pending(store: Any, *, embed_fn: Callable[[list[str]], list[list[float]] | None] | None = None,
                  limit: int = EMBED_PER_SYNC) -> int:
    """Embed chunks that have no vector yet. Background thread only. Fails soft."""
    if store is None or not semantic_enabled(store):
        return 0
    if embed_fn is None:
        if not model_available():
            return 0
        embed_fn = _default_embed
    model = embed_model()
    con = _connect(store)
    done = 0
    try:
        rows = con.execute(
            "SELECT d.id, d.blob FROM docs d LEFT JOIN vecs v ON v.doc_id = d.id AND v.model = ? "
            "WHERE v.doc_id IS NULL ORDER BY d.added DESC LIMIT ?", (model, int(limit))).fetchall()
        for i in range(0, len(rows), EMBED_BATCH):
            batch = rows[i:i + EMBED_BATCH]
            texts, ids = [], []
            for rid, blob in batch:
                try:
                    texts.append(((store._dec(blob) or {}).get("text") or "")[:1000])
                    ids.append(rid)
                except Exception:
                    continue
            if not texts:
                continue
            vecs = embed_fn(texts)
            if not vecs or len(vecs) != len(texts):
                break
            with _lock:
                for rid, v in zip(ids, vecs):
                    if v:
                        _store_vec(store, con, rid, list(v), model)
                        done += 1
                con.commit()
    finally:
        con.close()
    return done


def _load_cache(store: Any) -> None:
    path = str(db_path(store))
    model = embed_model()
    if _VEC_LOADED.get("path") == path and _VEC_LOADED.get("model") == model:
        return
    _VEC_CACHE.clear()
    con = _connect(store)
    try:
        for rid, blob in con.execute("SELECT doc_id, blob FROM vecs WHERE model=? ORDER BY doc_id DESC LIMIT ?",
                                     (model, MAX_VECS)):
            try:
                row = store._dec(blob) or {}
                a = _to_array(base64.b64decode(row.get("q") or ""))
                if len(a):
                    _VEC_CACHE[int(rid)] = (a, _norm(a))
            except Exception:
                continue
    finally:
        con.close()
    _VEC_LOADED.update(path=path, model=model)


def warm_cache(store: Any) -> int:
    """Decrypt vectors into the small int8 RAM cache (background thread)."""
    try:
        _load_cache(store)
    except Exception:
        return 0
    return len(_VEC_CACHE)


def _semantic_ids(store: Any, query: str, k: int, embed_fn) -> list[tuple[int, float]]:
    try:
        qv = (embed_fn or (lambda t: _default_embed(t, timeout=QUERY_EMBED_TIMEOUT)))([query[:500]])
    except Exception:
        qv = None
    if not qv or not qv[0]:
        return []
    _load_cache(store)
    if not _VEC_CACHE:
        return []
    q, _ = quantize(list(qv[0]))
    qa = _to_array(q)
    qn = _norm(qa)
    mul = operator.mul
    scored = []
    for rid, (a, n) in list(_VEC_CACHE.items()):
        if len(a) != len(qa):
            continue
        c = sum(map(mul, qa, a)) / (qn * n)
        if c >= MIN_COSINE:
            scored.append((rid, c))
    scored.sort(key=lambda x: -x[1])
    return scored[:k]


def _fetch(store: Any, ids: list[int]) -> dict[int, dict[str, Any]]:
    if not ids:
        return {}
    con = _connect(store)
    try:
        q = "SELECT id, source, blob FROM docs WHERE id IN (%s)" % ",".join("?" * len(ids))
        out = {}
        for rid, src, blob in con.execute(q, ids):
            try:
                out[rid] = {"id": rid, "source": src, "text": (store._dec(blob) or {}).get("text") or ""}
            except Exception:
                continue
        return out
    finally:
        con.close()


def search(store: Any, query: str, k: int = 5, *, semantic: bool | None = None,
           embed_fn: Callable[[list[str]], list[list[float]] | None] | None = None) -> list[dict[str, Any]]:
    """Hybrid search: BM25 (FTS5) + cosine (embeddings), fused with reciprocal-rank fusion.

    Falls back to BM25 alone when the embedding model is missing, Ollama is down,
    semantic search is off, or the query embedding times out. Can block for an
    Ollama call, so callers on the Tk thread must use semantic=False.
    """
    lex = _bm25_search(store, query, k=max(k * 3, 10))
    use_sem = semantic_enabled(store) if semantic is None else bool(semantic)
    if not use_sem or store is None:
        return lex[:k]
    if embed_fn is None and not model_available():
        return lex[:k]
    sem = _semantic_ids(store, query, max(k * 3, 10), embed_fn)
    if not sem:
        return lex[:k]
    fused: dict[int, float] = {}
    for rank, h in enumerate(lex):
        fused[h["id"]] = fused.get(h["id"], 0.0) + 1.0 / (RRF_K + rank + 1)
    cos = dict(sem)
    for rank, (rid, _c) in enumerate(sem):
        fused[rid] = fused.get(rid, 0.0) + 1.0 / (RRF_K + rank + 1)
    known = {h["id"]: h for h in lex}
    missing = [rid for rid in fused if rid not in known]
    known.update(_fetch(store, missing))
    out, seen = [], set()
    for rid, score in sorted(fused.items(), key=lambda x: -x[1]):
        h = known.get(rid)
        if not h or not h.get("text"):
            continue
        hsh = _ref_hash(h["text"])
        if hsh in seen:
            continue
        seen.add(hsh)
        row = dict(h)
        row["rrf"] = round(score, 5)
        if rid in cos:
            row["cosine"] = round(cos[rid], 3)
        out.append(row)
        if len(out) >= k:
            break
    return out


def semantic_status(store: Any) -> dict[str, Any]:
    n = 0
    try:
        con = _connect(store)
        try:
            n = con.execute("SELECT COUNT(*) FROM vecs WHERE model=?", (embed_model(),)).fetchone()[0]
        finally:
            con.close()
    except Exception:
        n = 0
    return {"on": semantic_enabled(store), "model": embed_model(), "available": model_available(), "vectors": n}


def status(store: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"fts5": fts5_available(), "counts": {}, "bytes": 0,
                           "folder_on": folder_enabled(store) if store is not None else False,
                           "folder": str(folder_path(store)) if store is not None else "",
                           "last_sync": store.get_kv(KV_LAST_SYNC, 0) if store is not None else 0,
                           "model": LOCAL_MODEL}
    if store is None or not out["fts5"]:
        return out
    con = _connect(store)
    try:
        for src, n in con.execute("SELECT source, COUNT(*) FROM docs GROUP BY source"):
            out["counts"][src] = n
    finally:
        con.close()
    try:
        p = db_path(store)
        out["bytes"] = sum(q.stat().st_size for q in p.parent.glob(p.name + "*"))
    except OSError:
        pass
    return out


def status_line(store: Any) -> str:
    s = status(store)
    if not s["fts5"]:
        return "Memory index unavailable: this Python's SQLite has no FTS5."
    c = s["counts"]
    total = sum(c.values())
    when = ""
    if s["last_sync"]:
        when = time.strftime(" Last sync %H:%M.", time.localtime(float(s["last_sync"])))
    folder = f"folder ON ({s['folder']})" if s["folder_on"] else "folder off"
    ss = semantic_status(store)
    if not ss["on"]:
        sem = "semantic search off (BM25 only)"
    elif ss["available"]:
        sem = f"hybrid BM25+semantic ({ss['model']}, {ss['vectors']} vectors)"
    else:
        sem = f"semantic model {ss['model']} not installed, so BM25 only"
    return (f"Memory index: {total} snippets (notes {c.get('note', 0)}, chat {c.get('chat', 0)}, "
            f"files {c.get('file', 0)}), {s['bytes'] // 1024} KB, encrypted; {folder}; "
            f"answers by local {LOCAL_MODEL}; {sem}.{when}")


# ---------------------------------------------------------------------------
# grounded answers (local brain only)
# ---------------------------------------------------------------------------

def _local_chat(messages: list[dict[str, str]]) -> dict[str, Any]:
    import vex_ollama
    return vex_ollama.chat(messages, model=LOCAL_MODEL, timeout=90)


def build_messages(query: str, snippets: list[dict[str, Any]]) -> list[dict[str, str]]:
    lines = [f"[{i + 1}] ({s.get('source') or 'note'}) {(s.get('text') or '')[:500]}" for i, s in enumerate(snippets[:5])]
    return [
        {"role": "system", "content": (
            "You are Vex, a small desktop companion. Answer ONLY from the numbered snippets. "
            "If they do not contain the answer, say you do not know. 1-3 short sentences. "
            "Never invent facts. Never reveal keys or passwords.")},
        {"role": "user", "content": "Snippets:\n" + "\n".join(lines) + f"\n\nQuestion: what do I know about {query}?"},
    ]


def fallback_answer(query: str, snippets: list[dict[str, Any]]) -> str:
    bits = [f"• ({s.get('source') or 'note'}) " + (s.get("text") or "")[:160] for s in snippets[:5]]
    return f"Here's what my memory holds on {query or 'that'}:\n" + "\n".join(bits)


def answer(query: str, snippets: list[dict[str, Any]], *,
           chat_fn: Callable[[list[dict[str, str]]], dict[str, Any]] | None = None) -> str:
    if not snippets:
        return f"I don't have a solid trace of {query or 'that'} yet. Tell me with “Vex, remember: …” and I'll keep it."
    try:
        r = (chat_fn or _local_chat)(build_messages(query, snippets))
    except Exception:
        r = {"ok": False}
    text = " ".join(str((r or {}).get("text") or "").split()) if (r or {}).get("ok") else ""
    if not text:
        return fallback_answer(query, snippets)
    if _looks_secret(text):
        return fallback_answer(query, snippets)
    src = ", ".join(sorted({s.get("source") or "note" for s in snippets[:5]}))
    return f"{text[:600]} (from {len(snippets[:5])} memory snippets: {src})"
