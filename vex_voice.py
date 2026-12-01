"""Local, offline push-to-talk speech for Vex.

Engine: Vosk small English (`vosk-model-small-en-us-0.15`, ~40 MB).
Chosen over faster-whisper tiny.int8 because it has no PyTorch/CTranslate2
stack, streams from the mic on a dual-core U-series CPU, and unloads
cleanly so RAM can drop after a few idle minutes.

The mic and model load on first use. They unload after IDLE_UNLOAD
seconds if the opt-in wake phrase is off. Audio is kept in memory only
— never written to disk. Transcripts go through the same chat pipeline
as typed text; this module never calls a cloud STT service.
"""
from __future__ import annotations

import io
import json
import os
import re
import struct
import threading
import time
import wave
from pathlib import Path
from typing import Any, Callable

SAMPLE_RATE = 16_000
IDLE_UNLOAD = 5 * 60
MAX_UTTERANCE = 20.0
SILENCE_IDLE = 1.4
TALK_WINDOW_S = 30.0
TALK_SILENCE_S = 2.5  # end a TALK window after this much silence once speech was heard
NOTHING_HEARD = "I didn't hear anything."
HOTKEY_NAME = "Ctrl+Alt+V"
MODEL_NAME = "vosk-model-small-en-us-0.15"
ENGINE = "vosk-small-en-us"

KV_ENABLED = "voice_enabled"
KV_WAKE = "voice_wake_enabled"

# Control / Alt / V
_MOD_ALT = 0x0001
_MOD_CONTROL = 0x0002
_MOD_NOREPEAT = 0x4000
_VK_V = 0x56
_VK_CONTROL = 0x11
_VK_MENU = 0x12
_WM_HOTKEY = 0x0312
_HOTKEY_ID = 0x56455825  # unique 'VEX%'
_PM_REMOVE = 0x0001

_enabled: bool | None = None
_wake_enabled: bool | None = None
_model: Any = None
_model_lock = threading.Lock()
_last_used = 0.0
_listening = False
_listen_mode = ""  # "ptt" | "wake" | ""
_indicator = "idle"  # idle | loading | listening | error
_indicator_text = ""
_stop_listen = threading.Event()
_hotkey_stop = threading.Event()
_wake_stop = threading.Event()
_wake_yield = threading.Event()
_hotkey_thread: threading.Thread | None = None
_wake_thread: threading.Thread | None = None
_hotkey_api: Any = None
_app_ref: Any = None
_wake_holds_mic = False
_listen_started = 0.0
_listen_deadline = 0.0
_heard_speech = False


def _kv(store: Any | None, key: str, default: Any = None) -> Any:
    if store is None:
        return default
    try:
        val = store.get_kv(key, default)
        return default if val is None else val
    except Exception:
        return default


def _set(store: Any | None, key: str, value: Any) -> None:
    if store is None:
        return
    try:
        store.set_kv(key, value)
    except Exception:
        pass


def _store_of(app: Any | None = None) -> Any:
    if app is not None:
        store = getattr(app, "memory_store", None)
        if store is not None:
            return store
    try:
        import vex_memory
        return vex_memory.get_store()
    except Exception:
        return None


def models_dir() -> Path:
    root = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_STATE_HOME") or str(Path.home())
    return Path(root) / "Vex" / "models"


def model_path() -> Path:
    return models_dir() / MODEL_NAME


def engine_available() -> bool:
    try:
        import vosk  # noqa: F401
        return True
    except Exception:
        return False


def model_installed() -> bool:
    path = model_path()
    return path.is_dir() and ((path / "am").exists() or (path / "conf").exists() or (path / "graph").exists())


def is_enabled(store: Any | None = None) -> bool:
    global _enabled
    if _enabled is not None:
        return bool(_enabled)
    val = _kv(store, KV_ENABLED, True)
    _enabled = bool(val if val is not None else True)
    return _enabled


def set_enabled(on: bool, store: Any | None = None, app: Any | None = None) -> bool:
    global _enabled
    _enabled = bool(on)
    _set(store, KV_ENABLED, _enabled)
    if not _enabled:
        stop_listen()
        stop_wake()
        unload()
        stop_hotkey()
    else:
        start_hotkey(app)
        if is_wake_enabled(store):
            start_wake(app)
    return _enabled


def is_wake_enabled(store: Any | None = None) -> bool:
    global _wake_enabled
    if _wake_enabled is not None:
        return bool(_wake_enabled)
    val = _kv(store, KV_WAKE, False)
    _wake_enabled = bool(val)
    return _wake_enabled


def set_wake_enabled(on: bool, store: Any | None = None, app: Any | None = None) -> bool:
    global _wake_enabled
    _wake_enabled = bool(on)
    _set(store, KV_WAKE, _wake_enabled)
    if _wake_enabled and is_enabled(store):
        start_wake(app)
    else:
        stop_wake()
        if not listening():
            # Wake off: allow the idle unloader to drop the model later.
            touch()
    return _wake_enabled


def indicator() -> str:
    return _indicator


def indicator_label() -> str:
    return _indicator_text or ""


def listening() -> bool:
    return bool(_listening)


def listen_remaining(now: float | None = None) -> float:
    """Seconds left in the current TALK window, or 0."""
    if not _listening or _listen_deadline <= 0:
        return 0.0
    ts = time.time() if now is None else float(now)
    return max(0.0, float(_listen_deadline) - ts)


def listen_status() -> dict[str, Any]:
    """Cheap snapshot for the menu and PWA. No audio, no wake-phrase text."""
    remaining = listen_remaining()
    mode = str(_listen_mode or "")
    talk = mode in {"talk", "toggle"}
    label = indicator_label() or ""
    if _indicator == "listening" and talk and remaining > 0 and "s" not in label:
        label = f"listening… {int(remaining + 0.49)}s"
    elif _indicator == "listening" and not label:
        label = "listening…"
    elif _indicator == "loading" and not label:
        label = "loading voice…"
    return {
        "enabled": bool(is_enabled()),
        "listening": bool(_listening),
        "mode": mode,
        "remaining_s": int(remaining + 0.49) if talk and _listening else 0,
        "label": label,
        "loading": _indicator == "loading",
    }


def is_talk_mode(mode: str | None = None) -> bool:
    return str(mode if mode is not None else _listen_mode or "") in {"talk", "toggle"}


_SPLIT_COMMANDS = re.compile(r"\s*(?:,\s*)?(?:\band then\b|\bthen\b)\s*", re.IGNORECASE)


def split_spoken_commands(text: str) -> list[str]:
    """Split a transcript on pauses' wording: 'and then' / 'then'."""
    blob = " ".join((text or "").split()).strip()
    if not blob:
        return []
    parts = []
    for raw in _SPLIT_COMMANDS.split(blob):
        piece = raw.strip(" ,.-")
        if not piece:
            continue
        low = piece.lower()
        if low.startswith("hey vex"):
            piece = piece[7:].lstrip(" ,.-")
        if piece:
            parts.append(piece)
    return parts


def toggle_talk_window(app: Any | None = None) -> dict[str, Any]:
    """Tap TALK: start a 30s listen, or stop the current listen and transcribe."""
    global _app_ref
    if app is not None:
        _app_ref = app
    store = _store_of(app)
    if not is_enabled(store):
        return {
            "ok": False,
            "reason": "off",
            "message": status_line(store),
            "listening": False,
        }
    if listening():
        stop_listen()
        return {"ok": True, "stopped": True, "listening": True, "message": ""}
    result = start_listen(app, mode="talk")
    result.setdefault("stopped", False)
    result["listening"] = bool(result.get("ok"))
    return result


def model_loaded() -> bool:
    return _model is not None


def touch() -> None:
    global _last_used
    _last_used = time.time()


def last_used() -> float:
    return float(_last_used or 0.0)


def _set_indicator(state: str, text: str = "") -> None:
    global _indicator, _indicator_text
    _indicator = state
    _indicator_text = text
    app = _app_ref
    if app is None:
        return
    root = getattr(app, "root", None)

    def go() -> None:
        try:
            redraw = getattr(app, "redraw", None)
            if callable(redraw):
                redraw(force=True)
            menu = getattr(app, "menu", None)
            if menu is not None and getattr(app, "menu_open", False):
                refresh = getattr(menu, "refresh", None)
                if callable(refresh):
                    refresh()
        except Exception:
            pass

    try:
        if root is not None and hasattr(root, "after"):
            root.after(0, go)
        else:
            go()
    except Exception:
        pass


def _clean_error(exc: BaseException | None = None, *, denied: bool = False,
                 missing_mic: bool = False, missing_model: bool = False) -> str:
    if denied:
        return "Microphone permission was denied, so I couldn't listen."
    if missing_mic:
        return "I can't hear you — no microphone is available."
    if missing_model or not model_installed():
        return "The voice model is not installed, so I can't listen yet."
    if not engine_available():
        return "The local voice engine is not installed, so I can't listen yet."
    msg = str(exc or "").lower()
    if "denied" in msg or "access" in msg or "permission" in msg:
        return "Microphone permission was denied, so I couldn't listen."
    if "device" in msg or "portaudio" in msg or "no default" in msg or "invalid" in msg:
        return "I can't hear you — no microphone is available."
    return "I couldn't listen just then."


def _pcm_to_text(pcm: bytes, recognizer: Any | None = None) -> str:
    """Run Vosk on in-memory 16 kHz mono s16le PCM. No disk I/O."""
    rec = recognizer or _make_recognizer()
    if rec is None:
        return ""
    # Feed in modest chunks so a mock or real recognizer stays happy.
    step = 4000
    if pcm:
        for i in range(0, len(pcm), step):
            rec.AcceptWaveform(pcm[i:i + step])
    final = rec.FinalResult() if hasattr(rec, "FinalResult") else rec.Result()
    return _parse_vosk_text(final)


def _parse_vosk_text(raw: Any) -> str:
    if not raw:
        return ""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return " ".join(str(raw).split())
    elif isinstance(raw, dict):
        data = raw
    else:
        return ""
    text = (data.get("text") or data.get("partial") or "").strip()
    return " ".join(text.split())


def wav_bytes_to_pcm(data: bytes) -> bytes:
    """Decode a WAV sitting in memory. Never touches the filesystem."""
    with wave.open(io.BytesIO(data), "rb") as wf:
        channels = wf.getnchannels()
        sw = wf.getsampwidth()
        rate = wf.getframerate()
        frames = wf.readframes(wf.getnframes())
    if sw != 2:
        raise ValueError("wav must be 16-bit")
    pcm = frames
    if channels == 2:
        # Downmix stereo int16 to mono.
        samples = struct.unpack("<" + "h" * (len(pcm) // 2), pcm)
        mono = [(samples[i] + samples[i + 1]) // 2 for i in range(0, len(samples) - 1, 2)]
        pcm = struct.pack("<" + "h" * len(mono), *mono)
    elif channels != 1:
        raise ValueError("wav must be mono or stereo")
    if rate != SAMPLE_RATE:
        pcm = _resample_pcm16(pcm, rate, SAMPLE_RATE)
    return pcm


def _resample_pcm16(pcm: bytes, src: int, dest: int) -> bytes:
    if src == dest or not pcm:
        return pcm
    samples = struct.unpack("<" + "h" * (len(pcm) // 2), pcm)
    count = max(1, int(round(len(samples) * dest / float(src))))
    out = []
    if len(samples) == 1:
        out = [samples[0]] * count
    else:
        for i in range(count):
            pos = i * (len(samples) - 1) / float(count - 1)
            lo = int(pos)
            hi = min(lo + 1, len(samples) - 1)
            frac = pos - lo
            out.append(int(samples[lo] * (1.0 - frac) + samples[hi] * frac))
    return struct.pack("<" + "h" * len(out), *out)


def pcm_to_wav_bytes(pcm: bytes, rate: int = SAMPLE_RATE) -> bytes:
    """Wrap PCM in a WAV container, still in memory."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(rate))
        wf.writeframes(pcm)
    return buf.getvalue()


def recognize_pcm(pcm: bytes, *, recognizer: Any | None = None) -> str:
    return _pcm_to_text(pcm or b"", recognizer=recognizer)


def recognize_wav_bytes(data: bytes, *, recognizer: Any | None = None) -> str:
    return recognize_pcm(wav_bytes_to_pcm(data), recognizer=recognizer)


def _make_recognizer() -> Any | None:
    if not engine_available():
        return None
    model = load_model()
    if model is None:
        return None
    try:
        from vosk import KaldiRecognizer
        rec = KaldiRecognizer(model, SAMPLE_RATE)
        try:
            rec.SetWords(False)
        except Exception:
            pass
        return rec
    except Exception:
        return None


def load_model() -> Any | None:
    """Load the Vosk model once. Safe to call from a worker thread."""
    global _model
    if _model is not None:
        touch()
        return _model
    with _model_lock:
        if _model is not None:
            touch()
            return _model
        if not engine_available() or not model_installed():
            return None
        _set_indicator("loading", "loading voice…")
        try:
            from vosk import Model, SetLogLevel
            try:
                SetLogLevel(-1)
            except Exception:
                pass
            _model = Model(str(model_path()))
            touch()
            return _model
        except Exception:
            _model = None
            return None


def unload() -> None:
    """Drop the model so the process can give RAM back."""
    global _model
    stop_listen()
    with _model_lock:
        _model = None
    _set_indicator("idle", "")
    try:
        import gc
        gc.collect()
        gc.collect()
    except Exception:
        pass
    # Ask Windows to release unused pages. Kaldi may still hold some native
    # heap, but this is the same trim the rest of Vex uses after a cache drop.
    try:
        import vex_perf
        vex_perf._return_working_set_to_os()
    except Exception:
        pass


def maybe_unload(*, now: float | None = None, idle: float = IDLE_UNLOAD) -> bool:
    """Unload after a stretch of idle, unless the wake phrase is actively on."""
    if _model is None:
        return False
    if listening():
        return False
    if is_wake_enabled():
        return False
    ts = time.time() if now is None else float(now)
    if _last_used and (ts - _last_used) < float(idle):
        return False
    unload()
    return True


def _open_mic():
    import sounddevice as sd
    stream = sd.RawInputStream(
        samplerate=SAMPLE_RATE,
        channels=1,
        dtype="int16",
        blocksize=int(SAMPLE_RATE * 0.2),
    )
    stream.start()
    return stream


def _mic_error(exc: BaseException) -> tuple[bool, bool]:
    msg = str(exc).lower()
    denied = any(w in msg for w in ("denied", "access is denied", "permission", "not allowed"))
    missing = (not denied) and any(
        w in msg for w in ("no default", "device", "portaudio", "invalid", "not found", "no input")
    )
    return denied, missing


def start_listen(app: Any | None = None, *, mode: str = "ptt") -> dict[str, Any]:
    """Begin capturing. Idempotent. The worker thread owns the mic."""
    global _app_ref, _listening, _listen_mode
    global _listen_started, _listen_deadline, _heard_speech
    if app is not None:
        _app_ref = app
    store = _store_of(app)
    if not is_enabled(store):
        return {"ok": False, "reason": "off", "message": "Voice is off. Say “Vex, voice on” if you want me to listen."}
    if listening():
        return {"ok": True, "already": True}
    if not engine_available():
        msg = _clean_error()
        _set_indicator("error", msg)
        return {"ok": False, "reason": "no_engine", "message": msg}
    if not model_installed():
        msg = _clean_error(missing_model=True)
        _set_indicator("error", msg)
        return {"ok": False, "reason": "no_model", "message": msg}
    _stop_listen.clear()
    if mode == "toggle":
        mode = "talk"
    _listen_started = 0.0
    _listen_deadline = 0.0
    _heard_speech = False
    _listen_mode = mode
    _listening = True
    _set_indicator("loading", "loading voice…")
    thread = threading.Thread(target=_listen_loop, args=(mode,), daemon=True, name="vex-voice")
    thread.start()
    return {"ok": True}


def stop_listen() -> None:
    _stop_listen.set()


def _listen_loop(mode: str) -> None:
    global _listening, _indicator_text
    global _listen_started, _listen_deadline, _heard_speech
    stream = None
    rec = None
    try:
        rec = _make_recognizer()
        if rec is None:
            msg = _clean_error(missing_model=not model_installed())
            _set_indicator("error", msg)
            _notify_line(msg)
            return
        # If the wake-phrase loop has the mic, ask it to yield, then wait.
        _wake_yield.set()
        deadline = time.time() + 1.2
        while _wake_holds_mic and time.time() < deadline:
            time.sleep(0.05)
        try:
            stream = _open_mic()
        except Exception as exc:
            denied, missing = _mic_error(exc)
            msg = _clean_error(exc, denied=denied, missing_mic=missing)
            _set_indicator("error", msg)
            _notify_line(msg)
            return
        talk = is_talk_mode(mode)
        started = time.time()
        _listen_started = started
        _listen_deadline = (started + TALK_WINDOW_S) if talk else 0.0
        if talk:
            _set_indicator("listening", f"listening… {int(TALK_WINDOW_S)}s")
        else:
            _set_indicator("listening", "listening…")
        touch()
        last_voice = started
        _heard_speech = False
        chunks: list[bytes] = []
        phrases: list[str] = []
        while not _stop_listen.is_set():
            now = time.time()
            if talk and _listen_deadline and now >= _listen_deadline:
                break
            if (not talk) and mode == "ptt" and (now - started) > MAX_UTTERANCE:
                break
            if talk:
                left = max(0.0, _listen_deadline - now)
                # Update the label only — do not schedule a UI redraw from this thread.
                _indicator_text = f"listening… {int(left + 0.49)}s"
            try:
                data, _overflowed = stream.read(int(SAMPLE_RATE * 0.2))
            except Exception as exc:
                denied, missing = _mic_error(exc)
                if denied or missing:
                    msg = _clean_error(exc, denied=denied, missing_mic=missing)
                    _set_indicator("error", msg)
                    _notify_line(msg)
                    return
                break
            raw = bytes(data) if not isinstance(data, (bytes, bytearray)) else bytes(data)
            if not raw:
                continue
            chunks.append(raw)
            accepted = False
            try:
                accepted = bool(rec.AcceptWaveform(raw))
            except Exception:
                accepted = False
            voiced = accepted or _rms(raw) > 250
            if voiced:
                last_voice = time.time()
                _heard_speech = True
            if talk and accepted:
                try:
                    piece = _parse_vosk_text(rec.Result())
                except Exception:
                    piece = ""
                if piece:
                    phrases.append(piece)
            # PTT is closed by the hotkey / Ctrl+click release. A TALK window
            # ends early only after speech, then 2-3s of silence — never on
            # leading silence, so a pause before speaking still has the 30s.
            if talk and _heard_speech and (time.time() - last_voice) >= TALK_SILENCE_S:
                break
            if mode == "wake":
                # In wake mode this loop shouldn't run; wake has its own.
                break
        text = ""
        try:
            text = _parse_vosk_text(rec.FinalResult())
        except Exception:
            try:
                text = recognize_pcm(b"".join(chunks), recognizer=_make_recognizer())
            except Exception:
                text = ""
        if text:
            phrases.append(text)
        if talk:
            _finish_talk_window(phrases)
        else:
            _deliver(text)
    finally:
        _listening = False
        _listen_mode = ""
        _listen_deadline = 0.0
        _listen_started = 0.0
        _heard_speech = False
        _close_stream(stream)
        _wake_yield.clear()
        touch()
        if _indicator != "error":
            _set_indicator("idle", "")


def _rms(pcm: bytes) -> float:
    if len(pcm) < 4:
        return 0.0
    n = len(pcm) // 2
    samples = struct.unpack("<" + "h" * n, pcm[: n * 2])
    acc = 0
    # Subsample so this stays cheap on the listen thread.
    step = max(1, n // 200)
    count = 0
    for i in range(0, n, step):
        acc += samples[i] * samples[i]
        count += 1
    return (acc / max(1, count)) ** 0.5


def _finish_talk_window(phrases: list[str]) -> None:
    commands: list[str] = []
    for phrase in phrases or []:
        commands.extend(split_spoken_commands(phrase))
    # De-dup accidental repeats from Result() + FinalResult() of the last phrase.
    cleaned: list[str] = []
    for item in commands:
        if cleaned and item.strip().lower() == cleaned[-1].strip().lower():
            continue
        cleaned.append(item)
    if not cleaned:
        _notify_line(NOTHING_HEARD if not _heard_speech else "I didn't catch that.")
        return
    _deliver_many(cleaned)


def _deliver_many(phrases: list[str]) -> None:
    """Run each recognised phrase through the normal command router, in order."""
    items = [p for p in (phrases or []) if str(p).strip()]
    if not items:
        _notify_line(NOTHING_HEARD)
        return
    if len(items) == 1:
        _deliver(items[0])
        return
    app = _app_ref
    if app is None:
        return

    def run(idx: int = 0) -> None:
        if idx >= len(items):
            return
        try:
            if getattr(app, "_chat_busy", False):
                root = getattr(app, "root", None)
                if root is not None and hasattr(root, "after"):
                    root.after(250, lambda: run(idx))
                    return
        except Exception:
            pass
        _deliver(items[idx])
        root = getattr(app, "root", None)
        try:
            if root is not None and hasattr(root, "after"):
                root.after(80, lambda: run(idx + 1))
            else:
                run(idx + 1)
        except Exception:
            pass

    root = getattr(app, "root", None)
    try:
        if root is not None and hasattr(root, "after"):
            root.after(0, run)
        else:
            run()
    except Exception:
        pass


def _deliver(text: str) -> None:
    text = " ".join((text or "").split()).strip()
    app = _app_ref
    if not text:
        _notify_line("I didn't catch that.")
        return
    # Optional wake prefix is stripped so "hey Vex, note: stretch" is a command.
    low = text.lower()
    if low.startswith("hey vex"):
        text = text[7:].lstrip(" ,.-")
        if not text:
            _notify_line("I'm listening.")
            return

    def go() -> None:
        try:
            whisper = getattr(app, "whisper", None)
            if callable(whisper):
                whisper(text)
            else:
                _notify_line(text)
        except Exception:
            pass

    if app is None:
        return
    root = getattr(app, "root", None)
    try:
        if root is not None and hasattr(root, "after"):
            root.after(0, go)
        else:
            go()
    except Exception:
        pass


def _notify_line(text: str) -> None:
    app = _app_ref
    if app is None or not text:
        return

    def go() -> None:
        try:
            show = getattr(app, "show_bubble", None)
            if callable(show):
                show(text)
        except Exception:
            pass

    root = getattr(app, "root", None)
    try:
        if root is not None and hasattr(root, "after"):
            root.after(0, go)
        else:
            go()
    except Exception:
        pass


# ---- wake phrase (opt-in, off by default) ---------------------------------

def start_wake(app: Any | None = None) -> dict[str, Any]:
    global _app_ref, _wake_thread
    if app is not None:
        _app_ref = app
    store = _store_of(app)
    if not is_enabled(store) or not is_wake_enabled(store):
        return {"ok": False, "reason": "off"}
    if not engine_available() or not model_installed():
        return {"ok": False, "reason": "no_engine"}
    if _wake_thread is not None and _wake_thread.is_alive():
        return {"ok": True, "already": True}
    _wake_stop.clear()
    _wake_thread = threading.Thread(target=_wake_loop, daemon=True, name="vex-wake")
    _wake_thread.start()
    return {"ok": True}


def stop_wake() -> None:
    _wake_stop.set()


def _close_stream(stream: Any) -> None:
    if stream is None:
        return
    try:
        stream.stop()
    except Exception:
        pass
    try:
        stream.close()
    except Exception:
        pass


def _wake_loop() -> None:
    global _wake_holds_mic
    stream = None
    rec = None
    try:
        rec = _make_recognizer()
        if rec is None:
            return
        touch()
        while not _wake_stop.is_set():
            if not is_enabled() or not is_wake_enabled():
                break
            # Yield the microphone to a push-to-talk or toggle listen.
            if _wake_yield.is_set() or listening():
                if stream is not None:
                    _close_stream(stream)
                    stream = None
                    _wake_holds_mic = False
                time.sleep(0.12)
                continue
            if stream is None:
                try:
                    stream = _open_mic()
                    _wake_holds_mic = True
                except Exception as exc:
                    denied, missing = _mic_error(exc)
                    _notify_line(_clean_error(exc, denied=denied, missing_mic=missing))
                    return
            try:
                data, _ov = stream.read(int(SAMPLE_RATE * 0.3))
            except Exception:
                break
            raw = bytes(data) if not isinstance(data, (bytes, bytearray)) else bytes(data)
            if not raw:
                continue
            try:
                hit = bool(rec.AcceptWaveform(raw))
                blob = rec.Result() if hit else rec.PartialResult()
            except Exception:
                continue
            text = _parse_vosk_text(blob).lower()
            if "hey vex" in text or "hey, vex" in text:
                # Capture the following utterance on the same stream so we
                # never open a second microphone handle.
                _capture_after_wake(stream, rec)
                try:
                    rec = _make_recognizer() or rec
                except Exception:
                    pass
            touch()
    finally:
        _wake_holds_mic = False
        _close_stream(stream)


def _capture_after_wake(stream: Any, rec: Any) -> None:
    """After 'hey Vex', listen for one utterance on the wake stream."""
    global _listening, _listen_mode
    if listening():
        return
    _listening = True
    _listen_mode = "toggle"
    _stop_listen.clear()
    _set_indicator("listening", "listening…")
    started = time.time()
    last_voice = started
    try:
        while not _wake_stop.is_set() and not _stop_listen.is_set():
            if time.time() - started > MAX_UTTERANCE:
                break
            try:
                data, _ov = stream.read(int(SAMPLE_RATE * 0.2))
            except Exception:
                break
            raw = bytes(data) if not isinstance(data, (bytes, bytearray)) else bytes(data)
            if not raw:
                continue
            accepted = False
            try:
                accepted = bool(rec.AcceptWaveform(raw))
            except Exception:
                accepted = False
            if accepted or _rms(raw) > 250:
                last_voice = time.time()
            if (time.time() - last_voice) >= SILENCE_IDLE and (time.time() - started) > 0.8:
                break
        try:
            text = _parse_vosk_text(rec.FinalResult())
        except Exception:
            text = ""
        # Drop a leading wake phrase if Vosk included it in the final text.
        low = text.lower()
        if low.startswith("hey vex"):
            text = text[7:].lstrip(" ,.-")
        _deliver(text)
    finally:
        _listening = False
        _listen_mode = ""
        touch()
        if _indicator != "error":
            _set_indicator("idle", "")


# ---- hotkey ---------------------------------------------------------------

def _hotkey_api_load() -> Any:
    global _hotkey_api
    if _hotkey_api is not None:
        return _hotkey_api
    try:
        import ctypes
        from ctypes import wintypes

        class POINT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        class MSG(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("message", wintypes.UINT),
                ("wParam", wintypes.WPARAM),
                ("lParam", wintypes.LPARAM),
                ("time", wintypes.DWORD),
                ("pt", POINT),
            ]

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        _hotkey_api = (ctypes, user32, MSG)
        return _hotkey_api
    except Exception:
        _hotkey_api = False
        return None


def _keys_held(user32: Any) -> bool:
    def down(vk: int) -> bool:
        return bool(user32.GetAsyncKeyState(vk) & 0x8000)
    return down(_VK_CONTROL) and down(_VK_MENU) and down(_VK_V)


def start_hotkey(app: Any | None = None) -> bool:
    global _app_ref, _hotkey_thread
    if app is not None:
        _app_ref = app
    if not is_enabled(_store_of(app)):
        return False
    if _hotkey_thread is not None and _hotkey_thread.is_alive():
        return True
    if _hotkey_api_load() is None or _hotkey_api is False:
        return False
    _hotkey_stop.clear()
    _hotkey_thread = threading.Thread(target=_hotkey_loop, daemon=True, name="vex-hotkey")
    _hotkey_thread.start()
    return True


def stop_hotkey() -> None:
    _hotkey_stop.set()


def _hotkey_loop() -> None:
    api = _hotkey_api_load()
    if not api:
        return
    ctypes, user32, MSG = api
    registered = False
    try:
        try:
            user32.UnregisterHotKey(None, _HOTKEY_ID)
        except Exception:
            pass
        registered = bool(user32.RegisterHotKey(
            None, _HOTKEY_ID, _MOD_CONTROL | _MOD_ALT | _MOD_NOREPEAT, _VK_V
        ))
        if not registered:
            # Retry without NOREPEAT if this Windows build rejects it.
            registered = bool(user32.RegisterHotKey(
                None, _HOTKEY_ID, _MOD_CONTROL | _MOD_ALT, _VK_V
            ))
        msg = MSG()
        while not _hotkey_stop.is_set():
            if user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, _PM_REMOVE):
                if msg.message == _WM_HOTKEY and int(msg.wParam) == _HOTKEY_ID:
                    if is_enabled() and not listening():
                        start_listen(_app_ref, mode="ptt")
            if listening() and _listen_mode == "ptt" and not _keys_held(user32):
                # Key released: end the utterance.
                stop_listen()
            time.sleep(0.04)
    finally:
        if registered:
            try:
                user32.UnregisterHotKey(None, _HOTKEY_ID)
            except Exception:
                pass


def attach(app: Any | None) -> None:
    """Hook the pet: register the hotkey and remember the app for callbacks."""
    global _app_ref
    _app_ref = app
    if is_enabled(_store_of(app)):
        start_hotkey(app)
        if is_wake_enabled(_store_of(app)):
            start_wake(app)


def detach() -> None:
    stop_listen()
    stop_wake()
    stop_hotkey()
    unload()


def click_is_talk(event: Any) -> bool:
    """True when a pet click should be treated as push-to-talk (Ctrl held)."""
    try:
        return bool(int(getattr(event, "state", 0)) & 0x0004)
    except Exception:
        return False


def status_line(store: Any | None = None) -> str:
    on = is_enabled(store)
    wake = is_wake_enabled(store)
    loaded = "model loaded" if model_loaded() else "model unloaded"
    wake_s = "wake phrase on" if wake else "wake phrase off"
    if not on:
        return "Voice is off. Say “Vex, voice on” to enable push-to-talk."
    return (
        f"Voice is on. Tap TALK for a 30-second listen, or hold {HOTKEY_NAME} "
        f"(or Ctrl+click me) for push-to-talk. "
        f"{wake_s.capitalize()}. {loaded}."
    )


def reset_for_tests() -> None:
    global _enabled, _wake_enabled, _model, _last_used, _listening
    global _listen_mode, _indicator, _indicator_text, _app_ref, _wake_holds_mic
    global _listen_started, _listen_deadline, _heard_speech
    stop_listen()
    stop_wake()
    stop_hotkey()
    _enabled = None
    _wake_enabled = None
    _model = None
    _last_used = 0.0
    _listening = False
    _listen_mode = ""
    _indicator = "idle"
    _indicator_text = ""
    _app_ref = None
    _wake_holds_mic = False
    _listen_started = 0.0
    _listen_deadline = 0.0
    _heard_speech = False
    _wake_yield.clear()
    _stop_listen.clear()
    _hotkey_stop.clear()
    _wake_stop.clear()
