"""inspect_photo: the same reading as read_photo, plus where everything is in the photo.

Used by the app's "Camera test" page only. It never decides doses. Every position is an outline of 4 corners
in the ORIGINAL photo, as fractions of its width and height (0..1), so the app can draw it at any size.

read_photo refuses a photo in which it can't locate the slots. Here that photo is still inspected, so the
camera can be tried before the slot positions are marked (or the markers printed): the slots are then guessed
as equal columns across the whole photo and `aligned` is False.
"""

from dataclasses import dataclass, field

import cv2
import numpy as np

from computer_vision.runtime.align import find_guards, locate_drawer
from computer_vision.runtime.layouts import DrawerLayout, SlotRect, load_layout
from computer_vision.runtime.pipeline import decode_jpeg, find_slot_pockets, read_slot
from computer_vision.runtime.types import PocketCounter, SlotPositions, SlotReading

Outline = list[tuple[float, float]]


@dataclass(frozen=True)
class PocketBox:
    cls: str  # one of POCKET_CLASSES
    score: float
    outline: Outline


@dataclass(frozen=True)
class SlotBox:
    reading: SlotReading
    outline: Outline
    pockets: list[PocketBox]


@dataclass(frozen=True)
class PhotoInspection:
    model_version: str
    width: int  # of the photo in pixels; 0 when it could not be opened
    height: int
    aligned: bool
    markers_found: tuple[int, ...] = ()
    markers_total: int = 0
    slots: list[SlotBox] = field(default_factory=list)
    error: str | None = None


def inspect_photo(
    jpeg: bytes, hardware_version: str, counter: PocketCounter, positions: SlotPositions | None = None
) -> PhotoInspection:
    """What the camera saw and where. Never raises for a bad photo."""
    layout = load_layout(hardware_version)
    total = len(layout.markers)
    image, error = decode_jpeg(jpeg)
    if image is None:
        return PhotoInspection(counter.version, 0, 0, aligned=False, markers_total=total, error=error)

    height, width = image.shape[:2]
    alignment = locate_drawer(image, layout, positions)
    if alignment.image is not None:
        view, slots, guess = alignment.image, layout.slots, None
    else:
        view, slots, guess = _guess_slots(image, layout)

    boxes = []
    for slot in slots:
        to_photo = alignment.to_photo(slot.slot_number) if guess is None else guess
        pockets = [
            p
            for p in find_slot_pockets(view, slot, counter, layout.model_scale)
            if slot.contains(*_centre(p.box))
        ]
        boxes.append(
            SlotBox(
                reading=read_slot(view, slot, pockets, layout),
                outline=_outline((slot.x, slot.y, slot.x + slot.w, slot.y + slot.h), to_photo, width, height),
                pockets=[
                    PocketBox(p.cls, p.score, _outline(p.box, to_photo, width, height)) for p in pockets
                ],
            )
        )
    return PhotoInspection(
        model_version=counter.version,
        width=width,
        height=height,
        aligned=alignment.ok,
        markers_found=alignment.markers_found,
        markers_total=total,
        slots=boxes,
        error=alignment.error,
    )


def check_positions(
    jpeg: bytes, hardware_version: str, edges: list
) -> tuple[SlotPositions | None, str | None]:
    """The slot positions marked on this photo, with the guard markers it shows, ready to keep; or None and
    why they can't be used."""
    layout = load_layout(hardware_version)
    image, error = decode_jpeg(jpeg)
    if image is None:
        return None, error
    positions = SlotPositions.from_json({"edges": edges, "guards": find_guards(image, layout)})
    alignment = locate_drawer(image, layout, positions)
    return (positions, None) if alignment.ok else (None, alignment.error)


def _guess_slots(
    image: np.ndarray, layout: DrawerLayout
) -> tuple[np.ndarray, tuple[SlotRect, ...], np.ndarray]:
    """The photo at about drawer size, cut into equal columns, and the matrix back to photo pixels."""
    height, width = image.shape[:2]
    # Never upscale: a tall thin photo would otherwise be blown up to the layout's width and
    # cost gigabytes. Shrinking is what this is for.
    scale = min(1.0, layout.width / width)
    view = cv2.resize(
        image,
        (max(1, round(width * scale)), max(1, round(height * scale))),
        interpolation=cv2.INTER_AREA,
    )
    # From the view's own width, not the layout's: the view is only resized down to the
    # layout width, never up, so the two are not always the same.
    column = max(1, view.shape[1] // len(layout.slots))
    slots = tuple(
        SlotRect(slot.slot_number, index * column, 0, column, view.shape[0])
        for index, slot in enumerate(sorted(layout.slots, key=lambda item: item.x))
    )
    return view, slots, np.diag([width / view.shape[1], height / view.shape[0], 1.0])


def _centre(box: tuple[float, float, float, float]) -> tuple[float, float]:
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def _outline(
    box: tuple[float, float, float, float], to_photo: np.ndarray, width: int, height: int
) -> Outline:
    """Corners of `box` (top-left, top-right, bottom-right, bottom-left) as fractions of the photo."""
    x1, y1, x2, y2 = box
    corners = np.array([[[x1, y1]], [[x2, y1]], [[x2, y2]], [[x1, y2]]], dtype=np.float64)
    points = cv2.perspectiveTransform(corners, to_photo).reshape(-1, 2)
    return [(round(float(x) / width, 4), round(float(y) / height, 4)) for x, y in points]
