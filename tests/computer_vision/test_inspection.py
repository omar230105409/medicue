"""inspect_photo: the boxes the app's Camera test page draws."""

import cv2
import numpy as np

from computer_vision.runtime import inspect_photo, read_photo
from computer_vision.runtime.counters.opencv_counter import OpenCvCounter
from computer_vision.runtime.layouts import load_layout
from computer_vision.tools.synthetic import EMPTY_SLOT, SlotSpec, make_drawer_photo

LAYOUT = load_layout("drawer-v1")
COUNTER = OpenCvCounter()
SPECS = [SlotSpec(10, 8), SlotSpec(10, 10), EMPTY_SLOT, SlotSpec(10, 3)]


def centre(outline):
    return np.mean(np.array(outline), axis=0)


def inside(point, outline) -> bool:
    return cv2.pointPolygonTest(np.array(outline, dtype=np.float32), tuple(map(float, point)), False) >= 0


def test_same_counts_as_read_photo_with_a_box_for_every_pocket() -> None:
    jpeg = make_drawer_photo(SPECS, seed=11).jpeg
    seen = inspect_photo(jpeg, "drawer-v1", COUNTER)
    assert seen.aligned and seen.error is None
    assert (len(seen.markers_found), seen.markers_total) == (4, 4)
    assert [slot.reading for slot in seen.slots] == read_photo(jpeg, "drawer-v1", COUNTER).slots
    for slot, spec in zip(seen.slots, SPECS, strict=True):
        full = [p for p in slot.pockets if p.cls.startswith("full_")]
        assert (len(full), len(slot.pockets)) == (slot.reading.pills_left, spec.pockets)
        assert all(inside(centre(p.outline), slot.outline) for p in slot.pockets)


def test_outlines_are_in_the_original_photo() -> None:
    """Warping the slot outline with the photo's own markers lands on the drawer layout again."""
    from computer_vision.runtime.align import align_drawer
    from computer_vision.runtime.pipeline import decode_jpeg

    jpeg = make_drawer_photo(SPECS, seed=12).jpeg
    seen = inspect_photo(jpeg, "drawer-v1", COUNTER)
    homography = align_drawer(decode_jpeg(jpeg)[0], LAYOUT).homography
    for slot, rect in zip(seen.slots, LAYOUT.slots, strict=True):
        pixels = np.array(slot.outline) * (seen.width, seen.height)
        x1, y1 = cv2.perspectiveTransform(pixels.reshape(-1, 1, 2), homography)[0][0]
        assert abs(x1 - rect.x) < 1 and abs(y1 - rect.y) < 1


def test_without_markers_the_slots_are_guessed_as_equal_columns() -> None:
    _, encoded = cv2.imencode(".jpg", np.full((768, 1024, 3), 40, np.uint8))
    seen = inspect_photo(encoded.tobytes(), "drawer-v1", COUNTER)
    assert not seen.aligned and seen.error == "no alignment markers found"
    assert [slot.reading.slot_number for slot in seen.slots] == [1, 2, 3, 4]
    assert seen.slots[0].outline == [(0.0, 0.0), (0.25, 0.0), (0.25, 1.0), (0.0, 1.0)]
    assert seen.slots[3].outline[1] == (1.0, 0.0)


def test_not_a_photo() -> None:
    seen = inspect_photo(b"hello", "drawer-v1", COUNTER)
    assert (seen.aligned, seen.width, seen.slots, seen.error) == (False, 0, [], "not a JPEG")
