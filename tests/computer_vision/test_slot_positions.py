"""The printed drawer (drawer-v2): slots located by the positions the owner marked, not by markers."""

import json
import math

import cv2
import numpy as np
import pytest

from computer_vision.runtime import inspect_photo, read_photo
from computer_vision.runtime.align import align_by_positions, find_guards, locate_drawer
from computer_vision.runtime.counters.opencv_counter import OpenCvCounter
from computer_vision.runtime.layouts import load_layout
from computer_vision.runtime.pipeline import find_slot_pockets
from computer_vision.runtime.types import Pocket, SlotPositions
from computer_vision.tools.synthetic import EMPTY_SLOT, SlotSpec, make_drawer_photo

LAYOUT = load_layout("drawer-v2")
COUNTER = OpenCvCounter()
SPECS = [
    SlotSpec(pockets=4, full=3, columns=1),
    SlotSpec(pockets=8, full=5),
    EMPTY_SLOT,
    SlotSpec(pockets=6, full=6),
]
NOT_SET = "slot positions not set"
WRONG = "slot positions don't fit this drawer"


def photo(**kwargs):
    return make_drawer_photo(SPECS, seed=kwargs.pop("seed", 3), hardware_version="drawer-v2", **kwargs)


def counts(reading) -> list[tuple[int | None, int | None]]:
    return [(slot.pills_left, slot.pockets_used) for slot in reading.slots]


def test_layout_is_the_printed_drawer() -> None:
    """10 px per mm, against the measurements of drawer.STL."""
    assert (LAYOUT.width, LAYOUT.height, LAYOUT.markers) == (992, 595, ())
    assert [(s.x, s.w) for s in LAYOUT.slots] == [(20, 219), (264, 220), (509, 219), (753, 219)]
    assert {(s.y, s.h) for s in LAYOUT.slots} == {(20, 535)}
    lines, top, bottom = LAYOUT.wall_lines()
    assert len(lines) == 5 and lines == sorted(lines)
    for line, left, right in zip(lines[1:-1], LAYOUT.slots, LAYOUT.slots[1:], strict=False):
        assert left.x + left.w < line < right.x  # in the middle of a divider
    assert top < 20 and bottom > 555


@pytest.mark.parametrize("barrel", [0.0, 0.15, 0.3])
@pytest.mark.parametrize("seed", [3, 4, 5])
def test_counts_with_a_normal_and_a_wide_angle_lens(barrel: float, seed: int) -> None:
    taken = photo(seed=seed, barrel=barrel)
    reading = read_photo(taken.jpeg, "drawer-v2", COUNTER, taken.positions)
    assert reading.aligned and reading.error is None
    assert counts(reading) == [(s.pills_left, s.pockets_used) for s in taken.slots]


def test_camera_mounted_upside_down() -> None:
    """The marks say which side slot 1 is on, so the counts stay with their slots."""
    taken = photo()
    turned = cv2.imencode(".jpg", cv2.rotate(taken.image, cv2.ROTATE_180))[1].tobytes()
    edges = [tuple((1 - x, 1 - y) for x, y in edge) for edge in taken.slot_edges]
    assert counts(read_photo(turned, "drawer-v2", COUNTER, SlotPositions(tuple(edges)))) == [
        (s.pills_left, s.pockets_used) for s in taken.slots
    ]


def test_marks_a_little_off_still_count() -> None:
    """A finger is not exact: about 1 mm of error (1 % of the photo) on every mark."""
    taken = photo()
    rng = np.random.default_rng(1)
    edges = [
        tuple((x + rng.uniform(-0.01, 0.01), y + rng.uniform(-0.01, 0.01)) for x, y in e)
        for e in taken.slot_edges
    ]
    assert counts(read_photo(taken.jpeg, "drawer-v2", COUNTER, SlotPositions(tuple(edges)))) == [
        (s.pills_left, s.pockets_used) for s in taken.slots
    ]


def test_without_positions_the_photo_is_not_read_but_can_be_inspected() -> None:
    jpeg = photo().jpeg
    reading = read_photo(jpeg, "drawer-v2", COUNTER)
    assert (reading.aligned, reading.error, reading.slots) == (False, NOT_SET, [])
    seen = inspect_photo(jpeg, "drawer-v2", COUNTER)
    assert (seen.aligned, seen.error, seen.markers_total) == (False, NOT_SET, 0)
    assert len(seen.slots) == 4  # equal columns, as a first guess


def test_positions_that_make_no_sense_are_refused() -> None:
    taken = photo()
    good = list(taken.slot_edges)
    crossed = [good[1], good[0], *good[2:]]
    mirrored = [tuple(reversed(edge)) for edge in good]
    tiny = [((0.5 + i / 1000, 0.5), (0.5 + i / 1000, 0.51)) for i in range(5)]
    bent_in = [((0.1, 0.1), (0.1, 0.9)), ((0.3, 0.1), (0.12, 0.2)), *good[2:]]
    for edges in (good[:4], crossed, mirrored, tiny, bent_in):
        assert align_by_positions(taken.image, LAYOUT, SlotPositions(tuple(edges))).error == WRONG
        assert not read_photo(taken.jpeg, "drawer-v2", COUNTER, SlotPositions(tuple(edges))).aligned


def test_outlines_come_back_to_where_they_were_marked() -> None:
    taken = photo(barrel=0.2)
    seen = inspect_photo(taken.jpeg, "drawer-v2", COUNTER, taken.positions)
    assert seen.aligned
    for index, slot in enumerate(seen.slots):
        middle = np.mean(slot.outline, axis=0)
        marks = np.mean([*taken.slot_edges[index], *taken.slot_edges[index + 1]], axis=0)
        assert np.allclose(middle, marks, atol=0.01)
        assert len(slot.pockets) == taken.slots[index].pockets


def test_marks_win_over_markers() -> None:
    """A drawer with markers can be marked too, for example when a marker came off."""
    taken = make_drawer_photo(SPECS, seed=3, hide_markers=(0, 1))
    layout = load_layout("drawer-v1")
    assert not locate_drawer(taken.image, layout).ok
    assert locate_drawer(taken.image, layout, taken.positions).ok


@pytest.mark.parametrize("camera", [(49.6, 29.75, 80.0), (40.0, 35.0, 65.0), (60.0, 20.0, 100.0)])
def test_the_rim_separates_the_slots_at_every_height(camera: tuple[float, float, float]) -> None:
    """Why the marks are on the rim. Pinhole camera `camera` mm from the drawer's corner and above its rim,
    a pill at any depth in a slot: every pill the walls don't hide is seen inside its own slot's opening."""
    cx, cy, above = camera
    seen = 0
    for slot in LAYOUT.slots:
        for x in np.linspace(slot.x + 1, slot.x + slot.w - 1, 12) / 10:
            for y in np.linspace(slot.y + 1, slot.y + slot.h - 1, 8) / 10:
                for depth in (0.5, 10.0, 20.0, 28.0):
                    # where the line from the camera to the pill crosses the rim
                    share = above / (above + depth)
                    rim_x, rim_y = (cx + (x - cx) * share) * 10, (cy + (y - cy) * share) * 10
                    owners = [s.slot_number for s in LAYOUT.slots if s.contains(rim_x, rim_y)]
                    assert owners in ([slot.slot_number], []) or _hidden(x, cx, above, depth, slot)
                    seen += owners == [slot.slot_number]
    assert seen > 500


def _hidden(x: float, cx: float, above: float, depth: float, slot) -> bool:
    """The line to the pill crosses the rim outside the slot's opening, so a wall is in the way."""
    rim_x = cx + (x - cx) * above / (above + depth)
    return not slot.x / 10 <= rim_x <= (slot.x + slot.w) / 10


def test_sample_photos_carry_their_slot_positions(tmp_path) -> None:
    pytest.importorskip("pandas")  # training only
    from computer_vision.tools import synthetic
    from computer_vision.training import evaluate

    assert synthetic.main(["--out", str(tmp_path), "--count", "2", "--hardware-version", "drawer-v2"]) == 0
    stored = json.loads((tmp_path / "photo_000.json").read_text(encoding="utf-8"))["slot_positions"]["edges"]
    assert len(stored) == 5 and all(math.isfinite(v) for edge in stored for point in edge for v in point)
    truth = evaluate.load_truth(tmp_path, None)
    results = evaluate.evaluate(tmp_path, truth, "opencv", None, "drawer-v2", 0.8)
    assert results["aligned"].all()


# ---------------------------------------------------------------- guard markers


def with_guards(image: np.ndarray, at: tuple[int, int] = (905, 300), ids=(10, 11)) -> np.ndarray:
    """The photo with the two shelf markers in the free space on the right."""
    out = image.copy()
    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    for index, marker in enumerate(ids):
        x, y = at[0], at[1] + index * 90
        cv2.rectangle(out, (x - 11, y - 11), (x + 71, y + 71), (235,) * 3, -1)
        out[y : y + 60, x : x + 60] = cv2.cvtColor(
            cv2.aruco.generateImageMarker(dictionary, marker, 60), cv2.COLOR_GRAY2BGR
        )
    return out


def marked(taken, image: np.ndarray) -> SlotPositions:
    return SlotPositions(taken.slot_edges, tuple(find_guards(image, LAYOUT).items()))


def jpeg(image: np.ndarray) -> bytes:
    return cv2.imencode(".jpg", image)[1].tobytes()


def test_a_camera_that_moved_is_noticed_instead_of_miscounting() -> None:
    taken = photo(max_shift_px=0.0)
    image = with_guards(taken.image)
    positions = marked(taken, image)
    assert [marker for marker, _ in positions.guards] == [10, 11]
    assert read_photo(jpeg(image), "drawer-v2", COUNTER, positions).aligned

    nudged = cv2.warpAffine(image, np.float32([[1, 0, 3], [0, 1, 2]]), (1024, 768))
    assert read_photo(jpeg(nudged), "drawer-v2", COUNTER, positions).aligned  # well under 1 mm
    moved = cv2.warpAffine(image, np.float32([[1, 0, -25], [0, 1, 0]]), (1024, 768))
    reading = read_photo(jpeg(moved), "drawer-v2", COUNTER, positions)
    assert (reading.aligned, reading.error) == (False, "the camera moved: set the slot positions again")


@pytest.mark.parametrize("shift", [20, 60, 120, 170])
def test_a_big_move_that_hides_the_markers_is_refused_too(shift: int) -> None:
    """From about 60 px on, the markers are outside the photo. At 170 px every line lies one slot further."""
    taken = photo(max_shift_px=0.0)
    image = with_guards(taken.image)
    moved = cv2.warpAffine(image, np.float32([[1, 0, shift], [0, 1, 0]]), (1024, 768))
    reading = read_photo(jpeg(moved), "drawer-v2", COUNTER, marked(taken, image))
    assert not reading.aligned and "slot positions" in reading.error or "guard markers" in reading.error


def test_guard_markers_are_optional() -> None:
    taken = photo()
    assert find_guards(taken.image, LAYOUT) == {} == find_guards(taken.image, load_layout("drawer-v1"))
    positions = marked(taken, with_guards(taken.image))
    one_hidden = with_guards(taken.image, ids=(10,))
    assert align_by_positions(one_hidden, LAYOUT, positions).ok  # glare on one of the two: carry on
    assert align_by_positions(taken.image, LAYOUT, positions).error == "guard markers not visible"
    assert align_by_positions(with_guards(taken.image), LAYOUT, taken.positions).ok  # glued on later


def test_positions_survive_the_database() -> None:
    taken = photo()
    positions = marked(taken, with_guards(taken.image))
    assert SlotPositions.from_json(json.loads(json.dumps(positions.to_json()))) == positions
    assert SlotPositions.from_json(None) is None


def test_marker_sheet_for_the_shelf() -> None:
    from computer_vision.tools.make_markers import marker_sheet

    page = marker_sheet(LAYOUT, dpi=300)
    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    corners, ids, _ = cv2.aruco.ArucoDetector(dictionary).detectMarkers(page)
    assert sorted(ids.flatten().tolist()) == [10, 11]
    side = np.linalg.norm(corners[0][0][0] - corners[0][0][1])
    assert side == pytest.approx(7.5 / 25.4 * 300, abs=2)


# ---------------------------------------------------------------- the size a trained model sees


class Recorder:
    """A counter that keeps the crop it was given and reports one pocket in the middle of it."""

    version = "recorder"

    def __init__(self, trained: bool) -> None:
        self.is_trained_model = trained
        self.crops: list[np.ndarray] = []

    def find_pockets(self, crop: np.ndarray) -> list[Pocket]:
        self.crops.append(crop)
        height, width = crop.shape[:2]
        middle = (width / 2 - 10, height / 2 - 10, width / 2 + 10, height / 2 + 10)
        return [Pocket("full_front", 0.9, middle), Pocket("full_front", 0.9, (-50, 0, width + 50, height))]


def test_a_trained_model_sees_the_slot_at_half_size() -> None:
    image = np.full((LAYOUT.height, LAYOUT.width, 3), 200, dtype=np.uint8)
    slot = LAYOUT.slots[1]
    model, baseline = Recorder(trained=True), Recorder(trained=False)
    middle, wide = find_slot_pockets(image, slot, model, LAYOUT.model_scale)
    crop = model.crops[0]
    assert crop.shape == (slot.h, slot.w, 3)
    assert tuple(crop[0, 0]) == (114, 114, 114) and tuple(crop[slot.h // 2, slot.w // 2]) == (200, 200, 200)
    assert np.mean(crop == 200) == pytest.approx(0.25, abs=0.01)
    # 20 px in the small picture are 40 px in the drawer, still around the middle of the slot
    x1, y1, x2, y2 = middle.box
    assert (x2 - x1, y2 - y1) == (40, 40)
    assert (x1 + x2) / 2 == pytest.approx(slot.x + slot.w / 2, abs=1)
    assert wide.box == (slot.x, slot.y, slot.x + slot.w, slot.y + slot.h)  # kept inside the slot

    find_slot_pockets(image, slot, baseline, LAYOUT.model_scale)
    assert np.all(baseline.crops[0] == 200)  # the OpenCV baseline measures pixels: never resized
    assert load_layout("drawer-v1").model_scale == 1
