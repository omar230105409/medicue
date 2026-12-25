from pathlib import Path

import cv2
import numpy as np
import pytest

import computer_vision.runtime as runtime
from computer_vision.runtime import pipeline
from computer_vision.runtime.counters import onnx_counter
from computer_vision.runtime.counters.opencv_counter import OpenCvCounter
from computer_vision.runtime.layouts import LayoutError, SlotRect, load_layout
from computer_vision.runtime.pipeline import get_counter, read_photo, read_slot, strip_side, summarise
from computer_vision.runtime.types import PhotoReading, Pocket
from computer_vision.tools.synthetic import EMPTY_SLOT, SlotSpec, make_drawer_photo, random_slots

LAYOUT = load_layout("drawer-v1")
COUNTER = OpenCvCounter()


def pocket(cls: str, score: float = 0.95, box: tuple[float, float, float, float] = (0, 0, 10, 10)) -> Pocket:
    return Pocket(cls=cls, score=score, box=box)


# ---------------------------------------------------------------- decoding


def small_jpeg(width: int = 48, height: int = 32, *options: int) -> bytes:
    return cv2.imencode(".jpg", np.full((height, width, 3), 128, np.uint8), list(options))[1].tobytes()


def test_huge_photo_is_refused_before_it_is_decoded(monkeypatch) -> None:
    jpeg = bytearray(small_jpeg())
    frame = jpeg.index(b"\xff\xc0")
    jpeg[frame + 5 : frame + 9] = b"\xfd\xe8\xfd\xe8"  # claims 65000 x 65000 in under 1 KB
    monkeypatch.setattr(pipeline.cv2, "imdecode", lambda *_: pytest.fail("the photo was decoded"))
    assert pipeline.decode_jpeg(bytes(jpeg)) == (None, "photo too large")


@pytest.mark.parametrize("options", [(), (cv2.IMWRITE_JPEG_PROGRESSIVE, 1)])
def test_jpeg_size_matches_the_decoder(options: tuple[int, ...]) -> None:
    jpeg = small_jpeg(48, 32, *options)
    assert pipeline.jpeg_size(jpeg) == (48, 32)
    image, error = pipeline.decode_jpeg(jpeg)
    assert error is None and image.shape == (32, 48, 3)


def test_jpeg_size_skips_thumbnails_and_padding() -> None:
    jpeg, thumbnail = small_jpeg(), small_jpeg(8, 8)
    metadata = b"\xff\xe1" + (len(thumbnail) + 2).to_bytes(2, "big") + thumbnail
    padded = jpeg[:2] + metadata + b"\xff\x01" + b"\xff\xff" + jpeg[2:]
    assert pipeline.jpeg_size(padded) == (48, 32)


@pytest.mark.parametrize(
    "data",
    [
        b"\xff\xd8\xff",
        b"\xff\xd8\xff\xe0\x00",
        b"\xff\xd8\xff\xc0\x00\x11\x08",  # cut inside the frame header
        b"\xff\xd8\xff\xe0\x00\x02 no more markers",
        b"\xff\xd8\xff\xda\x00\x02",  # pixel data first
    ],
)
def test_jpeg_without_a_frame_header_does_not_decode(data: bytes) -> None:
    assert pipeline.decode_jpeg(data) == (None, "decode failed")


def test_jpeg_with_a_header_but_no_pixels_does_not_decode() -> None:
    jpeg = small_jpeg()
    assert pipeline.decode_jpeg(jpeg[: jpeg.index(b"\xff\xc0") + 19]) == (None, "decode failed")


# ---------------------------------------------------------------- read_photo on synthetic photos


@pytest.mark.parametrize("seed", range(8))
def test_opencv_counter_reads_front_side_strips(seed: int) -> None:
    specs = random_slots(np.random.default_rng(100 + seed), back_share=0.0)
    photo = make_drawer_photo(specs, seed=seed)
    reading = read_photo(photo.jpeg, "drawer-v1", COUNTER)
    assert reading.aligned and reading.error is None
    assert reading.model_version == "opencv-baseline-1"
    assert [s.slot_number for s in reading.slots] == [1, 2, 3, 4]
    for slot, truth in zip(reading.slots, photo.slots, strict=True):
        assert slot.pills_left == truth.pills_left, (slot, truth)
        assert slot.pockets_used == truth.pockets_used, (slot, truth)
        assert slot.strip_side == ("none" if truth.side == "none" else "front")
        assert slot.confidence >= 0.8


def test_full_empty_and_capsule_strips() -> None:
    specs = [SlotSpec(10, 10), SlotSpec(10, 0), SlotSpec(14, 5, pill="capsule"), SlotSpec(4, 3, columns=1)]
    reading = read_photo(make_drawer_photo(specs, seed=11).jpeg, "drawer-v1", COUNTER)
    assert [(s.pills_left, s.pockets_used) for s in reading.slots] == [(10, 0), (0, 10), (5, 9), (3, 1)]


def test_empty_slot_reads_zero_with_high_confidence() -> None:
    reading = read_photo(make_drawer_photo([EMPTY_SLOT] * 4, seed=12).jpeg, "drawer-v1", COUNTER)
    for slot in reading.slots:
        assert (slot.pills_left, slot.pockets_used, slot.strip_side) == (0, 0, "none")
        assert slot.confidence == pipeline.EMPTY_SLOT_CONFIDENCE


def test_baseline_is_unsure_about_strips_lying_foil_up() -> None:
    """The baseline can't read the foil side; it must not claim a confident count there."""
    specs = [SlotSpec(10, 10, side="back"), SlotSpec(10, 8, side="back"), EMPTY_SLOT, EMPTY_SLOT]
    reading = read_photo(make_drawer_photo(specs, seed=13).jpeg, "drawer-v1", COUNTER)
    all_sealed, two_torn = reading.slots[0], reading.slots[1]
    assert all_sealed.pills_left == 0 and all_sealed.confidence == pipeline.CLUTTERED_SLOT_CONFIDENCE
    assert two_torn.confidence < 0.8


def test_dark_strip_in_dim_light_is_not_an_empty_slot() -> None:
    """No pockets found and hardly any bright pixels (dark foil, weak LED): still not "empty, confident"."""
    rect = LAYOUT.slots[0]
    aligned = np.full((LAYOUT.height, LAYOUT.width, 3), 30, np.uint8)
    strip = aligned[rect.y + 100 : rect.y + 500, rect.x + 40 : rect.x + 150]
    strip[:] = 75  # dim foil: below floor_max_gray, so the bright-pixel check sees nothing
    strip[::20] = 95  # pocket rims
    reading = read_slot(aligned, rect, [], LAYOUT)
    assert (reading.pills_left, reading.confidence) == (0, pipeline.CLUTTERED_SLOT_CONFIDENCE)


def test_empty_floor_with_noise_and_light_falloff_stays_empty() -> None:
    rect = LAYOUT.slots[0]
    rng = np.random.default_rng(0)
    yy = np.linspace(0, 1, LAYOUT.height)[:, None]
    floor = 40 - 12 * yy + rng.normal(0, 3, (LAYOUT.height, LAYOUT.width))
    aligned = np.repeat(np.clip(floor, 0, 255).astype(np.uint8)[..., None], 3, axis=2)
    reading = read_slot(aligned, rect, [], LAYOUT)
    assert reading.confidence == pipeline.EMPTY_SLOT_CONFIDENCE


def test_tiny_slot_crop_uses_all_pixels() -> None:
    assert pipeline.floor_disturbed(np.zeros((10, 10), np.uint8)) is False


def test_photo_without_markers_is_not_aligned() -> None:
    photo = make_drawer_photo([EMPTY_SLOT] * 4, seed=14, hide_markers=[0, 1, 2, 3])
    reading = read_photo(photo.jpeg, "drawer-v1", COUNTER)
    assert reading == PhotoReading(
        model_version="opencv-baseline-1", aligned=False, error="no alignment markers found"
    )


def test_misaligned_marker_is_not_aligned() -> None:
    photo = make_drawer_photo([EMPTY_SLOT] * 4, seed=15, move_markers={3: (60, -60)})
    reading = read_photo(photo.jpeg, "drawer-v1", COUNTER)
    assert not reading.aligned and reading.slots == []


@pytest.mark.parametrize(
    ("data", "error"),
    [
        (b"", "not a JPEG"),
        (b"hello world", "not a JPEG"),
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 50, "not a JPEG"),
        (b"\xff\xd8\xff" + b"\x00" * 100, "decode failed"),
        ("not bytes", "not a JPEG"),
    ],
)
def test_garbage_bytes_are_not_aligned(data, error: str) -> None:
    reading = read_photo(data, "drawer-v1", COUNTER)
    assert (reading.aligned, reading.error, reading.slots) == (False, error, [])


def test_random_photo_is_not_aligned() -> None:
    noise = np.random.default_rng(0).integers(0, 255, (768, 1024, 3), dtype=np.uint8)
    reading = read_photo(cv2.imencode(".jpg", noise)[1].tobytes(), "drawer-v1", COUNTER)
    assert not reading.aligned


def test_memoryview_input_is_accepted() -> None:
    photo = make_drawer_photo([SlotSpec(6, 2, columns=1)] * 4, seed=16)
    assert read_photo(memoryview(photo.jpeg), "drawer-v1", COUNTER).aligned


def test_unknown_hardware_version_raises() -> None:
    with pytest.raises(LayoutError):
        read_photo(b"not even a jpeg", "drawer-v7", COUNTER)


def test_runtime_package_exposes_the_api() -> None:
    assert runtime.read_photo is read_photo
    assert runtime.get_counter is get_counter
    with pytest.raises(AttributeError):
        _ = runtime.no_such_name


# ---------------------------------------------------------------- one slot


def test_black_or_blown_out_slot_is_unreadable() -> None:
    slot = SlotRect(1, 0, 0, 100, 100)
    for value in (0, 255):
        image = np.full((100, 100, 3), value, dtype=np.uint8)
        reading = read_slot(image, slot, [pocket("full_front", box=(10, 10, 20, 20))], LAYOUT)
        assert (reading.pills_left, reading.pockets_used, reading.strip_side, reading.confidence) == (
            None,
            None,
            "none",
            0.0,
        )


def test_pockets_go_to_the_slot_containing_their_centre() -> None:
    image = np.full((LAYOUT.height, LAYOUT.width, 3), 40, dtype=np.uint8)
    s1, s2 = LAYOUT.slots[0], LAYOUT.slots[1]
    # a pocket lying over the divider between slot 1 and 2, its centre in slot 2
    across = pocket("full_front", box=(s1.x + s1.w - 10, 100, s2.x + 30, 140))
    on_divider = pocket("full_front", box=(s1.x + s1.w, 200, s2.x, 240))  # centre on the divider: nobody's
    pockets = [across, on_divider]
    assert read_slot(image, s1, pockets, LAYOUT).pills_left == 0
    assert read_slot(image, s2, pockets, LAYOUT).pills_left == 1


# ---------------------------------------------------------------- aggregation and strip side


def test_upside_down_strip_counts_the_same() -> None:
    front = summarise(1, [pocket("full_front")] * 6 + [pocket("empty_front")] * 4)
    back = summarise(1, [pocket("full_back")] * 6 + [pocket("empty_back")] * 4)
    assert (front.pills_left, front.pockets_used, front.strip_side) == (6, 4, "front")
    assert (back.pills_left, back.pockets_used, back.strip_side) == (6, 4, "back")
    assert front.confidence == pytest.approx(0.95)
    # Same count either way up, but a foil-up count is held below the decision threshold for now.
    assert back.confidence == pipeline.FOIL_SIDE_MAX_CONFIDENCE


def test_mixed_sides_lower_the_confidence() -> None:
    mixed = summarise(2, [pocket("full_front")] * 3 + [pocket("full_back")] * 2 + [pocket("empty_back")])
    assert mixed.strip_side == "mixed"
    assert mixed.pills_left == 5 and mixed.pockets_used == 1
    assert mixed.confidence == pytest.approx(0.95 * 0.5 * pipeline.MIXED_FACTOR, abs=1e-3)


def test_one_odd_pocket_keeps_the_side_but_costs_confidence() -> None:
    reading = summarise(3, [pocket("full_front")] * 9 + [pocket("empty_back")])
    assert reading.strip_side == "front"
    assert reading.confidence == pytest.approx(0.95 * 0.9, abs=1e-3)


def test_low_score_pockets_lower_the_confidence() -> None:
    reading = summarise(4, [pocket("full_front", 0.9)] * 3 + [pocket("full_front", 0.3)])
    assert reading.confidence == pytest.approx((0.9 * 3 + 0.3) / 4 * pipeline.LOW_SCORE_FACTOR, abs=1e-3)


@pytest.mark.parametrize(
    ("front", "back", "expected"),
    [(0, 0, ("none", 1.0)), (8, 2, ("front", 0.8)), (2, 8, ("back", 0.8)), (7, 3, ("mixed", 0.7))],
)
def test_strip_side(front: int, back: int, expected: tuple[str, float]) -> None:
    assert strip_side(front, back) == expected


# ---------------------------------------------------------------- get_counter


@pytest.fixture
def no_cached_counters(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "_counters", {})


def test_get_counter_caches_the_opencv_counter(no_cached_counters) -> None:
    first = get_counter("opencv")
    assert isinstance(first, OpenCvCounter)
    assert get_counter("opencv", None) is first


def test_get_counter_onnx_needs_a_model(no_cached_counters, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="VISION_MODEL_PATH"):
        get_counter("onnx")
    with pytest.raises(FileNotFoundError):
        get_counter("onnx", tmp_path / "missing.onnx")


def test_get_counter_unknown_name(no_cached_counters) -> None:
    with pytest.raises(ValueError, match="unknown counter"):
        get_counter("tesseract")


def test_get_counter_caches_onnx_counters_per_path(
    no_cached_counters, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = []

    class FakeOnnxCounter:
        version = "fake"

        def __init__(self, path: Path) -> None:
            built.append(path)

        def find_pockets(self, crop: np.ndarray) -> list[Pocket]:
            return []

    monkeypatch.setattr(onnx_counter, "OnnxCounter", FakeOnnxCounter)
    a, b = tmp_path / "a.onnx", tmp_path / "b.onnx"
    a.write_bytes(b"model a")
    b.write_bytes(b"model b")
    first = get_counter("onnx", a)
    assert get_counter("onnx", a) is first
    assert get_counter("onnx", b) is not first
    assert built == [a.resolve(), b.resolve()]


def test_foil_side_confidence_is_capped_even_with_sure_pockets():
    pockets = [runtime.Pocket("full_back", 0.99, (0, 0, 10, 10)) for _ in range(6)]
    reading = summarise(1, pockets)
    assert (reading.pills_left, reading.strip_side) == (6, "back")
    assert reading.confidence == pipeline.FOIL_SIDE_MAX_CONFIDENCE


def test_onnx_counter_default_threshold_was_tuned():
    from computer_vision.runtime.counters.onnx_counter import DEFAULT_CONF_THRESHOLD, OnnxCounter

    assert DEFAULT_CONF_THRESHOLD == 0.45
    assert OnnxCounter.__init__.__kwdefaults__["conf_threshold"] == DEFAULT_CONF_THRESHOLD


def test_read_photo_runs_the_counter_per_slot_and_counts_upside_down_strips() -> None:
    """Each slot is counted from its own crop; pockets come back in drawer coordinates; a strip lying foil up
    gives the same pills_left as one lying bubbles up."""
    layout = pipeline.load_layout("drawer-v1")
    crops = []

    class PerSlotCounter:
        version = "fake-per-slot"

        def find_pockets(self, crop: np.ndarray) -> list[runtime.Pocket]:
            crops.append(crop.shape[:2])
            side = "front" if len(crops) == 1 else "back"
            if len(crops) > 2:
                return []
            return [
                runtime.Pocket(
                    f"{'full' if i < 4 else 'empty'}_{side}", 0.92, (30, 40 + i * 80, 80, 90 + i * 80)
                )
                for i in range(6)
            ]

    photo = make_drawer_photo([SlotSpec(6, 4), SlotSpec(6, 4, side="back"), EMPTY_SLOT, EMPTY_SLOT], seed=3)
    front, back, empty3, _ = read_photo(photo.jpeg, "drawer-v1", PerSlotCounter()).slots
    assert crops == [(slot.h, slot.w) for slot in layout.slots]  # one call per slot, on the slot's crop
    assert (front.pills_left, front.pockets_used, front.strip_side) == (4, 2, "front")
    assert (back.pills_left, back.pockets_used, back.strip_side) == (4, 2, "back")
    assert front.confidence == pytest.approx(0.92)
    assert back.confidence == pipeline.FOIL_SIDE_MAX_CONFIDENCE
    assert (empty3.pills_left, empty3.strip_side) == (0, "none")


def test_find_slot_pockets_moves_boxes_to_drawer_coordinates() -> None:
    slot = pipeline.load_layout("drawer-v1").slots[1]

    class OneBox:
        def find_pockets(self, crop):
            return [runtime.Pocket("full_front", 0.9, (1, 2, 3, 4))]

    image = np.zeros((640, 1000, 3), np.uint8)
    [pocket] = pipeline.find_slot_pockets(image, slot, OneBox())
    assert pocket.box == (1 + slot.x, 2 + slot.y, 3 + slot.x, 4 + slot.y)
