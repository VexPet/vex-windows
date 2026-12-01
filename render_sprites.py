#!/usr/bin/env python3
"""High-detail original biomechanical cephalopod renderer (Batch 30).

A large riveted matte-black dome head with neon-green (#39FF6A) plate
seams, a dense cluster of round glowing eyes in dark socket rings, a
beaked armoured lower face, an egg-shaped body with under-thrusters,
and 6-8 long segmented tentacles with three-pronged claws. Built for
a 200x200 desktop-pet sprite: the dome, eye cluster and tentacles
must stay readable at small size. Original design, not based on any
existing character, film or game machine.
"""
from __future__ import annotations

from math import atan2, cos, hypot, pi, sin, sqrt
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

SPRITE_W = 200
SPRITE_H = 200
SCALE = 2  # render at 400x400, then Lanczos downscale

FRAME_COUNTS = {
    "sit": 8, "walk": 8, "hover": 8, "float": 8, "sleep": 8, "fall": 6, "play": 8,
    "eat": 6, "pet": 6, "think": 8, "talk": 6, "threat": 6, "tools": 6,
    "hungry": 6, "tired": 6, "crouch": 6, "leap": 6, "land": 6,
}
CORE_POSES = {"sit", "walk", "hover", "float", "sleep", "fall", "play"}

# Darker, colder gunmetal.
METAL = np.array([42, 48, 56], dtype=np.float32)
METAL_DARK = np.array([12, 14, 18], dtype=np.float32)
METAL_HI = np.array([198, 208, 220], dtype=np.float32)
STEEL = np.array([92, 100, 112], dtype=np.float32)
CHITIN = np.array([28, 32, 36], dtype=np.float32)
SINEW = np.array([36, 28, 30], dtype=np.float32)
# Toxic / CRT phosphor green. Must stay distinct from Tk chromakey #00FF01.
GREEN = np.array([57, 255, 106], dtype=np.float32)  # #39FF6A
GREEN_HOT = np.array([140, 255, 175], dtype=np.float32)
GREEN_DEEP = np.array([6, 72, 28], dtype=np.float32)
# Back-compat aliases so any leftover accent uses the same phosphor.
RED, RED_HOT, RED_DEEP = GREEN, GREEN_HOT, GREEN_DEEP
RUST = np.array([62, 28, 20], dtype=np.float32)
GRIME = np.array([18, 16, 14], dtype=np.float32)
OIL = np.array([10, 11, 13], dtype=np.float32)

# Stage growth is modest so even Imp Kit stays readable at 200px.
# Eyes are a packed cluster (kit ~12, alpha ~24). Tentacles stay 6-8.
STAGE = {
    "kit": dict(armor=0.35, vanes=1, eyes=12, lenses=0, glow=1.05, rivets=1.0, cables=2,
                body=1.0, limbs=1.00, seam=0.70, tentacles=6, arms=0,
                length=1.05, wear=0.25, size=0.82, fangs=0.85, radar=0.55),
    "symbiote": dict(armor=0.55, vanes=1, eyes=16, lenses=0, glow=1.15, rivets=1.1, cables=2,
                     body=1.0, limbs=1.02, seam=0.85, tentacles=7, arms=0,
                     length=1.10, wear=0.40, size=0.88, fangs=0.90, radar=0.70),
    "hive": dict(armor=0.80, vanes=2, eyes=20, lenses=0, glow=1.30, rivets=1.25, cables=3,
                 body=1.0, limbs=1.05, seam=1.00, tentacles=8, arms=0,
                 length=1.16, wear=0.55, size=0.94, fangs=0.95, radar=0.85),
    "alpha": dict(armor=1.0, vanes=2, eyes=24, lenses=0, glow=1.45, rivets=1.4, cables=3,
                  body=1.0, limbs=1.08, seam=1.15, tentacles=8, arms=0,
                  length=1.20, wear=0.65, size=1.00, fangs=1.00, radar=1.00),
}

LIGHT = np.array([-0.38, -0.72, 0.58], dtype=np.float32)
LIGHT /= np.linalg.norm(LIGHT)

def _clamp01(a: np.ndarray) -> np.ndarray:
    return np.clip(a, 0.0, 1.0)


def stamp_sphere(color, bloom, cx, cy, r, base, z, shininess=28.0, glow=0.0, glow_rgb=None):
    """Lambert + blinn metal sphere / rivet / joint into RGBA float buffers."""
    if r <= 0.55:
        return
    h, w = color.shape[:2]
    x0, x1 = max(0, int(cx - r - 1)), min(w, int(cx + r + 2))
    y0, y1 = max(0, int(cy - r - 1)), min(h, int(cy + r + 2))
    if x1 <= x0 or y1 <= y0:
        return
    yy, xx = np.ogrid[y0:y1, x0:x1]
    nx = (xx - cx) / r
    ny = (yy - cy) / r
    d2 = nx * nx + ny * ny
    mask = d2 <= 1.0
    if not np.any(mask):
        return
    nz = np.sqrt(np.maximum(0.0, 1.0 - d2))
    ndotl = _clamp01(nx * LIGHT[0] + ny * LIGHT[1] + nz * LIGHT[2])
    hx, hy, hz = LIGHT[0], LIGHT[1], LIGHT[2] + 1.0
    hn = sqrt(hx * hx + hy * hy + hz * hz) or 1.0
    spec = _clamp01(nx * (hx / hn) + ny * (hy / hn) + nz * (hz / hn)) ** shininess
    rim = (1.0 - nz) ** 2 * 0.32
    shade = 0.22 + 0.88 * ndotl
    rgb = base[None, None, :] * shade[..., None] + METAL_HI[None, None, :] * (spec * 0.7)[..., None]
    rgb = rgb + METAL_DARK[None, None, :] * rim[..., None]
    if glow > 0:
        g = glow_rgb if glow_rgb is not None else RED
        rgb = rgb + g[None, None, :] * (glow * (0.35 + 0.65 * nz))[..., None]
    rgb = np.clip(rgb, 0, 255)
    zs = z + nz * r
    region_z = stamp_sphere.zbuf[y0:y1, x0:x1]
    vis = mask & (zs >= region_z - 0.2)
    if not np.any(vis):
        return
    dst = color[y0:y1, x0:x1]
    for c in range(3):
        dst[..., c] = np.where(vis, rgb[..., c], dst[..., c])
    dst[..., 3] = np.where(vis, 255.0, dst[..., 3])
    color[y0:y1, x0:x1] = dst
    stamp_sphere.zbuf[y0:y1, x0:x1] = np.where(vis, zs, region_z)
    if glow > 0.05:
        gb = bloom[y0:y1, x0:x1]
        gcol = glow_rgb if glow_rgb is not None else RED
        add = (glow * (0.7 + 0.3 * nz) * (1.0 - d2 * 0.5))[..., None] * gcol[None, None, :]
        gb[..., :3] = np.clip(gb[..., :3] + np.where(mask[..., None], add, 0), 0, 255)
        gb[..., 3] = np.clip(gb[..., 3] + np.where(mask, glow * 180.0 * (1.0 - d2), 0), 0, 255)
        bloom[y0:y1, x0:x1] = gb


def stamp_emissive(color, bloom, cx, cy, r, base, z, glow=1.0, glow_rgb=None):
    """Unlit / low-shade coloured disc so lens pixels stay phosphor-green
    (g > r+15, g > b+10) and Mesh Monkeys can tint them at runtime."""
    if r <= 0.55:
        return
    h, w = color.shape[:2]
    x0, x1 = max(0, int(cx - r - 1)), min(w, int(cx + r + 2))
    y0, y1 = max(0, int(cy - r - 1)), min(h, int(cy + r + 2))
    if x1 <= x0 or y1 <= y0:
        return
    yy, xx = np.ogrid[y0:y1, x0:x1]
    nx = (xx - cx) / r
    ny = (yy - cy) / r
    d2 = nx * nx + ny * ny
    mask = d2 <= 1.0
    if not np.any(mask):
        return
    nz = np.sqrt(np.maximum(0.0, 1.0 - d2))
    # Volume, but never add a white specular that would leave the green gamut.
    shade = 0.62 + 0.38 * nz
    rgb = np.clip(base[None, None, :] * shade[..., None], 0, 255)
    # Force phosphor-green inequalities on the written pixels.
    g = rgb[..., 1]
    rgb[..., 0] = np.minimum(rgb[..., 0], g - 16)
    rgb[..., 2] = np.minimum(rgb[..., 2], g - 11)
    rgb = np.clip(rgb, 0, 255)
    zs = z + nz * r
    region_z = stamp_sphere.zbuf[y0:y1, x0:x1]
    vis = mask & (zs >= region_z - 0.2)
    if not np.any(vis):
        return
    dst = color[y0:y1, x0:x1]
    for c in range(3):
        dst[..., c] = np.where(vis, rgb[..., c], dst[..., c])
    dst[..., 3] = np.where(vis, 255.0, dst[..., 3])
    color[y0:y1, x0:x1] = dst
    stamp_sphere.zbuf[y0:y1, x0:x1] = np.where(vis, zs, region_z)
    if glow > 0.05:
        gb = bloom[y0:y1, x0:x1]
        gcol = glow_rgb if glow_rgb is not None else base
        # Keep bloom in the same green gamut (no white blow-out).
        add = (glow * (0.55 + 0.35 * nz) * (1.0 - d2 * 0.4))[..., None] * gcol[None, None, :] * 0.55
        gb[..., :3] = np.clip(gb[..., :3] + np.where(mask[..., None], add, 0), 0, 255)
        gb[..., 3] = np.clip(gb[..., 3] + np.where(mask, glow * 120.0 * (1.0 - d2), 0), 0, 255)
        bloom[y0:y1, x0:x1] = gb


def stamp_capsule(color, bloom, x1, y1, x2, y2, r1, r2, base, z, steps=None, shininess=22.0, glow=0.0, glow_rgb=None):
    dx, dy = x2 - x1, y2 - y1
    length = sqrt(dx * dx + dy * dy) or 1.0
    n = steps or max(3, int(length / max(1.7, min(r1, r2) * 0.65)))
    for i in range(n + 1):
        t = i / n
        r = r1 * (1 - t) + r2 * t
        stamp_sphere(color, bloom, x1 + dx * t, y1 + dy * t, r, base, z + t * 0.5, shininess, glow, glow_rgb)


def bezier(p0, p1, p2, n=12):
    pts = []
    for i in range(n + 1):
        t = i / n
        u = 1 - t
        x = u * u * p0[0] + 2 * u * t * p1[0] + t * t * p2[0]
        y = u * u * p0[1] + 2 * u * t * p1[1] + t * t * p2[1]
        pts.append((x, y))
    return pts


def stamp_cable(color, bloom, pts, r, base, z):
    for x, y in pts:
        stamp_sphere(color, bloom, x, y, r, base, z, shininess=40.0)


def rivet(color, bloom, x, y, r, z):
    stamp_sphere(color, bloom, x, y, r, STEEL, z + 1.0, shininess=50.0)


def new_buffers(w, h):
    color = np.zeros((h, w, 4), dtype=np.float32)
    bloom = np.zeros((h, w, 4), dtype=np.float32)
    stamp_sphere.zbuf = np.full((h, w), -1e9, dtype=np.float32)
    return color, bloom


def draw_shadow(color, cx, cy, rx, ry, strength=220):
    """Opaque dark contact plate (tk chromakey cannot do soft alpha)."""
    h, w = color.shape[:2]
    x0, x1 = max(0, int(cx - rx)), min(w, int(cx + rx))
    y0, y1 = max(0, int(cy - ry)), min(h, int(cy + ry))
    if x1 <= x0 or y1 <= y0:
        return
    yy, xx = np.ogrid[y0:y1, x0:x1]
    d2 = ((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2
    mask = d2 <= 1.0
    dst = color[y0:y1, x0:x1]
    empty = dst[..., 3] < 20
    vis = mask & empty
    dst[..., 0] = np.where(vis, 6, dst[..., 0])
    dst[..., 1] = np.where(vis, 6, dst[..., 1])
    dst[..., 2] = np.where(vis, 8, dst[..., 2])
    dst[..., 3] = np.where(vis, float(strength), dst[..., 3])
    color[y0:y1, x0:x1] = dst



def _eye_cluster(n_eyes: int):
    """Packed front-of-dome cluster. (x, y, size) in a unit bay.

    A few large lenses sit near the centre; many smaller ones ring them.
    Stages take a prefix of the same 24-point layout so the face stays
    consistent as Vex grows.
    """
    # y increases downward. x is lateral (0 is centre of the cluster).
    master = [
        # core (large)
        ( 0.00,  0.02, 1.28),
        (-0.34, -0.16, 1.06), ( 0.36, -0.12, 1.10),
        (-0.22,  0.30, 0.98), ( 0.24,  0.32, 0.96),
        # mid ring
        (-0.62,  0.02, 0.86), ( 0.64,  0.06, 0.88),
        (-0.48,  0.36, 0.80), ( 0.52,  0.38, 0.78),
        (-0.10, -0.42, 0.84), ( 0.14, -0.40, 0.82),
        ( 0.00,  0.50, 0.76),
        # outer ring
        (-0.80, -0.22, 0.66), ( 0.82, -0.18, 0.68),
        (-0.72,  0.28, 0.64), ( 0.76,  0.30, 0.62),
        (-0.38, -0.52, 0.60), ( 0.42, -0.50, 0.60),
        (-0.28,  0.58, 0.58), ( 0.32,  0.60, 0.56),
        # rim sparks
        (-0.92,  0.08, 0.50), ( 0.94,  0.12, 0.50),
        (-0.58, -0.62, 0.48), ( 0.60, -0.60, 0.48),
        ( 0.00, -0.62, 0.52),
    ]
    n = max(8, min(int(n_eyes), len(master)))
    return master[:n]


# Back-compat alias used by any leftover call sites.
def _eye_chevron(n_eyes: int):
    return _eye_cluster(n_eyes)


def flatten_for_chromakey(img: Image.Image, threshold: int = 28) -> Image.Image:
    """Tk transparentcolor cannot do semi-transparent pixels, so flatten
    coverage onto an opaque dark plate and punch fully transparent holes.
    """
    arr = np.array(img)
    a = arr[..., 3].astype(np.float32)
    mask = a >= threshold
    if mask.any():
        aa = np.where(mask, a / 255.0, 0.0)[..., None]
        rgb = arr[..., :3].astype(np.float32) * aa  # over black
        arr[..., :3] = np.clip(rgb, 0, 255).astype(np.uint8)
        arr[..., 3] = np.where(mask, 255, 0).astype(np.uint8)
        # Nudge any opaque pixel too close to Tk transparentcolor #00FF01
        # so phosphor bloom cannot punch holes in the eyes or seams.
        r = arr[..., 0].astype(np.int16)
        g = arr[..., 1].astype(np.int16)
        b = arr[..., 2].astype(np.int16)
        close = mask & (np.abs(r - 0) <= 20) & (np.abs(g - 255) <= 20) & (np.abs(b - 1) <= 20)
        if np.any(close):
            arr[..., 0] = np.where(close, np.clip(r + 48, 0, 255), arr[..., 0]).astype(np.uint8)
            arr[..., 2] = np.where(close, np.clip(b + 56, 0, 255), arr[..., 2]).astype(np.uint8)
    else:
        arr[..., 3] = 0
    return Image.fromarray(arr, "RGBA")



def stage_params(stage: str, withered: bool) -> dict:
    p = dict(STAGE.get(stage, STAGE["kit"]))
    if withered:
        p["glow"] = max(0.12, p["glow"] * 0.32)
        p["seam"] = p["seam"] * 0.25
        p["wear"] = min(1.0, p["wear"] + 0.35)
    return p


def metal_color(withered: bool) -> np.ndarray:
    if withered:
        return METAL * 0.62 + RUST * 0.38
    return METAL.copy()


def pose_params(pose: str, t: float, cfg: dict) -> dict:
    """Body-language parameters for one cycle of a pose (t in 0..1).

    hang is in 200px units at size=1 so every stage hovers on the same
    ground line, with smaller forms closer to the floor.
    """
    p = dict(
        bob=1.6 * sin(t * 2 * pi),
        hang=50.0,
        tilt=0.0,
        thorax_dx=0.0,
        thorax_dy=0.0,
        rad_spin=0.35,
        glow_mul=1.0,
        fang_flare=0.0,
        chew=0.0,
        flicker=0.0,
        wiggle=0.0,
        hunched=0.0,
        droop=0.0,
        plant=False,
        particles=False,
        food=False,
    )
    if pose == "sit":
        p["bob"] = 2.2 * sin(t * 2 * pi)
        p["hang"] = 58.0
        p["rad_spin"] = 0.35
    elif pose == "sleep":
        p["bob"] = 2.2 * sin(t * 2 * pi)
        p["hang"] = 36.0
        p["rad_spin"] = 0.12
        p["glow_mul"] = 0.32
        p["particles"] = False
    elif pose == "hover":
        p["bob"] = 3.8 * sin(t * 2 * pi)
        p["hang"] = 64.0
        p["tilt"] = 0.12 * sin(t * 2 * pi * 0.5)
        p["rad_spin"] = 0.7
    elif pose == "float":
        # Slow weightless drift: a long tilt sweep and languid trailing cables.
        p["bob"] = 5.2 * sin(t * 2 * pi)
        p["hang"] = 72.0
        p["tilt"] = 0.34 * sin(t * 2 * pi)
        p["thorax_dx"] = 3.0 * sin(t * 2 * pi)
        p["thorax_dy"] = -2.0 * cos(t * 2 * pi)
        p["rad_spin"] = 0.25
        p["glow_mul"] = 0.95
        p["wiggle"] = 3.0 * sin(t * 2 * pi * 0.5)
    elif pose == "walk":
        # Swim stroke: slow bob, slight bank, tentacles do the work.
        p["bob"] = 2.0 * sin(t * 2 * pi)
        p["hang"] = 62.0
        p["tilt"] = -0.18 * sin(t * 2 * pi)
        p["rad_spin"] = 0.7
        p["wiggle"] = 6.0
    elif pose == "play":
        p["bob"] = -10.0 * abs(sin(t * 2 * pi)) + 2.0 * sin(t * 4 * pi)
        p["hang"] = 62.0
        p["rad_spin"] = 1.4
        p["glow_mul"] = 1.15
    elif pose == "fall":
        p["bob"] = 2.2 * sin(t * 4 * pi)
        p["hang"] = 70.0
        p["rad_spin"] = 1.8
        p["wiggle"] = 10.0
    elif pose == "eat":
        p["bob"] = 1.0 * sin(t * 2 * pi)
        p["hang"] = 42.0
        p["thorax_dx"] = 5.0
        p["thorax_dy"] = 3.0
        p["chew"] = 0.5 + 0.5 * sin(t * 2 * pi * 2)
        p["food"] = True
        p["rad_spin"] = 0.4
    elif pose == "pet":
        p["bob"] = 1.6 * sin(t * 4 * pi)
        p["hang"] = 34.0
        p["wiggle"] = 5.0 * sin(t * 4 * pi)
        p["glow_mul"] = 0.42 + 0.22 * (0.5 + 0.5 * sin(t * 2 * pi))
        p["rad_spin"] = 0.2
    elif pose == "think":
        p["bob"] = 1.2 * sin(t * 2 * pi)
        p["hang"] = 52.0
        p["tilt"] = 0.48
        p["thorax_dx"] = 4.0
        p["thorax_dy"] = -3.0
        p["rad_spin"] = 3.4
        p["flicker"] = 0.35
    elif pose == "talk":
        p["bob"] = 1.0 * sin(t * 2 * pi)
        p["hang"] = 50.0
        p["flicker"] = 0.85
        p["rad_spin"] = 1.1
    elif pose == "threat":
        p["bob"] = 1.4 * sin(t * 2 * pi)
        p["hang"] = 56.0
        p["thorax_dx"] = -3.0
        p["fang_flare"] = 1.25
        p["glow_mul"] = 1.25
        p["rad_spin"] = 1.6
    elif pose == "tools":
        p["bob"] = 0.8 * sin(t * 2 * pi)
        p["hang"] = 48.0
        p["rad_spin"] = 1.5
        p["flicker"] = 0.2
    elif pose == "hungry":
        p["bob"] = 1.6 * abs(sin(t * 2 * pi))
        p["hang"] = 40.0
        p["hunched"] = 1.0
        p["thorax_dx"] = 6.0
        p["thorax_dy"] = 4.0
        p["flicker"] = 0.7
        p["rad_spin"] = 0.5
    elif pose == "tired":
        p["bob"] = 1.0 * sin(t * 2 * pi)
        p["hang"] = 36.0
        p["droop"] = 1.0
        p["glow_mul"] = 0.55
        p["rad_spin"] = 0.18
    elif pose == "crouch":
        # Coil / gather for a tentacle thrust, still hovering.
        p["bob"] = 0.6 * sin(t * 2 * pi)
        p["hang"] = 44.0
        p["hunched"] = 1.0
        p["thorax_dx"] = 8.0
        p["thorax_dy"] = 6.0
        p["fang_flare"] = 0.9
        p["glow_mul"] = 1.25
        p["rad_spin"] = 0.12
    elif pose == "leap":
        # Thrust: body stretched, tentacles kicking a wake behind.
        p["bob"] = -4.0
        p["hang"] = 74.0
        p["tilt"] = -0.38
        p["thorax_dx"] = 14.0
        p["thorax_dy"] = -8.0
        p["wiggle"] = 7.0
        p["glow_mul"] = 1.35
        p["rad_spin"] = 1.6
    elif pose == "land":
        # Glide-out: long trailing tentacles, gentle settle, no floor squash.
        p["bob"] = 2.2 * sin(t * 2 * pi)
        p["hang"] = 60.0 + 4.0 * (1.0 - t)
        p["tilt"] = -0.12
        p["thorax_dx"] = 4.0
        p["wiggle"] = 2.0 * (1.0 - t)
        p["glow_mul"] = 1.05
        p["rad_spin"] = 0.5
        p["fang_flare"] = 0.15
    return p


def tentacle_layout(n: int):
    """Waist-collar ports around the lower dome, with a clear front gap."""
    ports = []
    # Angles in [-pi, pi], 0 is +x (forward). Skip a front cone so fangs
    # stay visible; fill the sides and rear.
    gap = 0.52
    span = 2 * pi - 2 * gap
    for i in range(n):
        a = gap + span * (i + 0.5) / n
        if a > pi:
            a -= 2 * pi
        back = abs(a) > (pi * 0.55)
        ports.append((i, a, back))
    return ports


def tentacle_wave(i: int, u: float, t: float, pose: str = "hover", pulse: float = 0.0,
                  motion: str = "calm") -> float:
    """Travelling root-to-tip sine. Calm Core is a smooth sway; Mesh Monkeys twitches."""
    twitch = (motion or "calm") == "twitch"
    if pose in ("crouch", "sleep"):
        base = 0.10 * sin(t * 2 * pi + i * 0.7)
        if twitch and pose != "sleep":
            return base + 0.18 * sin(t * 2 * pi * 5.3 + i * 2.1)
        return base
    if pose in ("walk", "play"):
        mode, pulse = "stroke", max(pulse, 0.40)
    elif pose in ("leap",):
        mode, pulse = "trail", max(pulse, 0.85)
    elif pose in ("land", "fall"):
        mode = "trail"
    elif pose == "float":
        # Longer, slower trailing wake so tentacles lag the body.
        mode, pulse = "trail", max(pulse, 0.15)
        u = max(0.0, min(1.0, float(u)))
        pulse = max(0.0, min(1.5, float(pulse)))
        freq, amp = 0.28, 0.42
        amp *= 1.0 + 0.85 * pulse
        wave = amp * sin(2 * pi * (t * freq - 1.85 * u) + i * 0.85)
        if twitch:
            kick = 0.40 * amp * sin(2 * pi * (t * 4.4 + i * 0.37) - 0.9 * u)
            snap = 0.18 * amp if ((t * 9.0 + i * 1.7) % 1.0) > 0.86 else 0.0
            sign = 1.0 if (i % 2 == 0) else -1.0
            wave = wave + kick + snap * sign
        return wave
    else:
        mode = "coast"
    u = max(0.0, min(1.0, float(u)))
    pulse = max(0.0, min(1.5, float(pulse)))
    if mode == "stroke":
        freq, amp = 1.15, 1.0
    elif mode == "trail":
        freq, amp = 0.45, 0.22
    else:
        freq, amp = 0.55, 0.35
    amp *= 1.0 + 0.85 * pulse
    wave = amp * sin(2 * pi * (t * freq - 1.35 * u) + i * 0.85)
    if twitch:
        kick = 0.55 * amp * sin(2 * pi * (t * 5.6 + i * 0.37) - 0.9 * u)
        snap = 0.28 * amp if ((t * 11.0 + i * 1.7) % 1.0) > 0.84 else 0.0
        sign = 1.0 if (i % 2 == 0) else -1.0
        wave = wave + kick + snap * sign
    return wave


def tentacle_targets(i, n, a, pose, t, cx, cy, rx, ry, ground, cfg, pscale, extras):
    """Root on the lower collar and a tip with trailing secondary sway."""
    hx = cx + rx * 0.92 * sin(a)
    hy = cy + ry * 0.62 * abs(cos(a * 0.5)) + ry * 0.22
    length = (42.0 + 28.0 * cfg["length"]) * pscale * (0.85 + 0.3 * abs(sin(a)))
    # Default rest: trail rearward and outward, with a travelling ripple.
    out = sin(a) * (0.75 + 0.35 * abs(sin(a)))
    back = -abs(cos(a)) * 0.55 - 0.35
    down = 0.82
    motion = str(extras.get("motion") or "calm")
    wave = tentacle_wave(i, 1.0, t, pose, motion=motion)
    mid = tentacle_wave(i, 0.5, t, pose, motion=motion)
    lag = 0.22 * i
    sway = mid * 0.22 + sin(t * 2 * pi - lag) * 0.06
    trail = wave * 0.10
    if extras.get("droop"):
        down += 0.18
        sway *= 0.35
    if extras.get("hunched"):
        back -= 0.12
        down += 0.08
    wiggle = float(extras.get("wiggle") or 0.0) * 0.02

    if pose == "sleep":
        # Coil under the body.
        length *= 0.45
        out *= 0.35
        back = -0.15
        down = 0.35
        sway *= 0.2
    elif pose == "fall":
        ang = t * 4 * pi + i * 0.8
        out = sin(a) + 0.7 * sin(ang)
        back = -0.2 + 0.8 * cos(ang)
        down = 0.3 + 0.7 * sin(ang + 0.4)
        length *= 1.05
    elif pose == "walk":
        # Propulsive travelling stroke, root to tip, phase-offset per cable.
        down = 0.42 + 0.28 * mid
        back = -0.55 - 0.40 * wave
        out = sin(a) * (0.70 + 0.25 * wave)
        sway = mid * 0.55
        length *= 1.08
    elif pose == "hover":
        down = 0.48 + 0.10 * mid
        out *= 1.08
        sway += 0.16 * mid
        back -= 0.08
    elif pose == "play":
        flick = abs(sin(t * 2 * pi * 2 + i * 0.5))
        down -= 0.45 * flick
        out *= 1.05 + 0.1 * flick
    elif pose == "eat" and abs(a) < 1.05:
        # Front-most cables curl toward the mouth.
        down = 0.05 + 0.15 * sin(t * 2 * pi * 2 + i)
        back = 0.55
        out = 0.08 * sin(a)
        length *= 0.7
    elif pose == "pet":
        down += 0.12
        sway += wiggle
        length *= 0.92
    elif pose == "think" and abs(a) < 0.95:
        down = -0.05 + 0.25 * (0.5 + 0.5 * sin(t * 2 * pi * 3 + i))
        back = 0.45
        out = 0.2 * sin(a)
    elif pose == "threat" and abs(a) < 1.2:
        down = -0.88 - 0.08 * sin(t * 2 * pi)
        back = 0.72
        out = 0.55 * sin(a)
        length *= 0.95
    elif pose == "tools" and abs(a) < 0.95:
        down = 0.15 + 0.2 * (0.5 + 0.5 * sin(t * 2 * pi * 4 + i * 1.3))
        back = 0.5
        out = 0.15 * sin(a)
        length *= 0.72
    elif pose == "hungry":
        down += 0.1
        back -= 0.05
        sway *= 0.5
    elif pose == "tired":
        down += 0.22
        sway *= 0.25
        length *= 1.05
    elif pose == "crouch":
        # Coiled / bunched, gathering for a thrust — still off the floor.
        length *= 0.55
        down = 0.28 + 0.10 * sin(t * 2 * pi + i)
        back = -0.22
        out *= 0.40
        sway *= 0.15
    elif pose == "leap":
        # Thrust kick: stream backward as a propulsive wake.
        length *= 1.22
        down = 0.10 + 0.10 * wave
        back = -1.05
        out *= 0.40
        sway = mid * 0.35
    elif pose == "land":
        # Glide-out: trailing, gently rippling, slightly splayed.
        length *= 1.12
        down = 0.32 + 0.12 * mid
        back = -0.72
        out = (0.70 + 0.18 * abs(sin(a))) + 0.12 * wave
        sway = mid * 0.30

    ox = (out + sway) * length * 0.82
    oy = down * length + trail * 8 * pscale
    ozx = back * length * 0.85
    tipx = hx + ox + ozx
    tipy = hy + oy
    # Keep claws inside the frame (render is typically 400x400).
    tipy = min(tipy, ground + 8.0)
    # Keep left/right claws in-frame (400px render).
    tipx = min(max(tipx, 18.0), 382.0)
    return hx, hy, tipx, tipy


def _chain_points(root, tip, n_seg, sag, side_sign, wave_fn=None):
    pts = []
    dx, dy = tip[0] - root[0], tip[1] - root[1]
    L = hypot(dx, dy) or 1.0
    px, py = -dy / L, dx / L
    if px * side_sign < 0:
        px, py = -px, -py
    for k in range(n_seg + 1):
        u = k / n_seg
        # slight ease so the cable trails
        uu = u * u * (3 - 2 * u)
        x = root[0] + dx * uu
        y = root[1] + dy * uu
        arch = sin(u * pi) * sag
        x += px * arch
        y += py * arch * 0.4 + arch * 0.35
        if wave_fn is not None:
            w = float(wave_fn(u)) * (6.0 + 10.0 * u)
            x += px * w
            y += py * w * 0.35
        pts.append((x, y))
    return pts


def draw_tentacle(color, bloom, pts, cfg, metal, withered, z_base, pscale, tip_kind="claw", i=0):
    """Vertebra-like armour plates with sinew/cable bundles between them."""
    n = max(1, len(pts) - 1)
    r0 = max(10.5, min(13.2, 6.4 * pscale * cfg["limbs"]))
    r1 = max(3.4, 2.2 * pscale)
    pulse = 0.55 + 0.45 * (0.5 + 0.5 * sin((i * 0.7)))  # unused fallback
    for k in range(n):
        u0, u1 = k / n, (k + 1) / n
        ra = r0 * (1 - u0) + r1 * u0
        rb = r0 * (1 - u1) + r1 * u1
        x1, y1 = pts[k]
        x2, y2 = pts[k + 1]
        dx, dy = x2 - x1, y2 - y1
        L = hypot(dx, dy) or 1.0
        ux, uy = dx / L, dy / L
        vx, vy = -uy, ux
        # Sinew / cable bundle in the inter-plate gap (thinner, slightly off-axis).
        sinew = SINEW * 0.55 + metal * 0.35
        for s, off in ((-0.55, 0.22), (0.0, 0.16), (0.55, 0.22)):
            ox, oy = vx * ra * off * s, vy * ra * off * s
            stamp_capsule(color, bloom, x1 + ox, y1 + oy, x2 + ox, y2 + oy,
                          max(0.7, ra * 0.22), max(0.55, rb * 0.18),
                          sinew, z_base + k * 0.4, shininess=16)
        # Phosphor vein along one side (never #00FF01).
        if not withered:
            sx, sy = vx * ra * 0.38, vy * ra * 0.38
            vein = GREEN_DEEP * 0.55 + GREEN * (0.35 + 0.25 * cfg["glow"])
            stamp_capsule(color, bloom, x1 + sx, y1 + sy, x2 + sx, y2 + sy,
                          max(0.7, ra * 0.14), max(0.55, rb * 0.12),
                          vein, z_base + k * 0.4 + 0.15, shininess=8,
                          glow=0.16 * cfg["glow"] * cfg["seam"], glow_rgb=GREEN)
        # Vertebra plate at the joint: dark ring + glossy lip + mid plate.
        plate = CHITIN * 0.7 + METAL_DARK * 0.3
        stamp_sphere(color, bloom, x1, y1, ra * 1.38, plate,
                     z_base + k * 0.4 + 0.25, shininess=18)
        stamp_sphere(color, bloom, x1, y1, ra * 1.18, STEEL * 0.55 + METAL_HI * 0.20,
                     z_base + k * 0.4 + 0.4, shininess=42)
        stamp_sphere(color, bloom, x1, y1, ra * 0.72, metal * 0.9,
                     z_base + k * 0.4 + 0.5, shininess=28)
        if not withered and k % 2 == 0:
            stamp_sphere(color, bloom, x1 + vx * ra * 0.25, y1 + vy * ra * 0.25,
                         max(0.7, ra * 0.18), GREEN,
                         z_base + k * 0.4 + 0.55, shininess=8,
                         glow=0.18 * cfg["glow"] * cfg["seam"], glow_rgb=GREEN)
    tx, ty = pts[-1]
    px, py = pts[-2] if n >= 1 else (tx, ty - 2)
    dx, dy = tx - px, ty - py
    L = hypot(dx, dy) or 1.0
    ux, uy = dx / L, dy / L
    vx, vy = -uy, ux
    stamp_sphere(color, bloom, tx, ty, r1 * 1.40, STEEL * 0.7 + CHITIN * 0.3,
                 z_base + n + 0.8, shininess=40)
    if tip_kind == "blade":
        bx, by = tx + ux * 8.5 * pscale, ty + uy * 8.5 * pscale
        stamp_capsule(color, bloom, tx, ty, bx, by, r1 * 1.15, max(0.7, 0.55 * pscale),
                      STEEL, z_base + n + 1, shininess=52)
        stamp_sphere(color, bloom, bx, by, max(0.9, 0.8 * pscale), METAL_HI, z_base + n + 1.2, shininess=64)
    else:
        for s in (-1.0, 0.0, 1.0):
            gx = tx + ux * 6.4 * pscale + vx * s * 4.2 * pscale
            gy = ty + uy * 6.4 * pscale + vy * s * 4.2 * pscale
            stamp_capsule(color, bloom, tx, ty, gx, gy, r1 * 0.95, max(0.7, 0.55 * pscale),
                          STEEL, z_base + n + 1, shininess=44)
            stamp_sphere(color, bloom, gx, gy, max(0.85, 0.75 * pscale), METAL_HI, z_base + n + 1.2, shininess=58)


def draw_manipulators(color, bloom, cx, cy, rx, ry, pose, t, cfg, metal, pscale, extras, z=80):
    n = max(2, int(cfg.get("arms") or 2))
    mouth_x, mouth_y = cx + rx * 0.55, cy + ry * 0.55
    for i in range(n):
        side = -1 if i % 2 == 0 else 1
        rank = i // 2
        hx = cx + side * rx * (0.18 + 0.14 * rank) + rx * 0.18
        hy = cy + ry * 0.92
        length = (18.0 + 8.0 * cfg["size"]) * pscale
        phase = t * 2 * pi * (2.5 if pose in ("tools", "think", "eat") else 1.0) + i * 0.9
        reach = 0.35 + 0.25 * sin(phase)
        if pose == "eat":
            tipx = mouth_x + side * 6 * pscale * sin(phase)
            tipy = mouth_y + 5 * pscale * cos(phase)
        elif pose == "tools":
            tipx = hx + side * 8 * pscale + 10 * pscale
            tipy = hy + 10 * pscale - 7 * pscale * (0.5 + 0.5 * sin(phase * 1.6))
        else:
            tipx = hx + side * length * (0.6 + 0.2 * reach)
            tipy = hy + length * (0.7 + 0.15 * sin(phase))
        pts = _chain_points((hx, hy), (tipx, tipy), 3, 3.5 * pscale, side)
        r0 = 2.4 * pscale
        for k in range(len(pts) - 1):
            u = k / 3
            stamp_capsule(color, bloom, pts[k][0], pts[k][1], pts[k+1][0], pts[k+1][1],
                          r0 * (1 - u) + 0.7 * pscale, r0 * (1 - (u + 0.33)) + 0.7 * pscale,
                          metal * 1.05, z + k, shininess=28)
            stamp_sphere(color, bloom, pts[k][0], pts[k][1], r0 * 0.85 * (1 - u) + 0.8,
                         STEEL, z + k + 0.3, shininess=36)
        stamp_sphere(color, bloom, hx, hy, 2.8 * pscale, metal * 1.15, z + 2, shininess=32)


def _stamp_ellipsoid(color, bloom, cx, cy, rx, ry, metal, z, cfg, withered, squash=1.0,
                     t=0.0, glow_mul=1.0):
    h, w = color.shape[:2]
    x0, x1 = max(0, int(cx - rx - 2)), min(w, int(cx + rx + 2))
    y0, y1 = max(0, int(cy - ry - 2)), min(h, int(cy + ry + 2))
    if x1 <= x0 or y1 <= y0:
        return
    yy, xx = np.ogrid[y0:y1, x0:x1]
    nx = (xx - cx) / rx
    ny = (yy - cy) / ry
    d2 = nx * nx + ny * ny
    mask = d2 <= 1.0
    nz = np.sqrt(np.maximum(0.0, 1.0 - np.clip(d2, 0, 1)))
    ndotl = _clamp01(nx * LIGHT[0] + ny * LIGHT[1] + nz * LIGHT[2])
    hx, hy, hz = LIGHT[0], LIGHT[1], LIGHT[2] + 1.0
    hn = sqrt(hx * hx + hy * hy + hz * hz)
    spec = _clamp01(nx * (hx / hn) + ny * (hy / hn) + nz * (hz / hn)) ** 52
    rim = (1.0 - nz) ** 2 * 0.50
    shade = 0.16 + 0.96 * ndotl
    rgb = metal[None, None, :] * shade[..., None]
    rgb = rgb + METAL_HI[None, None, :] * (spec * 0.95)[..., None]
    rgb = rgb + METAL_DARK[None, None, :] * rim[..., None]
    # Riveted hexagonal / panelled plates (reads as armoured dome at 200px).
    qx = nx * (3.4 + cfg["armor"] * 1.1)
    qy = ny * (3.0 + cfg["armor"] * 1.0)
    a = np.abs(np.sin(qx))
    b = np.abs(np.sin(-0.5 * qx + 0.866 * qy * 2.0))
    c = np.abs(np.sin(-0.5 * qx - 0.866 * qy * 2.0))
    seam = np.minimum(np.minimum(a, b), c)
    plates = _clamp01((seam * 3.4) ** 2)
    rgb = rgb * (1.0 - (0.16 + 0.10 * cfg["armor"]) * (1.0 - plates)[..., None])
    rgb = rgb + METAL_HI[None, None, :] * (plates * spec * 0.10)[..., None]
    # Thin neon seams between plates. Never #00FF01.
    if not withered and glow_mul > 0:
        pulse = 0.70 + 0.30 * (0.5 + 0.5 * np.sin(t * 2 * np.pi + nx * 1.5))
        vein = np.exp(-(seam ** 2) * 110.0)
        vein = vein * (0.35 + 0.45 * pulse) * (0.22 + 0.30 * cfg["seam"]) * glow_mul
        gcol = GREEN * 0.55 + GREEN_DEEP * 0.45
        rgb = rgb * (1.0 - 0.14 * vein[..., None]) + gcol[None, None, :] * (0.70 * vein[..., None])
    wear = cfg["wear"]
    nse = np.sin((xx) * 0.17 + (yy) * 0.11) * np.cos((xx) * 0.07 - (yy) * 0.19)
    nse = (nse + 1.0) * 0.5
    lower = _clamp01((ny + 0.15) * 1.4)
    grime = lower * wear * (0.35 + 0.65 * nse)
    rgb = rgb * (1.0 - 0.45 * grime[..., None]) + GRIME[None, None, :] * (0.35 * grime[..., None])
    rust_streak = _clamp01(np.sin(nx * 9 + ny * 2) * 0.5 + 0.2) * lower * wear
    rgb = rgb * (1.0 - 0.2 * rust_streak[..., None]) + RUST[None, None, :] * (0.25 * rust_streak[..., None])
    rgb = np.clip(rgb, 0, 255)
    zs = z + nz * rx
    vis = mask & (zs >= stamp_sphere.zbuf[y0:y1, x0:x1] - 0.4)
    dst = color[y0:y1, x0:x1]
    for c in range(3):
        dst[..., c] = np.where(vis, rgb[..., c], dst[..., c])
    dst[..., 3] = np.where(vis, 255.0, dst[..., 3])
    color[y0:y1, x0:x1] = dst
    stamp_sphere.zbuf[y0:y1, x0:x1] = np.where(vis, zs, stamp_sphere.zbuf[y0:y1, x0:x1])


def _asymmetric_lenses(n: int):
    """5–7 mixed-size lens eyes in an original off-kilter cluster, unit bay."""
    layouts = {
        5: [
            (-0.78, 0.22, 1.45), (0.86, -0.10, 1.10),
            (-0.96, -0.28, 0.82), (0.72, 0.38, 0.74),
            (-0.28, -0.62, 1.00),
        ],
        6: [
            (-0.80, 0.24, 1.42), (0.88, -0.06, 1.12),
            (-0.98, -0.26, 0.80), (0.74, 0.40, 0.76),
            (-0.30, -0.64, 0.98), (0.92, -0.48, 0.70),
        ],
        7: [
            (-0.82, 0.26, 1.48), (0.90, -0.04, 1.14),
            (-1.00, -0.24, 0.84), (0.70, 0.42, 0.78),
            (-0.26, -0.66, 1.02), (0.94, -0.50, 0.68),
            (-0.58, 0.55, 0.72),
        ],
    }
    pts = layouts.get(int(n)) or layouts[5]
    return pts[: int(n)]


def draw_core(color, bloom, cx, cy, rx, ry, cfg, withered, blink, metal, z,
              glow_mul=1.0, flicker=0.0, t=0.0, tilt=0.0, pscale=1.0):
    """Egg body + large riveted dome head, beak, eye cluster, turrets, thrusters.

    cx,cy,rx,ry describe the dome. The egg body sits slightly behind and below.
    Returns the eye-bay box so eat/food can aim at the beak.
    """
    tilt_x = sin(tilt) * rx
    tilt_y = (1 - cos(tilt)) * ry * 0.45
    dcx = cx + tilt_x * 0.35
    dcy = cy + tilt_y

    # Egg-shaped body, slightly aft and below the dome so the head leads.
    bx = dcx - rx * 0.22
    by = dcy + ry * 0.72
    brx, bry = rx * 0.78, ry * 0.82
    body_metal = metal * 0.92 + OIL * 0.08
    _stamp_ellipsoid(color, bloom, bx, by, brx, bry, body_metal, z - 8, cfg, withered,
                     t=t, glow_mul=glow_mul * 0.75)

    # Large armoured dome — the readable silhouette.
    _stamp_ellipsoid(color, bloom, dcx, dcy, rx, ry, metal * 1.02, z + 8, cfg, withered,
                     t=t, glow_mul=glow_mul)

    # Rivets along a few plate intersections (cheap, readable).
    n_riv = 5 + int(cfg["rivets"] * 3)
    for i in range(n_riv):
        ang = -0.9 + 1.8 * (i / max(1, n_riv - 1))
        for lat, scale_r in ((-0.55, 0.82), (0.05, 0.95), (0.48, 0.80)):
            px = dcx + rx * scale_r * sin(ang)
            py = dcy + ry * (lat + 0.08 * cos(ang))
            rivet(color, bloom, px, py, 1.35 + 0.35 * cfg["armor"], z + 28)

    # Small antenna / dish turrets on the crown.
    n_tur = max(1, int(cfg.get("vanes") or 1))
    ps = max(0.75, rx / 48.0)
    turrets = [(-0.22, -0.92), (0.28, -0.86)][:n_tur]
    for k, (ox, oy) in enumerate(turrets):
        tx = dcx + rx * ox
        ty = dcy + ry * oy
        stamp_sphere(color, bloom, tx, ty, 6.0 * ps, metal * 1.12, z + 32, shininess=36)
        stamp_capsule(color, bloom, tx, ty, tx, ty - 7.5 * ps,
                      1.6 * ps, 1.1 * ps, STEEL, z + 34, shininess=40)
        # dish
        stamp_sphere(color, bloom, tx, ty - 9.0 * ps, 6.4 * ps, STEEL * 0.75 + METAL_DARK * 0.25,
                     z + 36, shininess=24)
        stamp_sphere(color, bloom, tx, ty - 8.6 * ps, 3.4 * ps, OIL, z + 37, shininess=18)
        rivet(color, bloom, tx + 1.6 * ps, ty - 1.0 * ps, 1.2 * ps, z + 38)

    # Under-body thruster wash — kept low and aft so it is not mistaken for eyes.
    thrust = (0.40 + 0.35 * (0.5 + 0.5 * sin(t * 2 * pi))) * glow_mul
    if withered:
        thrust *= 0.25
    tx = bx - brx * 0.05
    ty = by + bry * 0.98
    stamp_sphere(color, bloom, tx, ty, 6.5 * ps, METAL_DARK, z + 3, shininess=14)
    if thrust > 0.05:
        stamp_sphere(color, bloom, tx, ty + 5.0 * ps, 5.5 * ps, GREEN_DEEP,
                     z + 4, shininess=6, glow=0.55 * thrust * cfg["glow"], glow_rgb=GREEN)
        stamp_sphere(color, bloom, tx, ty + 9.0 * ps, 3.2 * ps, GREEN,
                     z + 5, shininess=8, glow=0.40 * thrust * cfg["glow"], glow_rgb=GREEN)

    # Recessed eye bay on the forward face of the dome.
    bay_w, bay_h = rx * 0.72, ry * 0.68
    bay_cx = dcx + rx * 0.38
    bay_cy = dcy + ry * 0.08
    h, w = color.shape[:2]
    x0, x1 = max(0, int(bay_cx - bay_w - 2)), min(w, int(bay_cx + bay_w + 2))
    y0, y1 = max(0, int(bay_cy - bay_h - 2)), min(h, int(bay_cy + bay_h + 2))
    if x1 > x0 and y1 > y0:
        yy, xx = np.ogrid[y0:y1, x0:x1]
        lx = (xx - bay_cx) / bay_w
        ly = (yy - bay_cy) / bay_h
        mask = (lx * lx + ly * ly) <= 1.0
        glass = METAL_DARK * 0.55 + GREEN_DEEP * (0.18 * cfg["glow"] * glow_mul)
        if withered:
            glass = METAL_DARK * 0.75 + RUST * 0.15
        vis = mask & (stamp_sphere.zbuf[y0:y1, x0:x1] <= z + rx + 14)
        dst = color[y0:y1, x0:x1]
        rgb = glass[None, None, :]
        for c in range(3):
            dst[..., c] = np.where(vis, rgb[..., c], dst[..., c])
        dst[..., 3] = np.where(vis, 255.0, dst[..., 3])
        color[y0:y1, x0:x1] = dst

    # Armoured beak under the cluster, pointing forward-down.
    beak_x0 = bay_cx - bay_w * 0.05
    beak_y0 = bay_cy + bay_h * 0.62
    beak_x1 = bay_cx + bay_w * 0.95
    beak_y1 = bay_cy + bay_h * 1.55
    stamp_capsule(color, bloom, beak_x0 - 3.0 * ps, beak_y0, beak_x1, beak_y1,
                  9.5 * ps * cfg["fangs"], 2.8 * ps, metal * 0.85 + STEEL * 0.15, z + 40, shininess=28)
    stamp_capsule(color, bloom, beak_x0 + 3.2 * ps, beak_y0 + 2.0 * ps, beak_x1, beak_y1,
                  8.0 * ps * cfg["fangs"], 2.2 * ps, metal * 0.7, z + 41, shininess=26)
    if not withered:
        stamp_capsule(color, bloom, beak_x0, beak_y0 + 2 * ps, beak_x1 - 1.5 * ps, beak_y1 - 1.2 * ps,
                      1.1 * ps, 0.7 * ps, GREEN_DEEP, z + 42, shininess=8,
                      glow=0.28 * cfg["glow"] * glow_mul, glow_rgb=GREEN)
    rivet(color, bloom, beak_x0 + 2 * ps, beak_y0 + 1 * ps, 1.4 * ps, z + 43)

    glow = cfg["glow"] * glow_mul

    def _draw_eye(ox, oy, er, dim=1.0):
        # Thin dark socket ring, then a strongly emissive lens (the read at 200px).
        stamp_sphere(color, bloom, ox, oy, er * 1.28, STEEL * 0.35 + METAL_DARK * 0.65,
                     z + rx + 20, shininess=26)
        lum = max(0.12, min(1.0, float(glow_mul)))
        lens = (GREEN * (0.70 + 0.30 * dim)) * lum + GREEN_DEEP * (1.0 - lum)
        if withered or lum < 0.35:
            stamp_emissive(color, bloom, ox, oy, er * 0.90, lens, z + rx + 22,
                           glow=0.45 * glow * dim, glow_rgb=GREEN)
        else:
            stamp_emissive(color, bloom, ox, oy, er * 1.00, lens, z + rx + 22,
                           glow=1.05 * glow * dim, glow_rgb=GREEN)
            if dim > 0.35:
                highlight = GREEN * (0.35 * lum) + GREEN_HOT * (0.65 * lum)
                stamp_emissive(color, bloom, ox - er * 0.16, oy - er * 0.20, er * 0.36, highlight,
                               z + rx + 24, glow=0.50 * glow * dim, glow_rgb=GREEN)

    if blink:
        # Armoured lids close over the cluster.
        stamp_capsule(color, bloom, bay_cx - bay_w * 0.85, bay_cy - 2 * ps,
                      bay_cx + bay_w * 0.85, bay_cy + 2 * ps,
                      6.5 * ps, 6.0 * ps, metal, z + rx + 22, shininess=26)
        stamp_capsule(color, bloom, bay_cx - bay_w * 0.70, bay_cy + 3 * ps,
                      bay_cx + bay_w * 0.70, bay_cy + 5 * ps,
                      4.0 * ps, 3.6 * ps, METAL_DARK, z + rx + 23, shininess=20)
    else:
        for ei, (ex, ey, es) in enumerate(_eye_cluster(int(cfg["eyes"]))):
            dim = 1.0
            if flicker > 0:
                dim = 0.22 + 0.78 * abs(sin(t * 2 * pi * 6 + ei * 0.65))
                if flicker < 0.6:
                    dim = 0.50 + 0.50 * dim
            _draw_eye(bay_cx + bay_w * ex * 0.80, bay_cy + bay_h * ey * 0.74,
                      (6.4 * es) * (rx / 52.0) * (1.0 if not withered else 0.8),
                      dim)

    return bay_cx, bay_cy, bay_w, bay_h, bx, by, brx, bry


def render_frame(stage="kit", pose="sit", t=0.0, facing=1, withered=False, blink=False,
                 scale=SCALE, motion: str = "calm") -> Image.Image:
    """t is 0..1 cycle. Returns an RGBA PIL image at SPRITE_W x SPRITE_H."""
    cfg = stage_params(stage, withered)
    W, H = SPRITE_W * scale, SPRITE_H * scale
    color, bloom = new_buffers(W, H)
    metal = metal_color(withered)
    extras = pose_params(pose, t, cfg)
    extras["motion"] = "twitch" if (motion or "calm") == "twitch" else "calm"
    sz = float(cfg.get("size", 1.0))
    pscale = scale * sz
    # Dome-led layout: slightly forward of centre, large enough to read at 200px.
    cx = W * 0.60
    rx, ry = 40.0 * pscale, 34.0 * pscale
    ground = H * 0.90
    cy = ground - (extras["hang"] * sz) * scale - ry * 0.85 + (extras["bob"] * sz) * scale
    cx = cx + extras["thorax_dx"] * pscale
    cy = cy + extras["thorax_dy"] * pscale

    # Tentacles hang from the egg body under the dome.
    body_cx = cx - rx * 0.22
    body_cy = cy + ry * 0.72
    body_rx, body_ry = rx * 0.78, ry * 0.82

    strength = 130 if pose == "fall" else 175
    draw_shadow(color, body_cx, ground, body_rx * 1.55, max(7.0, body_ry * 0.42), strength=strength)

    ports = tentacle_layout(int(cfg["tentacles"]))
    arms = []
    motion = extras["motion"]
    for i, a, back in ports:
        hx, hy, tipx, tipy = tentacle_targets(
            i, len(ports), a, pose, t, body_cx, body_cy, body_rx, body_ry, ground, cfg, pscale, extras
        )
        sag = (8.0 + 5.0 * cfg["armor"]) * pscale
        if extras.get("droop"):
            sag *= 1.25
        wave_fn = lambda u, i=i, pose=pose, t=t, motion=motion: tentacle_wave(i, u, t, pose, motion=motion) * pscale
        pts = _chain_points((hx, hy), (tipx, tipy), 6 + int(cfg["armor"] * 2), sag,
                            1 if a > 0 else -1, wave_fn=wave_fn)
        arms.append(dict(i=i, a=a, back=back, root=(hx, hy), pts=pts, kind="claw"))

    for arm in arms:
        if arm["back"]:
            draw_tentacle(color, bloom, arm["pts"], cfg, metal, withered, 10, pscale, arm["kind"], arm["i"])

    for j in range(int(cfg["cables"])):
        item = arms[(j * 3 + 1) % len(arms)]
        p0 = (body_cx, body_cy + body_ry * 0.20)
        p2 = item["root"]
        p1 = ((p0[0] + p2[0]) / 2, max(p0[1], p2[1]) + 6 * pscale)
        stamp_cable(color, bloom, bezier(p0, p1, p2, n=7), 1.6 * pscale, metal * 0.5, 22)

    bay = draw_core(color, bloom, cx, cy, rx, ry, cfg, withered, blink, metal, z=40,
                    glow_mul=extras["glow_mul"], flicker=extras["flicker"], t=t,
                    tilt=extras["tilt"], pscale=pscale)
    bay_cx, bay_cy, bay_w, bay_h = bay[0], bay[1], bay[2], bay[3]

    if pose in ("tools", "eat") and int(cfg.get("arms") or 0) > 0:
        draw_manipulators(color, bloom, cx, cy, rx, ry, pose, t, cfg, metal, pscale, extras, z=85)

    for arm in arms:
        if not arm["back"]:
            draw_tentacle(color, bloom, arm["pts"], cfg, metal, withered, 70, pscale, arm["kind"], arm["i"])
        hx, hy = arm["root"]
        stamp_sphere(color, bloom, hx, hy, max(6.5, min(10.0, 5.2 * cfg["limbs"] * pscale)),
                     metal * 1.18, 96 + (0 if arm["back"] else 8), shininess=32)
        rivet(color, bloom, hx - 1.2 * pscale, hy - 0.6 * pscale, 1.2 * pscale, 100)

    if extras["food"] and not blink:
        draw_food(color, bloom, bay_cx, bay_cy, bay_h, t, pscale, z=230)
    if extras["particles"] and not withered:
        draw_particles(color, bloom, cx, cy, ry, t, pscale, cfg["glow"], z=200)

    color_u8 = np.clip(color, 0, 255).astype(np.uint8)
    base = Image.fromarray(color_u8, "RGBA")
    bloom_u8 = np.clip(bloom, 0, 255).astype(np.uint8)
    bloom_img = Image.fromarray(bloom_u8, "RGBA")
    radius = 4.4 * scale * (0.85 + 0.28 * cfg["glow"] * extras["glow_mul"])
    glow_layer = bloom_img.filter(ImageFilter.GaussianBlur(radius=radius))
    glow2 = bloom_img.filter(ImageFilter.GaussianBlur(radius=radius * 2.1))
    out = Image.alpha_composite(Image.new("RGBA", base.size, (0, 0, 0, 0)), base)
    g2 = np.array(glow2, dtype=np.float32)
    g2[..., 3] *= 0.65
    g1 = np.array(glow_layer, dtype=np.float32)
    g1[..., 3] *= 0.95
    out = Image.alpha_composite(out, Image.fromarray(np.clip(g2, 0, 255).astype(np.uint8), "RGBA"))
    out = Image.alpha_composite(out, Image.fromarray(np.clip(g1, 0, 255).astype(np.uint8), "RGBA"))
    out = Image.alpha_composite(out, base)

    if facing < 0:
        out = out.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    if scale != 1:
        out = out.resize((SPRITE_W, SPRITE_H), Image.Resampling.LANCZOS)
    return flatten_for_chromakey(out)



def draw_fangs(color, bloom, bay_cx, bay_cy, bay_w, bay_h, cfg, metal, z, ps,
               chew=0.0, flare=0.0):
    """A pair of metallic fangs / chelicerae under the chevron."""
    f = float(cfg.get("fangs", 0.5))
    ps = max(0.55, ps)
    root_y = bay_cy + bay_h * 0.70
    length = (5.5 + 17.0 * f) * ps * (1.0 + 0.12 * flare)
    r0 = (1.5 + 2.4 * f) * ps
    r1 = (0.55 + 0.85 * f) * ps
    spread = (3.2 + 5.5 * f) * ps * (1.0 + 0.5 * flare)
    open_y = (3.0 * chew + 4.0 * flare) * ps
    fang_col = STEEL * 0.7 + CHITIN * 0.3
    for sign in (-1.0, 1.0):
        x0 = bay_cx + sign * spread * 0.28
        y0 = root_y
        stamp_sphere(color, bloom, x0, y0, r0 * 1.35, CHITIN, z - 0.4, shininess=22)
        x1 = bay_cx + sign * spread * (0.72 + 0.15 * flare)
        y1 = root_y + length + open_y
        mx = bay_cx + sign * spread * 0.55
        my = root_y + length * 0.55 + open_y * 0.5
        stamp_capsule(color, bloom, x0, y0, mx, my, r0, (r0 + r1) * 0.5, fang_col, z, shininess=40)
        stamp_capsule(color, bloom, mx, my, x1, y1, (r0 + r1) * 0.5, r1, fang_col, z + 0.5, shininess=36)
        stamp_sphere(color, bloom, x1, y1, r1 * 1.15, METAL_HI * 0.55 + STEEL * 0.45, z + 1, shininess=50)
    if f >= 0.75:
        stamp_capsule(color, bloom, bay_cx, root_y + 1.0 * ps,
                      bay_cx, root_y + length * 0.72 + open_y * 0.4,
                      r0 * 0.75, r1 * 0.9, fang_col, z + 1, shininess=38)


def draw_radar(color, bloom, cx, cy, rx, ry, cfg, metal, t, z, withered, pscale, spin=1.0):
    """Miniature dorsal radar dish. Sweeps/rotates with t * spin."""
    sz = float(cfg.get("size", 1.0))
    rad = float(cfg.get("radar", 1.0))
    stem_h = (9.0 + 8.0 * rad) * sz * pscale
    stem_r = (1.4 + 1.1 * rad) * sz * pscale
    top_x, top_y = cx, cy - ry * 0.98
    stamp_capsule(color, bloom, top_x, top_y, top_x, top_y - stem_h,
                  stem_r * 1.15, stem_r * 0.85, metal * 1.1, z + 40, shininess=32)
    # Rib the stem so it reads as fused tubing, not a plain rod.
    rings = max(3, int(3 + 3 * rad))
    for ri in range(rings):
        uy = top_y - stem_h * (ri + 0.5) / rings
        stamp_sphere(color, bloom, top_x, uy, stem_r * (1.25 if ri % 2 == 0 else 1.05),
                     STEEL * 0.7 + metal * 0.3, z + 42, shininess=36)
    px, py = top_x, top_y - stem_h
    stamp_sphere(color, bloom, px, py, stem_r * 1.55, STEEL, z + 44, shininess=48)
    rivet(color, bloom, px - stem_r * 0.4, py, stem_r * 0.45, z + 46)
    yaw = t * 2 * pi * max(0.05, spin)
    dish_w = (8.0 + 13.0 * rad) * sz * pscale * (0.28 + 0.72 * abs(cos(yaw)))
    dish_h = (4.5 + 6.5 * rad) * sz * pscale
    dx = sin(yaw) * (6.5 + 5.0 * rad) * sz * pscale
    dish_col = metal * 1.15
    n = max(5, int(5 + 6 * rad))
    for i in range(n + 1):
        u = -1.0 + 2.0 * i / n
        ox = px + dx + u * dish_w
        oy = py - 1.2 * pscale * sz + (u * u) * dish_h * 0.45
        rr = (1.7 + 1.3 * rad) * sz * pscale * (0.75 + 0.25 * (1.0 - abs(u)))
        stamp_sphere(color, bloom, ox, oy, rr, dish_col, z + 48, shininess=34)
    stamp_sphere(color, bloom, px + dx, py - 1.0 * pscale * sz, (1.3 + 0.8 * rad) * sz * pscale,
                 STEEL, z + 50, shininess=50)
    led = RED if not withered else RED_DEEP
    stamp_sphere(color, bloom, px + dx + dish_w * 0.55, py - 0.4 * pscale * sz,
                 (1.0 + 0.6 * rad) * sz * pscale, led, z + 52, shininess=16,
                 glow=(0.45 * cfg["glow"] if not withered else 0.1), glow_rgb=RED)
    stamp_capsule(color, bloom, px + dx * 0.3, py, px + dx, py + dish_h * 0.35,
                  stem_r * 0.6, stem_r * 0.4, STEEL, z + 46, shininess=28)


def draw_particles(color, bloom, cx, cy, ry, t, pscale, glow, z=200):
    for k in range(5):
        drift = ((t + k * 0.17) % 1.0)
        px = cx + (14.0 + k * 3.0) * sin(t * 2 * pi + k) * pscale
        py = cy - ry * 0.9 - drift * 36.0 * pscale
        rr = (1.2 + 0.5 * (k % 3)) * pscale
        stamp_sphere(color, bloom, px, py, rr, RED if k % 2 == 0 else RED_DEEP, z + k,
                     shininess=8, glow=0.22 * glow, glow_rgb=RED)


def draw_food(color, bloom, bay_cx, bay_cy, bay_h, t, pscale, z=230):
    scrap = np.array([92, 64, 40], dtype=np.float32)
    u = 0.5 + 0.5 * sin(t * 2 * pi * 2)
    fx = bay_cx + 2 * pscale
    fy = bay_cy + bay_h * 0.9 + (6 - 10 * u) * pscale
    stamp_sphere(color, bloom, fx, fy, 4.6 * pscale, scrap, z, shininess=16)
    stamp_sphere(color, bloom, fx + 3.0 * pscale, fy - 1.4 * pscale, 3.0 * pscale, scrap * 1.15, z + 1, shininess=18)
    stamp_sphere(color, bloom, fx - 2.2 * pscale, fy + 1.0 * pscale, 2.2 * pscale, scrap * 0.85, z + 1, shininess=14)


def frame_name(pose: str, idx: int, facing: int, withered: bool) -> str:
    side = "l" if facing < 0 else "r"
    wilt = "w" if withered else "n"
    return f"{pose}_{idx:02d}_{side}_{wilt}.png"


def _render_job(args):
    stage, pose, i, t, facing, withered, blink, path = args[:8]
    motion = args[8] if len(args) > 8 else "calm"
    img = render_frame(stage, pose, t, facing, withered, blink, motion=motion)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "PNG", optimize=True)
    return path


TWITCH_POSES = {"sit", "hover", "walk"}


def build_jobs(out_dir: Path, stages=None, motion: str = "calm", poses=None):
    out_dir = Path(out_dir)
    stages = stages or list(STAGE)
    pose_set = set(poses) if poses else None
    jobs = []
    for stage in stages:
        dest = out_dir / stage
        dest.mkdir(parents=True, exist_ok=True)
        for pose, n in FRAME_COUNTS.items():
            if pose_set is not None and pose not in pose_set:
                continue
            wilt_opts = (False, True) if pose in CORE_POSES else (False,)
            for i in range(n):
                t = i / n
                for facing in (1, -1):
                    for withered in wilt_opts:
                        name = frame_name(pose, i, facing, withered)
                        jobs.append((stage, pose, i, t, facing, withered, False, str(dest / name), motion))
        if pose_set is None or "sit" in pose_set:
            for facing in (1, -1):
                for withered in (False, True):
                    name = f"blink_{'l' if facing < 0 else 'r'}_{'w' if withered else 'n'}.png"
                    jobs.append((stage, "sit", 0, 0.0, facing, withered, True, str(dest / name), motion))
    return jobs


def build_all(out_dir: Path, stages=None, verbose=True, workers=None) -> list[Path]:
    import os
    from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

    jobs = build_jobs(out_dir, stages)
    if verbose:
        from collections import Counter
        c = Counter(j[0] for j in jobs)
        for stage, n in c.items():
            print(f"{stage}: {n} frames")
        print(f"total: {len(jobs)} frames")
    if workers is None:
        workers = min(8, os.cpu_count() or 2)
    # Prefer processes; fall back to threads if the module is __main__.
    written: list[Path] = []
    if workers > 1 and __name__ != "__main__":
        with ProcessPoolExecutor(max_workers=workers) as ex:
            for path in ex.map(_render_job, jobs, chunksize=4):
                written.append(Path(path))
    else:
        pool_cls = ThreadPoolExecutor if workers > 1 else None
        if pool_cls:
            with pool_cls(max_workers=workers) as ex:
                for path in ex.map(_render_job, jobs, chunksize=2):
                    written.append(Path(path))
        else:
            for job in jobs:
                written.append(Path(_render_job(job)))
    return written



def build_selected(out_dir: Path, poses, stages=None, verbose=True, workers=None) -> list[Path]:
    """Bake only the named poses (used for incremental crouch/leap/land drops)."""
    wanted = set(poses)
    jobs = [j for j in build_jobs(out_dir, stages) if j[1] in wanted]
    if verbose:
        print(f"selected {sorted(wanted)}: {len(jobs)} frames")
    # Reuse build_all's pool by temporarily wrapping — run the same worker path.
    import os
    from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
    if workers is None:
        workers = min(8, os.cpu_count() or 2)
    written: list[Path] = []
    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for path in ex.map(_render_job, jobs, chunksize=2):
                written.append(Path(path))
    else:
        for job in jobs:
            written.append(Path(_render_job(job)))
    return written


if __name__ == "__main__":
    import time as _time
    root = Path(__file__).resolve().parent / "sprites"
    t0 = _time.time()
    # Import-as-module so ProcessPoolExecutor workers re-import cleanly.
    import runpy
    import sys
    # Direct bake uses threads if launched as a script; prefer:
    #   python -c "from render_sprites import build_all; build_all(...)"
    files = build_all(root, workers=min(8, __import__("os").cpu_count() or 2))
    print(f"wrote {len(files)} frames in {_time.time() - t0:.1f}s to {root}")
