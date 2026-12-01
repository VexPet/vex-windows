#!/usr/bin/env python3
"""Render a preview sheet of Vex on a dark desktop, for the report."""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageFilter

import art

OUT = Path(__file__).resolve().parents[1] / "screenshot.png"
STAGE_LABELS = {
    "kit": "Imp Kit",
    "symbiote": "Shade Symbiote",
    "hive": "Hive Demon",
    "alpha": "Necrotic Alpha",
}


def font(size: int, bold: bool = False):
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def desktop_bg(w=1280, h=720) -> Image.Image:
    img = Image.new("RGB", (w, h), "#0b0710")
    d = ImageDraw.Draw(img)
    # faint hive-grid
    for x in range(0, w, 48):
        d.line([(x, 0), (x, h)], fill="#1a1224", width=1)
    for y in range(0, h, 48):
        d.line([(0, y), (w, y)], fill="#1a1224", width=1)
    # a few sigil-ish diamonds
    for cx, cy in ((180, 140), (980, 200), (240, 480)):
        d.polygon([(cx, cy - 18), (cx + 18, cy), (cx, cy + 18), (cx - 18, cy)], outline="#3a2460")
    # fake taskbar
    d.rectangle([0, h - 40, w, h], fill="#101018")
    d.rectangle([0, h - 41, w, h - 40], fill="#2a2038")
    d.ellipse([14, h - 30, 34, h - 10], fill="#ff3a2e")
    d.text((44, h - 28), "12:57 AM", font=font(12), fill="#c8bdd8")
    return img


def main() -> None:
    w, h = 1280, 720
    bg = desktop_bg(w, h)
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    canvas.paste(bg.convert("RGBA"))
    d = ImageDraw.Draw(canvas)
    d.text((40, 28), "Vex", font=font(36, True), fill="#ff3a2e")
    d.text((120, 44), "desktop pet  ·  original hovering hunter-machine", font=font(16), fill="#9a89b0")
    d.text((40, 80), "Click the pet for Feed, Play, Pet, Sleep. Drag to move. Vex swims the desktop in zero-g on vertebra-segmented tentacles.",
           font=font(14), fill="#d8cee8")

    # Four evolution portraits
    poses = [("kit", "hover", 0.6, 1), ("symbiote", "walk", 0.9, 1),
             ("hive", "hover", 0.3, -1), ("alpha", "play", 1.1, 1)]
    x = 40
    for stage, pose, t, facing in poses:
        sprite = art.render_pillow(stage, pose, t=t, facing=facing, scale=1)
        # card
        card_x, card_y = x, 120
        d.rounded_rectangle([card_x, card_y, card_x + 280, card_y + 390], 16, fill="#120e18", outline="#ff3a2e")
        d.text((card_x + 20, card_y + 14), STAGE_LABELS[stage], font=font(16, True), fill="#efe6f8")
        d.text((card_x + 20, card_y + 38), pose, font=font(12), fill="#9a89b0")
        # center sprite in card
        sx = card_x + (280 - sprite.width) // 2
        sy = card_y + 70
        canvas.alpha_composite(sprite, (sx, sy))
        x += 300

    # Live-style strip along the taskbar
    live = art.render_pillow("kit", "hover", t=1.4, facing=1, scale=1)
    # speech bubble sits on the taskbar strip, not over the stage cards
    bx, by = 40, h - 40 - 64
    d.rounded_rectangle([bx, by, bx + 320, by + 52], 10, fill="#120e18", outline="#ff3a2e")
    d.text((bx + 14, by + 8), "Boo. I live here now. Try not to", font=font(13), fill="#efe6f8")
    d.text((bx + 14, by + 26), "park a window on my tentacles.", font=font(13), fill="#efe6f8")
    canvas.alpha_composite(live, (w - live.width - 40, h - 40 - live.height + 8))

    out = canvas.convert("RGB")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    out.save(OUT, "PNG")
    print("wrote", OUT, out.size)


if __name__ == "__main__":
    main()
