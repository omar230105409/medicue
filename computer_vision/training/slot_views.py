"""Add drawer-scale copies of the training photos: each strip photo placed in one slot of the drawer.

    python -m computer_vision.training.slot_views            # after merge.py, before train.py

Why: the server runs the detector on one slot crop at a time (runtime/pipeline.py). In a slot the strip is
small (drawer-v1: 196 x 600 px), much smaller than in the public close-up photos, and the first model counted
far worse at that size (55% exact vs 94% on the close-ups). These copies teach it pills at the size it will
see them. For every train/val photo it writes --copies new images: the photo turned upright if needed,
shrunk to a random size that fits the slot, at a random place on a dark matte floor, with its boxes moved
the same way. The test split is left alone.
"""

import argparse
import random
from pathlib import Path

import cv2
import numpy as np

from computer_vision.runtime.layouts import load_layout
from computer_vision.training.common import DEFAULT_WORK, IMAGE_SUFFIXES

PREFIX = "slotview_"


def rotate_labels_clockwise(boxes: list[list[float]]) -> list[list[float]]:
    """YOLO boxes (cls, cx, cy, w, h in 0..1) of an image turned 90 degrees clockwise."""
    return [[c, 1 - cy, cx, h, w] for c, cx, cy, w, h in boxes]


def place(photo: np.ndarray, boxes: list[list[float]], width: int, height: int, rng: random.Random):
    """The photo shrunk onto a dark slot-sized canvas, and its boxes in canvas coordinates (0..1)."""
    if photo.shape[1] > photo.shape[0]:  # strips lie lengthwise in a slot
        photo = cv2.rotate(photo, cv2.ROTATE_90_CLOCKWISE)
        boxes = rotate_labels_clockwise(boxes)
    h, w = photo.shape[:2]
    fit = min((width - 8) / w, (height - 8) / h)
    scale = fit * rng.uniform(0.6, 1.0)
    sw, sh = max(1, int(w * scale)), max(1, int(h * scale))
    small = cv2.resize(photo, (sw, sh), interpolation=cv2.INTER_AREA)
    gray = rng.randint(18, 45)
    canvas = np.clip(np.random.default_rng(rng.randint(0, 2**31)).normal(gray, 4, (height, width, 3)), 0, 255)
    canvas = canvas.astype(np.uint8)
    ox, oy = rng.randint(0, width - sw), rng.randint(0, height - sh)
    canvas[oy : oy + sh, ox : ox + sw] = small
    moved = [
        [c, (ox + cx * sw) / width, (oy + cy * sh) / height, bw * sw / width, bh * sh / height]
        for c, cx, cy, bw, bh in boxes
    ]
    return canvas, moved


def read_boxes(label: Path) -> list[list[float]]:
    rows = [line.split() for line in label.read_text().splitlines() if line.strip()]
    return [[int(r[0]), *map(float, r[1:5])] for r in rows]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--work", type=Path, default=DEFAULT_WORK)
    parser.add_argument("--copies", type=int, default=2, help="drawer-scale copies per photo")
    parser.add_argument("--hardware-version", default="drawer-v1")
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)

    slot = load_layout(args.hardware_version).slots[0]
    rng = random.Random(args.seed)
    merged = args.work / "merged"
    for split in ("train", "val"):
        images, labels = merged / "images" / split, merged / "labels" / split
        for old in images.glob(f"{PREFIX}*"):  # rerunning replaces the copies
            old.unlink()
            (labels / (old.stem + ".txt")).unlink(missing_ok=True)
        made = 0
        for image in sorted(p for p in images.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES):
            photo, label = cv2.imread(str(image)), labels / (image.stem + ".txt")
            if photo is None or not label.is_file():
                continue
            boxes = read_boxes(label)
            for i in range(args.copies):
                canvas, moved = place(photo, boxes, slot.w, slot.h, rng)
                name = f"{PREFIX}{i}_{image.stem}"
                cv2.imwrite(str(images / f"{name}.jpg"), canvas, [cv2.IMWRITE_JPEG_QUALITY, 90])
                (labels / f"{name}.txt").write_text(
                    "".join(f"{c} {cx:.6f} {cy:.6f} {bw:.6f} {bh:.6f}\n" for c, cx, cy, bw, bh in moved)
                )
                made += 1
        print(f"{split}: wrote {made} drawer-scale copies ({slot.w}x{slot.h} slot)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
