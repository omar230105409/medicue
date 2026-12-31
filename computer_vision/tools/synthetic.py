"""Synthetic drawer photos: what the bottle camera would upload, plus the true count per slot.

The drawer is drawn in the canonical layout (dark matte floor, dividers, ArUco markers on white pads, one
blister strip per slot, bubbles-up or foil-up), then projected into a 1024x768 camera frame with a small
random shift, rotation, tilt and brightness change, a little blur and noise, and saved as a JPEG. `barrel`
adds the curved picture of a wide-angle lens. slot_edges says where the walls between the slots ended up in
the photo: what the owner of a bottle without markers (drawer-v2) marks in the app.

Used by the tests and as sample photos for demos and the bottle simulator:

    python -m computer_vision.tools.synthetic --out samples/ --count 5 --seed 1
"""

import argparse
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import cv2
import numpy as np

from computer_vision.runtime.layouts import DrawerLayout, SlotRect, load_layout
from computer_vision.runtime.types import SlotPositions

CAMERA_SIZE = (1024, 768)  # width, height of the bottle camera's photo
FLOOR_GRAY = 38
DIVIDER_GRAY = 64
WALL_GRAY = 22
PAD_GRAY = 245  # white quiet zone around each marker
BASE_FILL = 0.9  # share of the camera frame the drawer fills before jitter

Side = Literal["front", "back"]


@dataclass(frozen=True)
class SlotSpec:
    """What to put in one slot: a strip with `pockets` pockets of which `full` still hold a pill."""

    pockets: int = 10
    full: int = 10
    side: Side = "front"
    columns: int = 2
    pill: Literal["round", "capsule"] = "round"

    def __post_init__(self) -> None:
        if not 0 <= self.full <= self.pockets <= 40:
            raise ValueError("need 0 <= full <= pockets <= 40")
        if self.columns not in (1, 2, 3):
            raise ValueError("columns must be 1, 2 or 3")


EMPTY_SLOT = SlotSpec(pockets=0, full=0)


@dataclass(frozen=True)
class SlotTruth:
    """The true content of one slot. boxes: (pocket class, (x1, y1, x2, y2)) in canonical pixels."""

    slot_number: int
    pockets: int
    pills_left: int
    side: Literal["front", "back", "none"]
    boxes: tuple[tuple[str, tuple[float, float, float, float]], ...] = ()

    @property
    def pockets_used(self) -> int:
        return self.pockets - self.pills_left


@dataclass(frozen=True)
class SyntheticPhoto:
    """jpeg: what the bottle uploads. image: the same photo before JPEG. canonical: the drawer as the aligner
    should see it. slots: the ground truth. slot_edges: the marked slot positions (align.py)."""

    jpeg: bytes
    image: np.ndarray
    canonical: np.ndarray
    slots: tuple[SlotTruth, ...] = field(default_factory=tuple)
    slot_edges: tuple[tuple[tuple[float, float], tuple[float, float]], ...] = ()

    @property
    def positions(self) -> SlotPositions:
        return SlotPositions(self.slot_edges)


def random_slots(rng: np.random.Generator, count: int = 4, back_share: float = 0.3) -> list[SlotSpec]:
    """Random but plausible slot contents (sometimes an empty slot, sometimes a strip turned over)."""
    specs = []
    for _ in range(count):
        if rng.random() < 0.1:
            specs.append(EMPTY_SLOT)
            continue
        pockets = int(rng.integers(4, 15))
        specs.append(
            SlotSpec(
                pockets=pockets,
                full=int(rng.integers(0, pockets + 1)),
                side="back" if rng.random() < back_share else "front",
                columns=1 if pockets <= 5 else 2,
                pill="capsule" if rng.random() < 0.3 else "round",
            )
        )
    return specs


def make_drawer_photo(
    slots: Sequence[SlotSpec] | None = None,
    *,
    seed: int = 0,
    hardware_version: str = "drawer-v1",
    hide_markers: Sequence[int] = (),
    move_markers: dict[int, tuple[float, float]] | None = None,
    max_rotation_deg: float = 3.0,
    max_shift_px: float = 20.0,
    max_tilt_px: float = 6.0,
    brightness: float | None = None,
    barrel: float = 0.0,
    quality: int = 88,
) -> SyntheticPhoto:
    """One synthetic drawer photo. slots defaults to random contents; hide_markers and move_markers
    (marker id -> canonical pixel offset) simulate covered or misplaced markers."""
    rng = np.random.default_rng(seed)
    layout = load_layout(hardware_version)
    if slots is None:
        slots = random_slots(rng, len(layout.slots))
    if len(slots) != len(layout.slots):
        raise ValueError(f"{hardware_version} has {len(layout.slots)} slots, got {len(slots)} slot specs")
    canonical, truths = render_drawer(
        layout, slots, rng, hide_markers=hide_markers, move_markers=move_markers
    )
    if brightness is None:
        brightness = float(rng.uniform(0.85, 1.15))
    image, matrix = to_camera(
        canonical,
        rng,
        max_rotation_deg=max_rotation_deg,
        max_shift_px=max_shift_px,
        max_tilt_px=max_tilt_px,
        brightness=brightness,
        barrel=barrel,
    )
    ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    assert ok, "JPEG encoding failed"
    return SyntheticPhoto(
        jpeg=encoded.tobytes(),
        image=image,
        canonical=canonical,
        slots=tuple(truths),
        slot_edges=_edges_in_photo(layout, matrix, barrel),
    )


def _edges_in_photo(layout: DrawerLayout, matrix: np.ndarray, barrel: float):
    """The (top, bottom) end of every wall between the slots, as fractions of the photo."""
    xs, top, bottom = layout.wall_lines()
    points = np.array([[(x, y)] for x in xs for y in (top, bottom)], dtype=np.float64)
    points = _bend(cv2.perspectiveTransform(points, matrix).reshape(-1, 2), barrel)
    fractions = [(float(x) / CAMERA_SIZE[0], float(y) / CAMERA_SIZE[1]) for x, y in points]
    return tuple(zip(fractions[::2], fractions[1::2], strict=True))


def _unbend(points: np.ndarray, barrel: float) -> np.ndarray:
    """Where a pixel of the curved picture would be with a perfect lens. barrel 0.2 is a clear wide angle."""
    centre = np.array(CAMERA_SIZE, dtype=np.float64) / 2
    offset = (points - centre) / centre[0]
    return centre + offset * (1 + barrel * np.sum(offset**2, axis=-1, keepdims=True)) * centre[0]


def _bend(points: np.ndarray, barrel: float) -> np.ndarray:
    """The inverse of _unbend, by repeated correction."""
    bent = points.copy()
    for _ in range(30):
        bent += points - _unbend(bent, barrel)
    return bent


def render_drawer(
    layout: DrawerLayout,
    slots: Sequence[SlotSpec],
    rng: np.random.Generator,
    *,
    hide_markers: Sequence[int] = (),
    move_markers: dict[int, tuple[float, float]] | None = None,
) -> tuple[np.ndarray, list[SlotTruth]]:
    """The drawer seen straight from above in canonical pixels, plus the truth per slot."""
    noise = rng.normal(0, 5, (layout.height, layout.width)).astype(np.float32)
    floor = FLOOR_GRAY + cv2.GaussianBlur(noise, (0, 0), 2)
    image = cv2.cvtColor(np.clip(floor, 0, 255).astype(np.uint8), cv2.COLOR_GRAY2BGR)

    ordered = sorted(layout.slots, key=lambda s: s.x)
    top = min(s.y for s in layout.slots)
    bottom = max(s.y + s.h for s in layout.slots)
    for left, right in zip(ordered, ordered[1:], strict=False):
        cv2.rectangle(image, (left.x + left.w, top), (right.x - 1, bottom), (DIVIDER_GRAY,) * 3, -1)

    if not layout.markers:  # the outer walls show where a drawer without markers ends
        cv2.rectangle(image, (0, 0), (layout.width - 1, layout.height - 1), (DIVIDER_GRAY,) * 3, 12)
    dictionary = cv2.aruco.getPredefinedDictionary(layout.aruco_dictionary_id())
    move_markers = move_markers or {}
    for marker in layout.markers:
        if marker.id in hide_markers:
            continue
        dx, dy = move_markers.get(marker.id, (0.0, 0.0))
        x, y, size = round(marker.x + dx), round(marker.y + dy), round(marker.size)
        pad = math.ceil(size / 4)
        cv2.rectangle(
            image, (x - pad, y - pad), (x + size + pad - 1, y + size + pad - 1), (PAD_GRAY,) * 3, -1
        )
        tile = cv2.aruco.generateImageMarker(dictionary, marker.id, size)
        image[y : y + size, x : x + size] = cv2.cvtColor(tile, cv2.COLOR_GRAY2BGR)

    truths = [
        _draw_strip(image, rect, spec, rng)
        for rect, spec in zip(sorted(layout.slots, key=lambda s: s.slot_number), slots, strict=True)
    ]
    return image, truths


def to_camera(
    canonical: np.ndarray,
    rng: np.random.Generator,
    *,
    max_rotation_deg: float,
    max_shift_px: float,
    max_tilt_px: float,
    brightness: float,
    barrel: float = 0.0,
    size: tuple[int, int] = CAMERA_SIZE,
) -> tuple[np.ndarray, np.ndarray]:
    """Project the canonical drawer into the camera frame with a little shift, rotation, tilt and noise.
    Returns the photo and the matrix from canonical to (unbent) photo pixels."""
    height, width = canonical.shape[:2]
    cam_w, cam_h = size
    scale = BASE_FILL * min(cam_w / width, cam_h / height)
    angle = math.radians(rng.uniform(-max_rotation_deg, max_rotation_deg))
    shift = rng.uniform(-max_shift_px, max_shift_px, 2)
    cos, sin = math.cos(angle), math.sin(angle)
    src = np.array([[0, 0], [width, 0], [width, height], [0, height]], dtype=np.float32)
    dst = []
    for x, y in src:
        cx, cy = (x - width / 2) * scale, (y - height / 2) * scale
        tilt = rng.uniform(-max_tilt_px, max_tilt_px, 2)
        dst.append(
            [
                cam_w / 2 + cx * cos - cy * sin + shift[0] + tilt[0],
                cam_h / 2 + cx * sin + cy * cos + shift[1] + tilt[1],
            ]
        )
    matrix = cv2.getPerspectiveTransform(src, np.array(dst, dtype=np.float32))
    photo = cv2.warpPerspective(canonical, matrix, size, flags=cv2.INTER_LINEAR, borderValue=(WALL_GRAY,) * 3)

    if barrel:
        grid = np.stack(np.meshgrid(np.arange(cam_w), np.arange(cam_h)), axis=-1).astype(np.float64)
        source = _unbend(grid, barrel).astype(np.float32)
        photo = cv2.remap(photo, source, None, cv2.INTER_LINEAR, borderValue=(WALL_GRAY,) * 3)

    # Light from the bottle's LED: brightest in the middle, a little darker in the corners.
    yy, xx = np.mgrid[0:cam_h, 0:cam_w].astype(np.float32)
    distance = np.hypot((xx - cam_w / 2) / cam_w, (yy - cam_h / 2) / cam_h)
    light = brightness * (1.0 - 0.25 * distance)
    out = photo.astype(np.float32) * light[..., None] + rng.normal(0, 2.5, photo.shape)
    out = cv2.GaussianBlur(out, (3, 3), 0.7)
    return np.clip(out, 0, 255).astype(np.uint8), matrix


def _draw_strip(image: np.ndarray, rect: SlotRect, spec: SlotSpec, rng: np.random.Generator) -> SlotTruth:
    """Draw one blister strip in a slot; returns the truth for that slot."""
    if spec.pockets == 0:
        return SlotTruth(rect.slot_number, 0, 0, "none")

    columns = min(spec.columns, spec.pockets)
    rows = math.ceil(spec.pockets / columns)
    pitch = min(0.8 * rect.w / columns, 0.86 * rect.h / rows, 72.0)
    radius = 0.36 * pitch
    strip_w, strip_h = columns * pitch + 0.3 * pitch, rows * pitch + 0.3 * pitch

    angle = rng.uniform(-2.0, 2.0)
    swing_x = strip_h / 2 * math.sin(math.radians(abs(angle)))
    swing_y = strip_w / 2 * math.sin(math.radians(abs(angle)))
    slack_x = max(0.0, (rect.w - strip_w) / 2 - swing_x - 4)
    slack_y = max(0.0, (rect.h - strip_h) / 2 - swing_y - 4)
    centre = (
        rect.x + rect.w / 2 + rng.uniform(-slack_x, slack_x),
        rect.y + rect.h / 2 + rng.uniform(-slack_y, slack_y),
    )

    front = spec.side == "front"
    body_gray = rng.uniform(165, 185) if front else rng.uniform(190, 210)
    box = cv2.boxPoints((centre, (strip_w, strip_h), angle)).astype(np.int32)
    cv2.fillPoly(image, [box], (body_gray,) * 3, cv2.LINE_AA)
    cv2.polylines(image, [box], True, (body_gray - 25,) * 3, 2, cv2.LINE_AA)
    if not front:
        _draw_print(image, centre, strip_w, strip_h, angle, body_gray, rng)

    theta = math.radians(angle)
    full_set = set(rng.choice(spec.pockets, size=spec.full, replace=False).tolist())
    pill_color = _pill_color(rng)
    boxes = []
    for index in range(spec.pockets):
        row, col = divmod(index, columns)
        lx = (col + 0.5) * pitch - columns * pitch / 2
        ly = (row + 0.5) * pitch - rows * pitch / 2
        px = centre[0] + lx * math.cos(theta) - ly * math.sin(theta)
        py = centre[1] + lx * math.sin(theta) + ly * math.cos(theta)
        full = index in full_set
        if front:
            _draw_front_pocket(image, (px, py), radius, full, spec.pill, pill_color, angle, body_gray, rng)
        else:
            _draw_back_pocket(image, (px, py), radius, full, body_gray, rng)
        cls = f"{'full' if full else 'empty'}_{spec.side}"
        boxes.append((cls, (px - radius, py - radius, px + radius, py + radius)))
    return SlotTruth(rect.slot_number, spec.pockets, spec.full, spec.side, tuple(boxes))


def _pill_color(rng: np.random.Generator) -> tuple[float, float, float]:
    """Light pill colours (BGR): white, cream, pale pink, pale blue."""
    choices = [(242, 242, 242), (205, 236, 246), (228, 226, 250), (250, 236, 222)]
    return choices[int(rng.integers(len(choices)))]


def _draw_front_pocket(
    image: np.ndarray,
    centre: tuple[float, float],
    radius: float,
    full: bool,
    pill: str,
    color: tuple[float, float, float],
    angle: float,
    body_gray: float,
    rng: np.random.Generator,
) -> None:
    """A clear plastic bubble seen from above: a pill inside, or a dark hole where the pill was pushed out."""
    c = (round(centre[0]), round(centre[1]))
    r = round(radius)
    cv2.circle(image, c, r, (body_gray + 10,) * 3, -1, cv2.LINE_AA)
    if full:
        if pill == "round":
            cv2.circle(image, c, round(radius * 0.8), color, -1, cv2.LINE_AA)
        else:
            axes = (round(radius * 0.88), round(radius * 0.52))
            cv2.ellipse(image, c, axes, angle + 90, 0, 360, color, -1, cv2.LINE_AA)
        spot = (round(centre[0] - radius * 0.3), round(centre[1] - radius * 0.3))
        cv2.circle(image, spot, max(2, round(radius * 0.12)), (255, 255, 255), -1, cv2.LINE_AA)
    else:
        cv2.fillPoly(
            image, [_ragged_circle(centre, radius * 0.82, rng)], (rng.uniform(45, 70),) * 3, cv2.LINE_AA
        )
    cv2.circle(image, c, r, (min(255.0, body_gray + 40),) * 3, 2, cv2.LINE_AA)


def _draw_back_pocket(
    image: np.ndarray,
    centre: tuple[float, float],
    radius: float,
    full: bool,
    body_gray: float,
    rng: np.random.Generator,
) -> None:
    """The foil side: an intact sealed circle, or a torn hole with bright foil flaps."""
    c = (round(centre[0]), round(centre[1]))
    if full:
        cv2.circle(image, c, round(radius), (body_gray + 8,) * 3, -1, cv2.LINE_AA)
        cv2.circle(image, c, round(radius), (body_gray - 22,) * 3, 2, cv2.LINE_AA)
        return
    cv2.fillPoly(image, [_ragged_circle(centre, radius * 0.85, rng, jag=0.18)], (rng.uniform(40, 60),) * 3)
    for _ in range(3):
        a = rng.uniform(0, 2 * math.pi)
        tip = (centre[0] + math.cos(a) * radius * 0.35, centre[1] + math.sin(a) * radius * 0.35)
        base1 = (centre[0] + math.cos(a - 0.4) * radius * 0.85, centre[1] + math.sin(a - 0.4) * radius * 0.85)
        base2 = (centre[0] + math.cos(a + 0.4) * radius * 0.85, centre[1] + math.sin(a + 0.4) * radius * 0.85)
        flap = np.array([tip, base1, base2], dtype=np.int32)
        cv2.fillPoly(image, [flap], (min(255.0, body_gray + 25),) * 3, cv2.LINE_AA)


def _draw_print(
    image: np.ndarray,
    centre: tuple[float, float],
    width: float,
    height: float,
    angle: float,
    body_gray: float,
    rng: np.random.Generator,
) -> None:
    """Printed text on the foil: rows of short dark dashes."""
    theta = math.radians(angle)
    y = -height / 2 + 8
    while y < height / 2 - 8:
        x = -width / 2 + 6
        while x < width / 2 - 12:
            length = rng.uniform(4, 12)
            points = []
            for lx in (x, x + length):
                points.append(
                    (
                        round(centre[0] + lx * math.cos(theta) - y * math.sin(theta)),
                        round(centre[1] + lx * math.sin(theta) + y * math.cos(theta)),
                    )
                )
            cv2.line(image, points[0], points[1], (body_gray - 45,) * 3, 1, cv2.LINE_AA)
            x += length + rng.uniform(3, 6)
        y += rng.uniform(9, 13)


def _ragged_circle(
    centre: tuple[float, float], radius: float, rng: np.random.Generator, jag: float = 0.1
) -> np.ndarray:
    """A torn, roughly circular outline."""
    angles = np.linspace(0, 2 * math.pi, 18, endpoint=False)
    radii = radius * (1 + rng.uniform(-jag, jag, angles.size))
    points = np.stack([centre[0] + radii * np.cos(angles), centre[1] + radii * np.sin(angles)], axis=1)
    return points.round().astype(np.int32)


def main(argv: Sequence[str] | None = None) -> int:
    """Write sample photos (photo_000.jpg ...) and their truth (photo_000.json) to a folder."""
    parser = argparse.ArgumentParser(description="Write synthetic drawer photos with their true counts.")
    parser.add_argument("--out", type=Path, required=True, help="output folder")
    parser.add_argument("--count", type=int, default=5)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--hardware-version", default="drawer-v1")
    args = parser.parse_args(argv)

    args.out.mkdir(parents=True, exist_ok=True)
    for index in range(args.count):
        photo = make_drawer_photo(seed=args.seed + index, hardware_version=args.hardware_version)
        stem = args.out / f"photo_{index:03d}"
        stem.with_suffix(".jpg").write_bytes(photo.jpeg)
        truth = [
            {
                "slot_number": s.slot_number,
                "pockets": s.pockets,
                "pills_left": s.pills_left,
                "pockets_used": s.pockets_used,
                "side": s.side,
            }
            for s in photo.slots
        ]
        stem.with_suffix(".json").write_text(
            json.dumps({"slots": truth, "slot_positions": photo.positions.to_json()}, indent=2),
            encoding="utf-8",
        )
    print(f"wrote {args.count} photos to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
