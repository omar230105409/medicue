"""
tools/make_logo.py
Draw the MediAssist logo (assets/logo.png): a blue rounded tile with a white chat
bubble containing a medical cross. Generated in code so it can be reproduced.

Usage:
    python tools/make_logo.py
"""

from pathlib import Path

from PIL import Image, ImageDraw

SIZE = 512
SCALE = 4  # draw large, then downsample for smooth edges
OUT = Path(__file__).resolve().parents[1] / "assets" / "logo.png"

TOP, BOTTOM = (86, 170, 236), (24, 103, 196)  # light -> deep medical blue
CROSS = (31, 119, 208)


def draw_logo(size: int = SIZE) -> Image.Image:
    s = size * SCALE
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))

    # Vertical gradient clipped to a rounded square.
    gradient = Image.new("RGBA", (s, s))
    gd = ImageDraw.Draw(gradient)
    for y in range(s):
        t = y / (s - 1)
        gd.line(
            [(0, y), (s, y)],
            fill=tuple(int(a + (b - a) * t) for a, b in zip(TOP, BOTTOM, strict=False)) + (255,),
        )
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, s - 1, s - 1], radius=int(s * 0.23), fill=255)
    img.paste(gradient, (0, 0), mask)

    d = ImageDraw.Draw(img)
    # Chat bubble with a tail at bottom-left.
    m = int(s * 0.17)
    box = [m, int(s * 0.18), s - m, int(s * 0.72)]
    d.rounded_rectangle(box, radius=int(s * 0.14), fill="white")
    d.polygon(
        [(int(s * 0.27), int(s * 0.66)), (int(s * 0.25), int(s * 0.86)), (int(s * 0.45), int(s * 0.70))],
        fill="white",
    )

    # Medical cross in the bubble.
    cx, cy = s // 2, (box[1] + box[3]) // 2
    arm, half = int(s * 0.115), int(s * 0.04)
    r = int(s * 0.018)
    d.rounded_rectangle([cx - half, cy - arm, cx + half, cy + arm], radius=r, fill=CROSS)
    d.rounded_rectangle([cx - arm, cy - half, cx + arm, cy + half], radius=r, fill=CROSS)

    return img.resize((size, size), Image.LANCZOS)


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    draw_logo().save(OUT)
    print(f"Saved {OUT}")
