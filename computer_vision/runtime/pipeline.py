"""read_photo and get_counter: the two functions the backend worker calls.

read_photo(jpeg, hardware_version, counter, positions):
1. load the drawer layout for the bottle's hardware version (unknown version -> LayoutError);
2. decode the JPEG (bad bytes -> aligned=False, "not a JPEG" / "decode failed");
3. find the slots and warp the photo to the canonical layout (align.py): with the slot positions the owner
   marked, or else the ArUco markers (nothing marked, or too few markers -> aligned=False);
4. run the counter on each slot's crop separately and keep the pockets whose box centre lies in that slot.
   Per slot, not once on the whole drawer: a model enlarges its input to 640 px, so a slot crop shows pills
   about 3x bigger than the whole drawer would, which is close to the size it was trained on (counting
   real strip photos at drawer size: 15% exact on the whole drawer vs 55% per slot with the first model);
5. summarise each slot: pills_left = full_front + full_back, pockets_used = empty_front + empty_back, so
   turning a strip over never changes pills_left.

The backend decides what "unreadable" means with its own threshold (camera_confidence_min): here
pills_left is None only when the slot is physically unreadable (black or blown-out crop).
"""

import struct
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

import cv2
import numpy as np

from computer_vision.runtime.align import locate_drawer
from computer_vision.runtime.layouts import DrawerLayout, SlotRect, load_layout
from computer_vision.runtime.types import (
    PhotoReading,
    Pocket,
    PocketCounter,
    SlotPositions,
    SlotReading,
    StripSide,
)

SIDE_MAJORITY = 0.8  # share of pockets that must agree for strip_side "front" / "back"
LOW_SCORE = 0.5  # pockets below this score make the slot less certain
LOW_SCORE_FACTOR = 0.9  # confidence is multiplied by this once per low-score pocket
MIXED_FACTOR = 0.7  # extra penalty when the pockets disagree about the side
# Counts of strips lying foil up aren't reliable yet: model pockets-yolo11n-mixed-2026-12-05 counts unseen
# bubbles-up strips 75% exact but foil-up ones 13% (mostly too low, which would look like a pill was taken).
# It tells the foil side apart on most strips, so the slot is flagged. Capping the confidence below
# CAMERA_CONFIDENCE_MIN means a foil-up count never decides a dose by itself: the backend asks the patient to
# confirm or to turn the strip bubbles up. Raise this once a model counts foil-up strips about as well.
FOIL_SIDE_MAX_CONFIDENCE = 0.5
EMPTY_SLOT_CONFIDENCE = 0.95  # no pockets and nothing lying in the slot
CLUTTERED_SLOT_CONFIDENCE = 0.3  # no pockets found but something is lying in the slot
CLUTTER_SHARE = 0.08  # share of bright pixels above which a slot without pockets isn't empty
# Dark foil in dim light has few bright pixels, so a slot without pockets also isn't empty when more than
# DEVIATION_SHARE of its pixels differ from the slot's median gray by more than FLOOR_DEVIATION (light-
# independent). Calibrated on 480 aligned slots, normal and harsh light: real strips 11% or more, the empty
# floor 0%. Check it on real drawer photos.
FLOOR_DEVIATION = 25
DEVIATION_SHARE = 0.05
SLOT_INNER_MARGIN = 6  # px left out at the slot edge for that check (a divider may show after alignment)
FRAME_GRAY = 114  # around a crop shown smaller: the gray the model's training images were padded with
UNREADABLE_SHARE = 0.3  # share of black (outside the photo, covered lens) or blown-out pixels
JPEG_MAGIC = b"\xff\xd8\xff"

_counters: dict[tuple[str, Path | None], PocketCounter] = {}
_counters_lock = threading.Lock()


def get_counter(name: Literal["opencv", "onnx"], model_path: Path | None = None) -> PocketCounter:
    """The counter for VISION_COUNTER / VISION_MODEL_PATH, built once and reused (models are slow to load).

    Raises ValueError for an unknown name or a missing model path, FileNotFoundError if the model file
    doesn't exist.
    """
    if name == "opencv":
        key: tuple[str, Path | None] = ("opencv", None)
    elif name == "onnx":
        if model_path is None:
            raise ValueError("the onnx counter needs a model path (set VISION_MODEL_PATH)")
        path = Path(model_path).resolve()
        if not path.is_file():
            raise FileNotFoundError(f"ONNX model not found: {path}")
        key = ("onnx", path)
    else:
        raise ValueError(f"unknown counter {name!r} (use 'opencv' or 'onnx')")

    with _counters_lock:
        if key not in _counters:
            if name == "opencv":
                from computer_vision.runtime.counters.opencv_counter import OpenCvCounter

                _counters[key] = OpenCvCounter()
            else:
                from computer_vision.runtime.counters.onnx_counter import OnnxCounter

                _counters[key] = OnnxCounter(key[1])
        return _counters[key]


def read_photo(
    jpeg: bytes, hardware_version: str, counter: PocketCounter, positions: SlotPositions | None = None
) -> PhotoReading:
    """Count the pills in every slot of one drawer photo. Never raises for a bad photo."""
    layout = load_layout(hardware_version)
    version = counter.version
    image, error = decode_jpeg(jpeg)
    if image is None:
        return PhotoReading(model_version=version, aligned=False, error=error)

    alignment = locate_drawer(image, layout, positions)
    if alignment.image is None:
        return PhotoReading(model_version=version, aligned=False, error=alignment.error)

    slots = [
        read_slot(
            alignment.image,
            slot,
            find_slot_pockets(alignment.image, slot, counter, layout.model_scale),
            layout,
        )
        for slot in layout.slots
    ]
    return PhotoReading(model_version=version, aligned=True, slots=slots)


def find_slot_pockets(
    aligned: np.ndarray, slot: SlotRect, counter: PocketCounter, model_scale: float = 1.0
) -> list[Pocket]:
    """Pockets found in one slot's crop, with their boxes moved back to whole-drawer coordinates.

    model_scale < 1: a trained model gets the crop smaller, in the middle of a gray frame of the same size, so
    its pills are as big as in the photos it learned from. The OpenCV baseline measures pixels and always gets
    the crop as it is.
    """
    crop = aligned[slot.y : slot.y + slot.h, slot.x : slot.x + slot.w]
    scale = model_scale if getattr(counter, "is_trained_model", False) else 1.0
    left = top = 0
    if scale < 1:
        small = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        left, top = (slot.w - small.shape[1]) // 2, (slot.h - small.shape[0]) // 2
        crop = np.full_like(crop, FRAME_GRAY)
        crop[top : top + small.shape[0], left : left + small.shape[1]] = small

    def back(x: float, y: float) -> tuple[float, float]:
        return (
            slot.x + min(max((x - left) / scale, 0.0), float(slot.w)),
            slot.y + min(max((y - top) / scale, 0.0), float(slot.h)),
        )

    return [
        Pocket(p.cls, p.score, (*back(p.box[0], p.box[1]), *back(p.box[2], p.box[3])))
        for p in counter.find_pockets(crop)
    ]


# A bottle photo is a few megapixels. A small JPEG can still decode to an enormous image (a
# 10 x 65535 strip costs little to send), so cap the decoded size: without it one odd photo can
# take the whole process down with it. The size is read from the header, before decoding.
MAX_PIXELS = 40_000_000

FRAME_MARKERS = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}  # SOF0-15; the others are tables
MARKERS_WITHOUT_LENGTH = frozenset({0x00, 0x01, *range(0xD0, 0xD8)})


def decode_jpeg(jpeg: bytes) -> tuple[np.ndarray | None, str | None]:
    """BGR image, or None and the reason."""
    if not isinstance(jpeg, bytes | bytearray | memoryview) or bytes(jpeg[:3]) != JPEG_MAGIC:
        return None, "not a JPEG"
    size = jpeg_size(bytes(jpeg))
    if size is None:
        return None, "decode failed"
    if size[0] * size[1] > MAX_PIXELS:
        return None, "photo too large"
    image = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None or image.size == 0:
        return None, "decode failed"
    return image, None


def jpeg_size(jpeg: bytes) -> tuple[int, int] | None:
    """(width, height) from the JPEG's frame header without decoding it; None if there is no such header.

    Walks the segments the way the decoder does, so a thumbnail inside the metadata is not mistaken for
    the photo.
    """
    at = 2  # after the start-of-image marker
    while True:
        at = jpeg.find(b"\xff", at)
        if at < 0:
            return None
        while jpeg[at : at + 1] == b"\xff":  # a marker may be padded with extra 0xFF bytes
            at += 1
        if at + 3 > len(jpeg):
            return None
        marker = jpeg[at]
        at += 1
        if marker in MARKERS_WITHOUT_LENGTH:
            continue
        if marker in FRAME_MARKERS:
            if at + 7 > len(jpeg):
                return None
            height, width = struct.unpack(">HH", jpeg[at + 3 : at + 7])
            return width, height
        if marker in (0xD9, 0xDA):  # end of image, or pixel data before any frame header
            return None
        at += struct.unpack(">H", jpeg[at : at + 2])[0]


def read_slot(
    aligned: np.ndarray, slot: SlotRect, pockets: Sequence[Pocket], layout: DrawerLayout
) -> SlotReading:
    """The reading for one slot from the pockets found in the whole aligned image."""
    crop = aligned[slot.y : slot.y + slot.h, slot.x : slot.x + slot.w]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    black, blown = float(np.mean(gray <= 3)), float(np.mean(gray >= 252))
    if black > UNREADABLE_SHARE or blown > UNREADABLE_SHARE:
        return SlotReading(slot.slot_number, None, None, "none", 0.0)

    mine = [p for p in pockets if slot.contains((p.box[0] + p.box[2]) / 2, (p.box[1] + p.box[3]) / 2)]
    if not mine:
        cluttered = float(np.mean(gray > layout.floor_max_gray)) > CLUTTER_SHARE or floor_disturbed(gray)
        confidence = CLUTTERED_SLOT_CONFIDENCE if cluttered else EMPTY_SLOT_CONFIDENCE
        return SlotReading(slot.slot_number, 0, 0, "none", confidence)
    return summarise(slot.slot_number, mine)


def floor_disturbed(gray: np.ndarray) -> bool:
    """Something lies in the slot: enough pixels stand out from the slot's own median gray (any light)."""
    m = SLOT_INNER_MARGIN
    inner = gray[m:-m, m:-m] if min(gray.shape) > 4 * m else gray
    deviation = np.abs(inner.astype(np.int16) - int(np.median(inner)))
    return float(np.mean(deviation > FLOOR_DEVIATION)) > DEVIATION_SHARE


def summarise(slot_number: int, pockets: Sequence[Pocket]) -> SlotReading:
    """Counts, strip side and confidence for the pockets of one slot (at least one pocket)."""
    full = sum(p.cls.startswith("full_") for p in pockets)
    front = sum(p.cls.endswith("_front") for p in pockets)
    back = len(pockets) - front
    side, agreement = strip_side(front, back)

    confidence = sum(p.score for p in pockets) / len(pockets)
    confidence *= LOW_SCORE_FACTOR ** sum(p.score < LOW_SCORE for p in pockets)
    confidence *= agreement
    if side == "mixed":
        confidence *= MIXED_FACTOR
    if side in ("back", "mixed"):
        confidence = min(confidence, FOIL_SIDE_MAX_CONFIDENCE)
    return SlotReading(
        slot_number=slot_number,
        pills_left=full,
        pockets_used=len(pockets) - full,
        strip_side=side,
        confidence=round(min(1.0, max(0.0, confidence)), 3),
    )


def strip_side(front: int, back: int) -> tuple[StripSide, float]:
    """Which side of the strip faces the camera, and the share of pockets that agree with the majority."""
    total = front + back
    if total == 0:
        return "none", 1.0
    agreement = max(front, back) / total
    if front / total >= SIDE_MAJORITY:
        return "front", agreement
    if back / total >= SIDE_MAJORITY:
        return "back", agreement
    return "mixed", agreement
