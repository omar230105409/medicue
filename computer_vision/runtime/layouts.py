"""Drawer layouts: where the slots (and the alignment markers, if any) are, per bottle hardware version.

Each hardware version has one JSON file in the layouts/ folder next to this module (drawer-v1.json, ...).
Positions are pixels in the canonical image: the drawer seen straight from above after alignment.
"""

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2

LAYOUTS_DIR = Path(__file__).resolve().parent / "layouts"
_VERSION_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


class LayoutError(ValueError):
    """Unknown hardware version or a broken layout file (a configuration error, not a bad photo)."""


@dataclass(frozen=True)
class Marker:
    """One ArUco marker: x, y is the top-left corner of the black square, size its side."""

    id: int
    x: float
    y: float
    size: float

    def corners(self) -> list[tuple[float, float]]:
        """The 4 corners in ArUco order: top-left, top-right, bottom-right, bottom-left."""
        x, y, s = self.x, self.y, self.size
        return [(x, y), (x + s, y), (x + s, y + s), (x, y + s)]


@dataclass(frozen=True)
class SlotRect:
    """One slot (compartment) of the drawer in canonical pixels."""

    slot_number: int
    x: int
    y: int
    w: int
    h: int

    def contains(self, px: float, py: float) -> bool:
        return self.x <= px < self.x + self.w and self.y <= py < self.y + self.h


@dataclass(frozen=True)
class DrawerLayout:
    """Everything the server needs to know about one drawer design."""

    hardware_version: str
    width: int
    height: int
    aruco_dictionary: str
    marker_size_mm: float
    min_markers: int
    markers: tuple[Marker, ...]
    slots: tuple[SlotRect, ...]
    floor_max_gray: int
    model_scale: float = 1.0  # size at which a trained model is shown a slot (pipeline.find_slot_pockets)
    guard_markers: tuple[int, ...] = ()  # ids of the markers on the body that show whether the camera moved

    def aruco_dictionary_id(self) -> int:
        return getattr(cv2.aruco, self.aruco_dictionary)

    def marker(self, marker_id: int) -> Marker | None:
        return next((m for m in self.markers if m.id == marker_id), None)

    def slots_left_to_right(self) -> list[SlotRect]:
        return sorted(self.slots, key=lambda s: s.x)

    def wall_lines(self) -> tuple[list[float], float, float]:
        """The middle of every wall that separates the slots, in canonical pixels: the x of the n + 1 upright
        walls (outer wall, dividers, outer wall), then the y of the top and the bottom wall."""
        slots = self.slots_left_to_right()
        gaps = [(b.x - a.x - a.w) / 2 for a, b in zip(slots, slots[1:], strict=False)]
        half = min(gaps, default=0.0)
        xs = [slots[0].x - half]
        xs += [a.x + a.w + gap for a, gap in zip(slots, gaps, strict=False)]
        xs += [slots[-1].x + slots[-1].w + half]
        return xs, min(s.y for s in slots) - half, max(s.y + s.h for s in slots) + half


def available_layouts() -> list[str]:
    """Hardware versions that have a layout file."""
    return sorted(p.stem for p in LAYOUTS_DIR.glob("*.json"))


@lru_cache
def load_layout(hardware_version: str) -> DrawerLayout:
    """The layout for a hardware version; raises LayoutError if there is none or the file is broken."""
    if not isinstance(hardware_version, str) or not _VERSION_RE.match(hardware_version):
        raise LayoutError(f"invalid hardware version {hardware_version!r}")
    path = LAYOUTS_DIR / f"{hardware_version}.json"
    if not path.is_file():
        known = ", ".join(available_layouts())
        raise LayoutError(f"unknown hardware version {hardware_version!r} (known: {known})")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        layout = DrawerLayout(
            hardware_version=data["hardware_version"],
            width=int(data["width"]),
            height=int(data["height"]),
            aruco_dictionary=data["aruco_dictionary"],
            marker_size_mm=float(data["marker_size_mm"]),
            min_markers=int(data["min_markers"]),
            markers=tuple(
                Marker(id=int(m["id"]), x=float(m["x"]), y=float(m["y"]), size=float(m["size"]))
                for m in data["markers"]
            ),
            slots=tuple(
                SlotRect(
                    slot_number=int(s["slot_number"]),
                    x=int(s["x"]),
                    y=int(s["y"]),
                    w=int(s["w"]),
                    h=int(s["h"]),
                )
                for s in data["slots"]
            ),
            floor_max_gray=int(data["floor_max_gray"]),
            model_scale=float(data.get("model_scale", 1.0)),
            guard_markers=tuple(int(i) for i in data.get("guard_markers", [])),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise LayoutError(f"broken layout file {path.name}: {exc}") from exc
    _check(layout, path.name)
    return layout


def _check(layout: DrawerLayout, name: str) -> None:
    """Catch typos in a layout file early instead of mis-reading photos later."""
    problems = []
    if layout.hardware_version != Path(name).stem:
        problems.append("hardware_version does not match the file name")
    if not hasattr(cv2.aruco, layout.aruco_dictionary):
        problems.append(f"unknown ArUco dictionary {layout.aruco_dictionary}")
    ids = [*(m.id for m in layout.markers), *layout.guard_markers]
    if len(set(ids)) != len(ids):
        problems.append("duplicate marker ids")
    if not 0.1 <= layout.model_scale <= 1:
        problems.append("model_scale must be between 0.1 and 1")
    if layout.markers and not 3 <= layout.min_markers <= len(layout.markers):
        problems.append("min_markers must be at least 3 and at most the number of markers")
    if not layout.markers and layout.min_markers != 0:
        problems.append("min_markers must be 0 for a drawer without markers")
    numbers = [s.slot_number for s in layout.slots]
    if not numbers or sorted(numbers) != list(range(1, len(numbers) + 1)):
        problems.append("slot numbers must be 1..n")
    for rect in [
        *layout.slots,
        *(SlotRect(0, int(m.x), int(m.y), int(m.size), int(m.size)) for m in layout.markers),
    ]:
        inside = (
            rect.x >= 0
            and rect.y >= 0
            and rect.x + rect.w <= layout.width
            and rect.y + rect.h <= layout.height
        )
        if rect.w <= 0 or rect.h <= 0 or not inside:
            problems.append(f"rectangle {rect} is outside the canonical image")
    if problems:
        raise LayoutError(f"broken layout file {name}: " + "; ".join(problems))
