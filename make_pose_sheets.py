"""Build /workspace/pet/poses.png and leap.png preview sheets."""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from render_sprites import FRAME_COUNTS, render_frame

OUT_DIR = Path(__file__).resolve().parents[1]
POSES_ALL = list(FRAME_COUNTS.keys())
LABEL = (51, 255, 102, 255)  # phosphor, not #00FF01
BG = (10, 10, 14, 255)


def _font(size: int):
    for name in ("DejaVuSansMono.ttf", "Consolas.ttf", "cour.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    return ImageFont.load_default()


def poses_sheet(stage: str = "kit", path: Path | None = None) -> Path:
    path = path or (OUT_DIR / "poses.png")
    cols, sprite = 7, 200
    pad, gap, label_h = 16, 12, 18
    rows = (len(POSES_ALL) + cols - 1) // cols
    w = pad * 2 + cols * sprite + (cols - 1) * gap
    h = pad * 2 + rows * (label_h + sprite) + (rows - 1) * gap
    canvas = Image.new("RGBA", (w, h), BG)
    draw = ImageDraw.Draw(canvas)
    font = _font(14)
    for i, pose in enumerate(POSES_ALL):
        r, c = divmod(i, cols)
        x = pad + c * (sprite + gap)
        y = pad + r * (sprite + label_h + gap)
        draw.text((x + 8, y), pose, fill=LABEL, font=font)
        frame = render_frame(stage, pose, t=0.35, facing=1, withered=False)
        canvas.alpha_composite(frame, (x, y + label_h))
    rgb = Image.new("RGB", canvas.size, BG[:3])
    rgb.paste(canvas, mask=canvas.split()[-1])
    path.parent.mkdir(parents=True, exist_ok=True)
    rgb.save(path, "PNG")
    print("wrote", path, rgb.size)
    return path


def leap_strip(stage: str = "kit", path: Path | None = None) -> Path:
    path = path or (OUT_DIR / "leap.png")
    poses = ("crouch", "leap", "land")
    sprite, pad, gap, label_h = 200, 20, 16, 22
    w = pad * 2 + 3 * sprite + 2 * gap
    h = pad * 2 + label_h + sprite
    canvas = Image.new("RGBA", (w, h), BG)
    draw = ImageDraw.Draw(canvas)
    font = _font(16)
    title = _font(12)
    draw.text((pad, 4), f"{stage}  ·  thrust / glide", fill=LABEL, font=title)
    for i, pose in enumerate(poses):
        x = pad + i * (sprite + gap)
        y = pad + 8
        draw.text((x + 8, y), pose, fill=LABEL, font=font)
        t = 0.3 if pose != "leap" else 0.45
        frame = render_frame(stage, pose, t=t, facing=1, withered=False)
        canvas.alpha_composite(frame, (x, y + label_h))
    rgb = Image.new("RGB", canvas.size, BG[:3])
    rgb.paste(canvas, mask=canvas.split()[-1])
    rgb.save(path, "PNG")
    print("wrote", path, rgb.size)
    return path


def swim_strip(stage: str = "kit", path: Path | None = None) -> Path:
    path = path or (OUT_DIR / "swim.png")
    frames = 6
    sprite, pad, gap, label_h = 200, 16, 10, 22
    w = pad * 2 + frames * sprite + (frames - 1) * gap
    h = pad * 2 + label_h + sprite
    canvas = Image.new("RGBA", (w, h), BG)
    draw = ImageDraw.Draw(canvas)
    font = _font(14)
    title = _font(12)
    draw.text((pad, 4), f"{stage}  ·  swim stroke", fill=LABEL, font=title)
    for i in range(frames):
        x = pad + i * (sprite + gap)
        y = pad + 8
        tt = i / frames
        draw.text((x + 8, y), f"t={tt:.2f}", fill=LABEL, font=font)
        frame = render_frame(stage, "walk", t=tt, facing=1, withered=False)
        canvas.alpha_composite(frame, (x, y + label_h))
    rgb = Image.new("RGB", canvas.size, BG[:3])
    rgb.paste(canvas, mask=canvas.split()[-1])
    path.parent.mkdir(parents=True, exist_ok=True)
    rgb.save(path, "PNG")
    print("wrote", path, rgb.size)
    return path


if __name__ == "__main__":
    import sys
    stage = sys.argv[1] if len(sys.argv) > 1 else "kit"
    poses_sheet(stage)
    leap_strip(stage)
    swim_strip(stage)
