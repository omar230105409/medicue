"""The contract between the computer-vision code and the backend.

The backend worker (app/services/camera_service.py) only uses what is defined here and in
computer_vision/runtime/__init__.py: it hands over the JPEG bytes of one drawer photo plus the bottle's
hardware version, and gets back one SlotReading per slot. Everything else in computer_vision/ (layouts,
alignment, counters, training) can change without touching the backend.
"""

from dataclasses import dataclass, field
from typing import Literal, Protocol

import numpy as np

StripSide = Literal["front", "back", "mixed", "none"]

# The 4 kinds of blister pocket the detector knows (docs/CAMERA_VISION_PLAN.md, "upside-down strips").
POCKET_CLASSES: tuple[str, ...] = ("full_front", "empty_front", "full_back", "empty_back")


@dataclass(frozen=True)
class Pocket:
    """One blister pocket found in a slot crop. Box is (x1, y1, x2, y2) in crop pixels."""

    cls: str  # one of POCKET_CLASSES
    score: float  # 0..1
    box: tuple[float, float, float, float]


@dataclass(frozen=True)
class SlotReading:
    """What the camera saw in one slot.

    pills_left / pockets_used are None when the slot couldn't be read (confidence too low to count).
    strip_side: "none" means no strip was found in the slot (an empty slot reads pills_left=0).
    """

    slot_number: int
    pills_left: int | None
    pockets_used: int | None
    strip_side: StripSide
    confidence: float  # 0..1


@dataclass(frozen=True)
class PhotoReading:
    """The result for a whole drawer photo. If aligned is False the slots couldn't be located (drawer not
    fully shut, lens covered, wrong layout) and slots is empty; error says why."""

    model_version: str
    aligned: bool
    slots: list[SlotReading] = field(default_factory=list)
    error: str | None = None


Point = tuple[float, float]  # x, y as fractions (0..1) of the photo's width and height


@dataclass(frozen=True)
class SlotPositions:
    """Where the slots of one bottle are in its photos, marked once by its owner on a test photo (align.py).

    edges: per wall between the slots, from slot 1 to the last slot, the (top, bottom) end of its rim. A
    drawer with n slots has n + 1 of them.
    guards: the guard markers that photo showed, id -> 4 corners. They are glued to the bottle's body next to
    the drawer: when a later photo shows one somewhere else, the camera has moved and the edges are wrong.
    """

    edges: tuple[tuple[Point, Point], ...]
    guards: tuple[tuple[int, tuple[Point, ...]], ...] = ()

    def to_json(self) -> dict:
        return {"edges": self.edges, "guards": {str(marker): corners for marker, corners in self.guards}}

    @classmethod
    def from_json(cls, data: dict | None) -> "SlotPositions | None":
        if not data:
            return None
        return cls(
            edges=tuple((tuple(top), tuple(bottom)) for top, bottom in data["edges"]),
            guards=tuple(
                (int(marker), tuple(tuple(point) for point in corners))
                for marker, corners in sorted(data.get("guards", {}).items())
            ),
        )


class PocketCounter(Protocol):
    """Finds pockets in one slot crop (BGR uint8 image). Implemented by the OpenCV baseline and the ONNX
    detector in computer_vision/runtime/counters/."""

    version: str

    def find_pockets(self, crop: np.ndarray) -> list[Pocket]: ...
