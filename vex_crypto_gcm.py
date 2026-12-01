"""AES-256-GCM for optional export archives.

Preferred backend is the optional `cryptography` package if already installed.
Otherwise, on Windows, classic CNG BCrypt (BCRYPT_AES_ALGORITHM +
CHAINING_MODE_GCM) via ctypes — no new required dependency. The archive
key is 32 random bytes, stored DPAPI-protected in the memory store.

Blob format: b'VexGCM1' + nonce(12) + tag(16) + ciphertext.
"""
from __future__ import annotations

import os
from typing import Any

MAGIC = b"VexGCM1"
NONCE_LEN = 12
TAG_LEN = 16
KEY_LEN = 32
AAD = b"VexPet:archive:v1"


class GcmError(RuntimeError):
    pass


def backend_name() -> str:
    try:
        import cryptography.hazmat.primitives.ciphers.aead  # noqa: F401
        return "cryptography"
    except Exception:
        pass
    if os.name == "nt":
        try:
            _cng_prepare()
            return "cng-bcrypt"
        except Exception:
            return "unavailable"
    return "unavailable"


def generate_key() -> bytes:
    return os.urandom(KEY_LEN)


def load_or_create_key(store: Any | None = None) -> bytes:
    st = store
    if st is None:
        import vex_memory
        st = vex_memory.get_store()
    raw = st.get_kv("archive_key")
    if isinstance(raw, dict) and isinstance(raw.get("key"), str):
        try:
            key = bytes.fromhex(raw["key"])
            if len(key) == KEY_LEN:
                return key
        except (ValueError, TypeError):
            pass
    if isinstance(raw, (bytes, bytearray)) and len(raw) == KEY_LEN:
        return bytes(raw)
    key = generate_key()
    # Hex in the already-DPAPI-wrapped kv slot; never written as plaintext.
    st.set_kv("archive_key", {"key": key.hex(), "created_at": __import__("time").time(), "alg": "AES-256-GCM"})
    return key


def rotate_key(store: Any | None = None) -> bytes:
    st = store
    if st is None:
        import vex_memory
        st = vex_memory.get_store()
    prev = st.get_kv("archive_key")
    key = generate_key()
    st.set_kv("archive_key", {
        "key": key.hex(),
        "created_at": __import__("time").time(),
        "alg": "AES-256-GCM",
        "rotated_from": True if prev else False,
    })
    return key


def encrypt(plaintext: bytes, key: bytes, aad: bytes = AAD) -> bytes:
    if len(key) != KEY_LEN:
        raise GcmError("AES-256 key must be 32 bytes")
    nonce = os.urandom(NONCE_LEN)
    name = backend_name()
    if name == "cryptography":
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        blob = AESGCM(key).encrypt(nonce, plaintext, aad)
        # cryptography returns ciphertext||tag
        ct, tag = blob[:-TAG_LEN], blob[-TAG_LEN:]
        return MAGIC + nonce + tag + ct
    if name == "cng-bcrypt":
        ct, tag = _cng_crypt(key, nonce, plaintext, aad, encrypt=True)
        return MAGIC + nonce + tag + ct
    raise GcmError("no AES-GCM backend available")


def decrypt(blob: bytes, key: bytes, aad: bytes = AAD) -> bytes:
    if not blob.startswith(MAGIC) or len(blob) < len(MAGIC) + NONCE_LEN + TAG_LEN:
        raise GcmError("not a VexGCM archive")
    nonce = blob[len(MAGIC):len(MAGIC) + NONCE_LEN]
    tag = blob[len(MAGIC) + NONCE_LEN:len(MAGIC) + NONCE_LEN + TAG_LEN]
    ct = blob[len(MAGIC) + NONCE_LEN + TAG_LEN:]
    name = backend_name()
    if name == "cryptography":
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        try:
            return AESGCM(key).decrypt(nonce, ct + tag, aad)
        except Exception:
            try:
                import vex_audit
                vex_audit.append("decrypt_failure", "archive_decrypt", ok=False, detail="gcm-tag")
            except Exception:
                pass
            raise
    if name == "cng-bcrypt":
        return _cng_crypt(key, nonce, ct, aad, encrypt=False, tag=tag)
    raise GcmError("no AES-GCM backend available")


# --- CNG BCrypt -------------------------------------------------------------

_cng_ok: bool | None = None


def _cng_prepare():
    global _cng_ok
    if _cng_ok is True:
        return _cng_mod()
    if os.name != "nt":
        _cng_ok = False
        raise GcmError("CNG is Windows-only")
    mod = _cng_mod()
    _cng_ok = True
    return mod


def _cng_mod():
    import ctypes
    from ctypes import wintypes

    bcrypt = ctypes.WinDLL("bcrypt", use_last_error=True)

    class AUTH_INFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.ULONG),
            ("dwInfoVersion", wintypes.ULONG),
            ("pbNonce", ctypes.POINTER(ctypes.c_ubyte)),
            ("cbNonce", wintypes.ULONG),
            ("pbAuthData", ctypes.POINTER(ctypes.c_ubyte)),
            ("cbAuthData", wintypes.ULONG),
            ("pbTag", ctypes.POINTER(ctypes.c_ubyte)),
            ("cbTag", wintypes.ULONG),
            ("pbMacContext", ctypes.POINTER(ctypes.c_ubyte)),
            ("cbMacContext", wintypes.ULONG),
            ("cbAAD", wintypes.ULONG),
            ("cbData", ctypes.c_ulonglong),
            ("dwFlags", wintypes.ULONG),
        ]

    return ctypes, wintypes, bcrypt, AUTH_INFO


def _buf(data: bytes):
    import ctypes
    if not data:
        return None, 0
    arr = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    return ctypes.cast(arr, ctypes.POINTER(ctypes.c_ubyte)), len(data), arr


def _cng_crypt(key: bytes, nonce: bytes, data: bytes, aad: bytes, *,
               encrypt: bool, tag: bytes | None = None) -> Any:
    import ctypes
    ctypes_mod, wintypes, bcrypt, AUTH_INFO = _cng_prepare()
    BCRYPT_AES_ALGORITHM = "AES"
    STATUS_SUCCESS = 0
    hAlg = ctypes.c_void_p()
    st = bcrypt.BCryptOpenAlgorithmProvider(ctypes.byref(hAlg), BCRYPT_AES_ALGORITHM, None, 0)
    if st != STATUS_SUCCESS:
        raise GcmError(f"BCryptOpenAlgorithmProvider {st}")
    try:
        mode = "ChainingModeGCM"
        st = bcrypt.BCryptSetProperty(
            hAlg, "ChainingMode", mode.encode("utf-16le"),
            len(mode.encode("utf-16le")), 0,
        )
        # Some systems want the NUL; try without first, then with.
        if st != STATUS_SUCCESS:
            raw = (mode + "\x00").encode("utf-16le")
            st = bcrypt.BCryptSetProperty(hAlg, "ChainingMode", raw, len(raw), 0)
        if st != STATUS_SUCCESS:
            raise GcmError(f"BCryptSetProperty ChainingModeGCM {st}")
        hKey = ctypes.c_void_p()
        st = bcrypt.BCryptGenerateSymmetricKey(
            hAlg, ctypes.byref(hKey), None, 0, key, len(key), 0,
        )
        if st != STATUS_SUCCESS:
            raise GcmError(f"BCryptGenerateSymmetricKey {st}")
        try:
            info = AUTH_INFO()
            info.cbSize = ctypes.sizeof(AUTH_INFO)
            info.dwInfoVersion = 1
            nptr, nlen, nkeep = _buf(nonce)
            info.pbNonce = nptr
            info.cbNonce = nlen
            aptr, alen, akeep = _buf(aad or b"")
            info.pbAuthData = aptr
            info.cbAuthData = alen
            tag_out = tag if (not encrypt and tag is not None) else (b"\x00" * TAG_LEN)
            # mutable tag buffer
            tarr = (ctypes.c_ubyte * TAG_LEN).from_buffer_copy(tag_out)
            info.pbTag = ctypes.cast(tarr, ctypes.POINTER(ctypes.c_ubyte))
            info.cbTag = TAG_LEN
            info.pbMacContext = None
            info.cbMacContext = 0
            info.cbAAD = alen
            info.cbData = len(data)
            info.dwFlags = 0
            inl = len(data)
            outbuf = ctypes.create_string_buffer(inl + 16)
            outlen = wintypes.ULONG(0)
            if encrypt:
                st = bcrypt.BCryptEncrypt(
                    hKey, data, inl, ctypes.byref(info), None, 0,
                    outbuf, len(outbuf), ctypes.byref(outlen), 0,
                )
                if st != STATUS_SUCCESS:
                    raise GcmError(f"BCryptEncrypt {st}")
                ct = outbuf.raw[:outlen.value]
                tag_bytes = bytes(tarr)
                return ct, tag_bytes
            st = bcrypt.BCryptDecrypt(
                hKey, data, inl, ctypes.byref(info), None, 0,
                outbuf, len(outbuf), ctypes.byref(outlen), 0,
            )
            if st != STATUS_SUCCESS:
                raise GcmError(f"BCryptDecrypt {st}")
            return outbuf.raw[:outlen.value]
        finally:
            bcrypt.BCryptDestroyKey(hKey)
    finally:
        bcrypt.BCryptCloseAlgorithmProvider(hAlg, 0)
