import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from computer_vision.runtime.counters.opencv_counter import OpenCvCounter, _shape_score
from computer_vision.runtime.layouts import load_layout
from computer_vision.tools import make_markers, synthetic
from computer_vision.tools.synthetic import EMPTY_SLOT, SlotSpec, make_drawer_photo, random_slots

LAYOUT = load_layout("drawer-v1")


# ---------------------------------------------------------------- synthetic photos


def test_synthetic_photo_is_a_1024x768_jpeg_with_truth() -> None:
    specs = [
        SlotSpec(10, 3),
        SlotSpec(12, 12, side="back"),
        SlotSpec(5, 0, columns=1, pill="capsule"),
        EMPTY_SLOT,
    ]
    photo = make_drawer_photo(specs, seed=1)
    assert photo.jpeg[:3] == b"\xff\xd8\xff"
    assert cv2.imdecode(np.frombuffer(photo.jpeg, np.uint8), cv2.IMREAD_COLOR).shape == (768, 1024, 3)
    assert photo.image.shape == (768, 1024, 3)
    assert photo.canonical.shape == (640, 1000, 3)
    truth = [(s.slot_number, s.pockets, s.pills_left, s.pockets_used, s.side) for s in photo.slots]
    assert truth == [
        (1, 10, 3, 7, "front"),
        (2, 12, 12, 0, "back"),
        (3, 5, 0, 5, "front"),
        (4, 0, 0, 0, "none"),
    ]
    classes = [cls for cls, _ in photo.slots[0].boxes]
    assert classes.count("full_front") == 3 and classes.count("empty_front") == 7
    assert {cls for cls, _ in photo.slots[1].boxes} == {"full_back"}
    for slot, rect in zip(photo.slots, LAYOUT.slots, strict=True):
        for _, (x1, y1, x2, y2) in slot.boxes:
            assert rect.contains((x1 + x2) / 2, (y1 + y2) / 2)


def test_same_seed_same_photo() -> None:
    assert make_drawer_photo(seed=5).jpeg == make_drawer_photo(seed=5).jpeg
    assert make_drawer_photo(seed=5).jpeg != make_drawer_photo(seed=6).jpeg


def test_random_slots_are_plausible() -> None:
    specs = random_slots(np.random.default_rng(0), count=200)
    assert any(s == EMPTY_SLOT for s in specs)
    assert {s.side for s in specs} == {"front", "back"}
    assert all(0 <= s.full <= s.pockets for s in specs)
    assert {s.side for s in random_slots(np.random.default_rng(0), count=50, back_share=0.0)} == {"front"}


@pytest.mark.parametrize("kwargs", [{"pockets": 3, "full": 4}, {"pockets": 50, "full": 1}, {"columns": 4}])
def test_slot_spec_validation(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        SlotSpec(**kwargs)


def test_wrong_number_of_slots() -> None:
    with pytest.raises(ValueError, match="has 4 slots"):
        make_drawer_photo([EMPTY_SLOT] * 3)


def test_synthetic_cli_writes_photos_and_truth(tmp_path: Path) -> None:
    assert synthetic.main(["--out", str(tmp_path / "out"), "--count", "2", "--seed", "3"]) == 0
    files = sorted(p.name for p in (tmp_path / "out").iterdir())
    assert files == ["photo_000.jpg", "photo_000.json", "photo_001.jpg", "photo_001.json"]
    truth = json.loads((tmp_path / "out" / "photo_001.json").read_text(encoding="utf-8"))
    assert [s["slot_number"] for s in truth["slots"]] == [1, 2, 3, 4]
    assert set(truth["slots"][0]) == {"slot_number", "pockets", "pills_left", "pockets_used", "side"}


# ---------------------------------------------------------------- marker sheet


def test_marker_sheet_has_all_markers_at_the_right_size() -> None:
    page = make_markers.marker_sheet(LAYOUT, dpi=150)
    assert page.shape == (round(297 / 25.4 * 150), round(210 / 25.4 * 150))
    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    corners, ids, _ = cv2.aruco.ArucoDetector(dictionary).detectMarkers(page)
    assert sorted(ids.flatten().tolist()) == [0, 1, 2, 3]
    side_px = np.linalg.norm(corners[0][0][0] - corners[0][0][1])
    assert side_px == pytest.approx(LAYOUT.marker_size_mm / 25.4 * 150, abs=2)


def test_marker_png_carries_its_dpi(tmp_path: Path) -> None:
    out = tmp_path / "markers.png"
    assert make_markers.main(["--out", str(out), "--dpi", "100"]) == 0
    data = out.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert data[33 + 4 : 33 + 8] == b"pHYs"
    assert cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_GRAYSCALE) is not None


def test_corner_names() -> None:
    names = make_markers._corner_names(LAYOUT)
    assert names == {
        0: "top-left corner",
        1: "top-right corner",
        2: "bottom-right corner",
        3: "bottom-left corner",
    }


# ---------------------------------------------------------------- OpenCV baseline details


def test_baseline_on_a_black_image_finds_nothing() -> None:
    assert OpenCvCounter().find_pockets(np.zeros((100, 100, 3), dtype=np.uint8)) == []


def test_baseline_accepts_grayscale_and_ignores_faint_holes() -> None:
    image = np.full((300, 300), 20, dtype=np.uint8)
    cv2.rectangle(image, (50, 50), (250, 250), 135, -1)
    cv2.circle(image, (150, 150), 25, 88, -1)  # darker than the strip, but not a hole to the floor
    assert OpenCvCounter().find_pockets(image) == []


def test_shape_score_rejects_specks_slivers_and_ragged_blobs() -> None:
    def contour_of(draw) -> np.ndarray:
        canvas = np.zeros((200, 200), dtype=np.uint8)
        draw(canvas)
        found, _ = cv2.findContours(canvas, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        return found[0]

    assert _shape_score(contour_of(lambda c: cv2.circle(c, (100, 100), 25, 255, -1))) > 0.9
    assert _shape_score(contour_of(lambda c: cv2.circle(c, (100, 100), 5, 255, -1))) is None  # speck
    assert (
        _shape_score(contour_of(lambda c: cv2.rectangle(c, (20, 90), (180, 110), 255, -1))) is None
    )  # sliver
    ring = contour_of(lambda c: cv2.ellipse(c, (100, 100), (60, 60), 0, 0, 270, 255, 12))
    assert _shape_score(ring) is None  # a C shape is not a pocket
