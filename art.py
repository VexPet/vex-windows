"""Vex sprite: a pre-rendered original biomechanical cephalopod (squid skin).

Frames are built by render_sprites.py (2x, then downscaled) and blitted
at runtime so the live pet stays light on CPU. Phosphor-green lens cluster
and plate seams, a riveted dome head, and 6-8 segmented tentacles.
A classic fox skin lives in sprites_classic. Not based on any existing character.
"""
from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
from typing import Any

# Chroma-key for empty window pixels (PNGs themselves use real alpha).
TRANS = "#00FF01"
SPRITE_W = 200
SPRITE_H = 200

SPRITE_DIR = Path(__file__).resolve().parent / "sprites"
SPRITE_CLASSIC_DIR = Path(__file__).resolve().parent / "sprites_classic"
SPRITE_MESH_DIR = Path(__file__).resolve().parent / "sprites_mesh"
SKINS = ("squid", "classic")
DEFAULT_SKIN = "squid"
KV_SKIN = "vex_skin"
TWITCH_POSES = {"sit", "hover", "walk"}
_skin_cache: str | None = None

FRAME_COUNTS = {
    "sit": 8, "walk": 8, "hover": 8, "float": 8, "sleep": 8, "fall": 6, "play": 8,
    "eat": 6, "pet": 6, "think": 8, "talk": 6, "threat": 6, "tools": 6,
    "hungry": 6, "tired": 6, "crouch": 6, "leap": 6, "land": 6,
}
POSE_SPEED = {
    "walk": 6.0, "play": 10.0, "hover": 3.2, "float": 1.6, "sit": 2.0, "sleep": 1.1, "fall": 6.0,
    "eat": 7.0, "pet": 4.0, "think": 6.5, "talk": 8.0, "threat": 5.0, "tools": 9.0,
    "hungry": 5.0, "tired": 2.6, "crouch": 6.0, "leap": 10.0, "land": 5.0,
}

# Keep a PhotoImage cache so Tk does not garbage-collect visible frames.
# OrderedDict is an LRU: hits move to the end, trim drops the oldest first.
_photos: OrderedDict[str, Any] = OrderedDict()
_master = None
PHOTO_CACHE_MAX = 120


def reset_for_tests() -> None:
    global _skin_cache
    _skin_cache = None
    _photos.clear()


def current_skin(store: Any | None = None) -> str:
    global _skin_cache
    if _skin_cache in SKINS:
        return _skin_cache
    val = None
    if store is not None:
        try:
            val = store.get_kv(KV_SKIN, None)
        except Exception:
            val = None
    if val is None:
        try:
            import vex_memory
            val = vex_memory.get_store().get_kv(KV_SKIN, None)
        except Exception:
            val = None
    skin = "classic" if str(val or "").strip().lower() in {"classic", "fox"} else DEFAULT_SKIN
    _skin_cache = skin
    return skin


def set_skin(name: str, store: Any | None = None) -> str:
    global _skin_cache
    raw = (name or "").strip().lower()
    if raw in {"fox", "classic", "classic fox"}:
        skin = "classic"
    else:
        skin = "squid"
    _skin_cache = skin
    if store is None:
        try:
            import vex_memory
            store = vex_memory.get_store()
        except Exception:
            store = None
    if store is not None:
        try:
            store.set_kv(KV_SKIN, skin)
        except Exception:
            pass
    return skin


def sprite_root(store: Any | None = None) -> Path:
    return SPRITE_CLASSIC_DIR if current_skin(store) == "classic" else SPRITE_DIR


def _motion_kind() -> str:
    try:
        import vex_movement
        if vex_movement.is_erratic():
            return "twitch"
    except Exception:
        pass
    return "calm"


def frame_index(pose: str, t: float) -> int:
    n = FRAME_COUNTS.get(pose, 8)
    speed = POSE_SPEED.get(pose, 8.0)
    if n <= 0:
        return 0
    return int(max(0.0, t) * speed) % n


def frame_path(stage: str, pose: str, t: float, facing: int = 1,
               withered: bool = False, blink: bool = False) -> Path:
    root = sprite_root()
    stage = stage if (root / (stage or "kit")).is_dir() else "kit"
    dest = root / stage
    side = "l" if facing < 0 else "r"
    wilt = "w" if withered else "n"
    if blink:
        blink_path = dest / f"blink_{side}_{wilt}.png"
        if blink_path.exists():
            return blink_path
    pose = pose if pose in FRAME_COUNTS else "sit"
    idx = frame_index(pose, t)
    name = f"{pose}_{idx:02d}_{side}_{wilt}.png"
    # Mesh Monkeys: use twitch tentacle frames when present (idle/locomotion).
    if pose in TWITCH_POSES and _motion_kind() == "twitch" and current_skin() == "squid":
        mesh = SPRITE_MESH_DIR / stage / name
        if mesh.exists():
            return mesh
    path = dest / name
    if not path.exists() and withered:
        path = dest / f"{pose}_{idx:02d}_{side}_n.png"
    if not path.exists() and pose == "float":
        # Zero-g can use the hover cycle if float frames are not baked yet.
        path = dest / f"hover_{idx % FRAME_COUNTS['hover']:02d}_{side}_{wilt}.png"
        if not path.exists() and withered:
            path = dest / f"hover_{idx % FRAME_COUNTS['hover']:02d}_{side}_n.png"
    if not path.exists():
        # Rare action poses may have no withered set; fall back to sit.
        path = dest / f"sit_{idx % FRAME_COUNTS['sit']:02d}_{side}_{wilt}.png"
        if not path.exists():
            path = dest / f"sit_00_{side}_n.png"
    return path


def prepare(master) -> None:
    """Bind the Tk master used for PhotoImage objects."""
    global _master
    _master = master


def parse_hex_color(color: str) -> tuple[int, int, int] | None:
    raw = (color or "").strip().lstrip("#")
    if len(raw) == 3 and all(c in "0123456789abcdefABCDEF" for c in raw):
        raw = "".join(c * 2 for c in raw)
    if len(raw) != 6 or any(c not in "0123456789abcdefABCDEF" for c in raw):
        return None
    return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)


def is_phosphor_green(r: int, g: int, b: int) -> bool:
    """True for the baked lens / seam green in the pre-rendered sprites."""
    return int(g) >= 80 and int(g) > int(r) + 15 and int(g) > int(b) + 10


def map_phosphor_tint(r: int, g: int, b: int, tr: int, tg: int, tb: int) -> tuple[int, int, int]:
    lum = max(int(g), (int(r) + int(g) + int(b)) / 3.0) / 255.0
    return (
        min(255, int(tr * lum + r * 0.05)),
        min(255, int(tg * lum + g * 0.05)),
        min(255, int(tb * lum + b * 0.05)),
    )


def tint_photo(photo, color: str):
    """Copy a PhotoImage and remap phosphor-green pixels to `color`. Cached by caller."""
    rgb = parse_hex_color(color)
    if photo is None or rgb is None:
        return photo
    try:
        out = photo.copy()
        width, height = int(photo.width()), int(photo.height())
    except Exception:
        return photo
    tr, tg, tb = rgb
    put = getattr(out, "put", None)
    getter = getattr(photo, "get", None)
    if not callable(put) or not callable(getter):
        return out
    for y in range(height):
        for x in range(width):
            try:
                pix = getter(x, y)
            except Exception:
                continue
            if isinstance(pix, str):
                parts = pix.replace(",", " ").split()
                if len(parts) < 3:
                    continue
                try:
                    r, g, b = int(parts[0]), int(parts[1]), int(parts[2])
                except ValueError:
                    continue
            else:
                try:
                    r, g, b = int(pix[0]), int(pix[1]), int(pix[2])
                except (TypeError, ValueError, IndexError):
                    continue
            if not is_phosphor_green(r, g, b):
                continue
            nr, ng, nb = map_phosphor_tint(r, g, b, tr, tg, tb)
            try:
                put("#%02x%02x%02x" % (nr, ng, nb), (x, y))
            except Exception:
                continue
    return out


def tk_photo(stage: str, pose: str, t: float, facing: int = 1,
             withered: bool = False, blink: bool = False, tint: str = ""):
    import tkinter as tk
    path = frame_path(stage, pose, t, facing, withered, blink)
    tint = (tint or "").strip()
    key = str(path) if not tint else f"{path}|tint:{tint.lower()}"
    photo = _photos.get(key)
    if photo is None:
        if tint:
            base = tk_photo(stage, pose, t, facing, withered, blink, tint="")
            if base is None:
                return None
            photo = tint_photo(base, tint)
            _photos[key] = photo
            trim_cache(keep_stage=stage, keep_key=key)
            return photo
        if not path.exists():
            return None
        kwargs = {"file": str(path)}
        if _master is not None:
            kwargs["master"] = _master
        photo = tk.PhotoImage(**kwargs)
        _photos[key] = photo
        trim_cache(keep_stage=stage, keep_key=key)
    else:
        try:
            _photos.move_to_end(key)
        except Exception:
            pass
    return photo


def photo_cache_size() -> int:
    return len(_photos)


def _release_photo(photo: Any) -> None:
    """Free the Tk image pixels. Dropping the Python ref is not enough."""
    if photo is None:
        return
    delete = getattr(photo, "delete", None)
    if not callable(delete):
        return
    try:
        delete()
    except Exception:
        pass


def _evict(key: str) -> bool:
    if key not in _photos:
        return False
    photo = _photos.pop(key, None)
    _release_photo(photo)
    return True


def _cache_path_norm(key: str) -> str:
    return key.replace("\\", "/").replace(chr(92), "/")


def trim_cache(keep_stage: str = "", keep_pose: str = "", keep_key: str = "",
               keep_photo: Any = None, max_entries: int | None = None) -> int:
    """Drop oldest PhotoImage entries so the cache stays under max_entries.

    Prefers evicting frames that are not in keep_stage. Returns how many
    entries were removed. Evicted PhotoImages are delete()d so Tk actually
    frees the pixels. The live frame (keep_key) is never dropped.
    """
    cap = PHOTO_CACHE_MAX if max_entries is None else int(max_entries)
    if cap < 8:
        cap = 8
    removed = 0
    stage_token = ""
    if keep_stage:
        stage_token = "/" + str(keep_stage).strip().strip("/") + "/"

    def _other_stage(k: str) -> bool:
        if not stage_token:
            return False
        return stage_token not in _cache_path_norm(k)

    def _is_kept(k: str) -> bool:
        if k == keep_key:
            return True
        if keep_photo is not None and _photos.get(k) is keep_photo:
            return True
        return False

    if len(_photos) > cap:
        for key in list(_photos.keys()):
            if len(_photos) <= cap:
                break
            if _is_kept(key):
                continue
            if _other_stage(key):
                if _evict(key):
                    removed += 1
    while len(_photos) > cap:
        oldest = next(iter(_photos))
        if _is_kept(oldest):
            if len(_photos) <= 1:
                break
            try:
                _photos.move_to_end(oldest)
                oldest = next(iter(_photos))
            except Exception:
                break
            if _is_kept(oldest):
                break
        if _evict(oldest):
            removed += 1
    return removed


def draw_pet(canvas, origin, stage="kit", pose="sit", t=0.0, facing=1,
             withered=False, blink=False, tag="fox", tint=""):
    """Blit the pre-rendered frame. Returns the PhotoImage (keep a reference)."""
    photo = tk_photo(stage, pose, t, facing, withered, blink, tint=tint)
    ox, oy = origin
    if photo is None:
        # Last-resort placeholder so a missing sprite does not crash the pet.
        canvas.create_oval(ox + 60, oy + 50, ox + 140, oy + 130, fill="#2a3038", outline="#ff2a1e", tags=tag)
        return None
    canvas.create_image(ox, oy, image=photo, anchor="nw", tags=tag)
    return photo


# ---- compatibility for older preview / tests --------------------------------

def commands(stage: str = "kit", pose: str = "sit", t: float = 0.0, facing: int = 1,
             withered: bool = False, blink: bool = False, mouth: str = "smirk"):
    """Compatibility shim: no live vector commands; frames are pre-rendered."""
    path = frame_path(stage, pose, t, facing, withered, blink)
    return [("sprite", str(path), pose, stage)]


def paint_tk(canvas, cmds, origin=(0, 0), tag="fox") -> None:
    # If a caller still passes old command lists, just draw the current sprite
    # from whatever path is in the first command when present.
    ox, oy = origin
    if cmds and cmds[0][0] == "sprite":
        stage = cmds[0][3] if len(cmds[0]) > 3 else "kit"
        pose = cmds[0][2] if len(cmds[0]) > 2 else "sit"
        draw_pet(canvas, origin, stage=stage, pose=pose, tag=tag)
        return
    canvas.create_oval(ox + 60, oy + 50, ox + 140, oy + 130, fill="#2a3038", outline="#ff2a1e", tags=tag)


def render_pillow(stage: str, pose: str = "sit", t: float = 0.6, facing: int = 1,
                  withered: bool = False, blink: bool = False, scale: int = 2):
    from PIL import Image
    path = frame_path(stage, pose, t, facing, withered, blink)
    if path.exists():
        img = Image.open(path).convert("RGBA")
        if scale != 1 and scale != 2:
            img = img.resize((SPRITE_W * scale // 2 if scale else SPRITE_W, ) * 1)
        # preview may want 2x of the already-downscaled 200px frame
        if scale and scale > 1:
            img = img.resize((SPRITE_W * scale, SPRITE_H * scale), Image.Resampling.LANCZOS)
        return img
    # Generate on the fly if sprites have not been baked yet.
    from render_sprites import render_frame
    return render_frame(stage, pose, t, facing, withered, blink, scale=2)
