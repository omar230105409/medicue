import cv2
import numpy as np
import pytest

from computer_vision.runtime import align
from computer_vision.runtime.align import align_drawer, detect_markers
from computer_vision.runtime.layouts import load_layout
from computer_vision.tools.synthetic import SlotSpec, make_drawer_photo

LAYOUT = load_layout("drawer-v1")
SLOTS = [SlotSpec(10, 4)] * 4


def decode(jpeg: bytes) -> np.ndarray:
    return cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)


def paste_marker(image: np.ndarray, marker_id: int, x: int, y: int, size: int = 56) -> None:
    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    pad = size // 4
    image[y - pad : y + size + pad, x - pad : x + size + pad] = 245
    image[y : y + size, x : x + size] = cv2.cvtColor(
        cv2.aruco.generateImageMarker(dictionary, marker_id, size), cv2.COLOR_GRAY2BGR
    )


def test_aligns_a_shifted_rotated_photo_back_to_the_layout() -> None:
    photo = make_drawer_photo(SLOTS, seed=1, brightness=1.0)
    result = align_drawer(decode(photo.jpeg), LAYOUT)
    assert result.ok and result.error is None
    assert result.markers_found == (0, 1, 2, 3)
    assert result.image.shape == (LAYOUT.height, LAYOUT.width, 3)
    # every marker of the warped image sits where the layout says (within a couple of pixels)
    found = detect_markers(result.image, LAYOUT)
    for marker_id, corners in found.items():
        expected = np.array(LAYOUT.marker(marker_id).corners())
        assert np.abs(corners - expected).max() < 3


def test_three_markers_are_enough() -> None:
    photo = make_drawer_photo(SLOTS, seed=2, hide_markers=[2])
    result = align_drawer(decode(photo.jpeg), LAYOUT)
    assert result.ok
    assert result.markers_found == (0, 1, 3)


def test_two_markers_are_not_enough() -> None:
    photo = make_drawer_photo(SLOTS, seed=3, hide_markers=[0, 2])
    result = align_drawer(decode(photo.jpeg), LAYOUT)
    assert not result.ok
    assert result.error == "only 2 of 4 alignment markers found (need 3)"
    assert result.markers_found == (1, 3)


def test_no_markers() -> None:
    photo = make_drawer_photo(SLOTS, seed=4, hide_markers=[0, 1, 2, 3])
    result = align_drawer(decode(photo.jpeg), LAYOUT)
    assert (result.ok, result.error, result.markers_found) == (False, "no alignment markers found", ())


def test_a_moved_marker_means_the_photo_does_not_fit_the_layout() -> None:
    photo = make_drawer_photo(SLOTS, seed=5, move_markers={1: (0, 80)})
    result = align_drawer(decode(photo.jpeg), LAYOUT)
    assert not result.ok
    assert result.error.startswith("alignment markers don't fit the drawer layout (off by")


def test_duplicate_and_foreign_marker_ids_are_ignored() -> None:
    image = make_drawer_photo(SLOTS, seed=6).canonical.copy()
    paste_marker(image, 0, 400, 280)  # a second marker 0 makes id 0 ambiguous
    paste_marker(image, 7, 600, 280)  # not part of the layout
    found = detect_markers(image, LAYOUT)
    assert sorted(found) == [1, 2, 3]
    assert align_drawer(image, LAYOUT).ok


def test_grayscale_input_is_accepted() -> None:
    gray = cv2.cvtColor(make_drawer_photo(SLOTS, seed=7).canonical, cv2.COLOR_BGR2GRAY)
    assert sorted(detect_markers(gray, LAYOUT)) == [0, 1, 2, 3]


def test_degenerate_homography(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(align.cv2, "findHomography", lambda *args: (None, None))
    result = align_drawer(make_drawer_photo(SLOTS, seed=8).canonical, LAYOUT)
    assert result.error == "alignment markers don't fit the drawer layout"
