"""Cheap classic-fox skin. Same 200x200 RGBA frames and pose names as the squid.

A simplified side-view silhouette: dark fur, pointed ears, green lens eye,
bushy tail. Built for consistency and a small RAM footprint, not realism.
"""
from __future__ import annotations

from math import cos, pi, sin
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from render_sprites import FRAME_COUNTS, CORE_POSES, SPRITE_W, SPRITE_H, flatten_for_chromakey, frame_name

# Neon green that art.is_phosphor_green still remaps for Mesh Monkeys.
GREEN = (57, 255, 106, 255)
GREEN_DIM = (20, 80, 40, 255)
FUR = (28, 26, 30, 255)
FUR_HI = (58, 56, 62, 255)
FUR_DK = (12, 11, 13, 255)
NOSE = (8, 8, 10, 255)
INNER = (40, 22, 28, 255)


def _ellipse(draw, box, fill):
    draw.ellipse(box, fill=fill)


def render_frame(stage="kit", pose="sit", t=0.0, facing=1, withered=False, blink=False,
                 scale=2, motion: str = "calm") -> Image.Image:
    # Scale in the 200px space then optionally the caller downscales; we draw at 200.
    W, H = SPRITE_W, SPRITE_H
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    sizes = {"kit": 0.78, "symbiote": 0.86, "hive": 0.93, "alpha": 1.0}
    sz = sizes.get(stage, 0.86)
    # Vertical placement.
    bob = 1.6 * sin(t * 2 * pi)
    glow = 1.0
    head_down = 0.0
    tail_wag = 0.25 * sin(t * 2 * pi)
    leg_phase = 0.0
    mouth = 0.0
    if pose == "sleep":
        bob = 1.0 * sin(t * 2 * pi)
        glow = 0.18
        head_down = 10
        tail_wag *= 0.15
    elif pose == "sit":
        bob = 1.4 * sin(t * 2 * pi)
    elif pose in ("hover", "play"):
        bob = 5.0 * sin(t * 2 * pi)
        tail_wag = 0.45 * sin(t * 2 * pi * 2)
    elif pose == "float":
        bob = 7.0 * sin(t * 2 * pi)
        tail_wag = 0.7 * sin(t * 2 * pi)
        head_down = -2 * sin(t * 2 * pi)
    elif pose == "walk":
        bob = 2.0 * abs(sin(t * 2 * pi * 2))
        leg_phase = t * 2 * pi
        tail_wag = 0.4 * sin(t * 2 * pi * 2)
    elif pose == "fall":
        bob = -6
        head_down = -4
        tail_wag = 0.6
    elif pose == "talk":
        mouth = 3.0 * (0.5 + 0.5 * sin(t * 2 * pi * 4))
        glow = 0.7 + 0.45 * abs(sin(t * 2 * pi * 6))
    elif pose == "think":
        head_down = -3
        tail_wag *= 0.3
    elif pose == "threat":
        head_down = -2
        tail_wag = 0.2
        glow = 1.15
    elif pose == "eat":
        head_down = 6
        mouth = 2.0 * (0.5 + 0.5 * sin(t * 2 * pi * 3))
    elif pose == "pet":
        tail_wag = 0.7 * sin(t * 2 * pi * 3)
        glow = 0.85
    elif pose == "tired":
        head_down = 5
        glow = 0.45
    elif pose == "hungry":
        head_down = 4
        glow = 0.8 + 0.2 * abs(sin(t * 2 * pi))
    elif pose == "crouch":
        head_down = 6
        bob = 0
    elif pose == "leap":
        bob = -10
        tail_wag = -0.3
    elif pose == "land":
        bob = 3
        head_down = 3
    elif pose == "tools":
        mouth = 1.0

    if withered:
        glow *= 0.35

    cx, cy = 110, 128 + bob + (6 if sz < 0.85 else 0)
    s = 0.64 * sz * 200 / 96  # ~1.0 at alpha

    def sc(n):
        return n * s

    # shadow
    d.ellipse([cx - sc(36), 178, cx + sc(30), 196], fill=(8, 8, 10, 180))

    # tail
    tw = tail_wag
    tx = cx - sc(34) + sc(8) * tw
    ty = cy + sc(4) - sc(10) * tw
    d.ellipse([tx - sc(22), ty - sc(10), tx + sc(8), ty + sc(18)], fill=FUR_DK)
    d.ellipse([tx - sc(28), ty - sc(18), tx - sc(4), ty + sc(6)], fill=FUR)

    # hind / fore legs
    def leg(x, y, phase, long=18):
        lift = 4 * max(0.0, sin(phase)) if leg_phase else 0
        d.ellipse([x - sc(5), y - sc(4) - lift, x + sc(5), y + sc(long) - lift], fill=FUR_DK)

    if pose not in ("sleep", "sit") or True:
        if pose in ("sit", "sleep", "tired"):
            leg(cx - sc(10), cy + sc(16), 0, 12)
            leg(cx + sc(8), cy + sc(16), 0, 12)
        else:
            leg(cx - sc(12), cy + sc(14), leg_phase, 16)
            leg(cx - sc(2), cy + sc(14), leg_phase + pi, 16)
            leg(cx + sc(10), cy + sc(14), leg_phase + 0.4, 15)
            leg(cx + sc(18), cy + sc(14), leg_phase + pi + 0.4, 15)

    # body
    d.ellipse([cx - sc(28), cy - sc(14), cx + sc(26), cy + sc(22)], fill=FUR)
    d.ellipse([cx - sc(16), cy - sc(18), cx + sc(20), cy + sc(8)], fill=FUR_HI)

    # head
    hx, hy = cx + sc(22), cy - sc(10) + head_down
    d.ellipse([hx - sc(16), hy - sc(14), hx + sc(18), hy + sc(14)], fill=FUR)
    # snout
    d.ellipse([hx + sc(6), hy - sc(2), hx + sc(24), hy + sc(10)], fill=FUR_HI)
    d.ellipse([hx + sc(18), hy + sc(4), hx + sc(26), hy + sc(10)], fill=NOSE)
    # mouth
    if mouth > 0:
        d.ellipse([hx + sc(10), hy + sc(8), hx + sc(18), hy + sc(8) + mouth + 2], fill=INNER)
    # ears
    d.polygon([(hx - sc(10), hy - sc(8)), (hx - sc(16), hy - sc(26)), (hx - sc(2), hy - sc(12))], fill=FUR_DK)
    d.polygon([(hx + sc(2), hy - sc(10)), (hx + sc(6), hy - sc(24)), (hx + sc(12), hy - sc(8))], fill=FUR)
    d.polygon([(hx - sc(9), hy - sc(10)), (hx - sc(14), hy - sc(22)), (hx - sc(4), hy - sc(11))], fill=INNER)
    # eye
    ex, ey = hx + sc(6), hy - sc(2)
    if blink:
        d.rectangle([ex - sc(5), ey - 1, ex + sc(5), ey + 2], fill=FUR_DK)
    else:
        col = tuple(int(GREEN[i] * glow + GREEN_DIM[i] * (1 - glow)) for i in range(3)) + (255,)
        d.ellipse([ex - sc(5), ey - sc(5), ex + sc(5), ey + sc(5)], fill=(10, 12, 12, 255))
        d.ellipse([ex - sc(3.6), ey - sc(3.6), ex + sc(3.6), ey + sc(3.6)], fill=col)
        if glow > 0.4:
            d.ellipse([ex - sc(1.6), ey - sc(2.0), ex + sc(0.8), ey + sc(0.4)], fill=(200, 255, 210, 255))

    if facing < 0:
        img = img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    return flatten_for_chromakey(img)


def _render_job(args):
    stage, pose, i, t, facing, withered, blink, path = args[:8]
    img = render_frame(stage, pose, t, facing, withered, blink)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "PNG", optimize=True)
    return path


def build_all(out_dir: Path, stages=None, verbose=True, workers=None) -> list[Path]:
    from render_sprites import build_jobs
    import os
    from concurrent.futures import ThreadPoolExecutor
    jobs = build_jobs(out_dir, stages)
    if verbose:
        print(f"classic fox: {len(jobs)} frames -> {out_dir}")
    if workers is None:
        workers = min(8, os.cpu_count() or 2)
    written = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for path in ex.map(_render_job, jobs, chunksize=8):
            written.append(Path(path))
    return written


if __name__ == "__main__":
    import time
    root = Path(__file__).resolve().parent / "sprites_classic"
    t0 = time.time()
    files = build_all(root)
    print(f"wrote {len(files)} fox frames in {time.time() - t0:.1f}s")
