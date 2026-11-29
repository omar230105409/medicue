import hashlib
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import onnxruntime
import pytest

from computer_vision.runtime.counters import onnx_counter
from computer_vision.runtime.counters.onnx_counter import OnnxCounter, letterbox
from computer_vision.runtime.pipeline import read_photo
from computer_vision.tools.synthetic import EMPTY_SLOT, SlotSpec, make_drawer_photo

NAMES = "{0: 'full_front', 1: 'empty_front', 2: 'full_back', 3: 'empty_back'}"
# The aligned drawer image is 1000 x 640; letterboxed into 640 x 640 it is scaled by 0.64 and padded by
# 115 px at the top and bottom.
SCALE, PAD_Y = 0.64, 115.0


class FakeSession:
    """Stands in for onnxruntime.InferenceSession: returns a fixed output and remembers the input."""

    def __init__(
        self, output: np.ndarray | None = None, metadata: dict | None = None, shape=(1, 3, 640, 640)
    ):
        self.output = output if output is not None else np.zeros((1, 8, 0), dtype=np.float32)
        self.metadata = {"names": NAMES} if metadata is None else metadata
        self.shape = list(shape)
        self.fed: dict[str, np.ndarray] = {}

    def get_inputs(self):
        return [SimpleNamespace(name="images", shape=self.shape)]

    def get_modelmeta(self):
        return SimpleNamespace(custom_metadata_map=self.metadata)

    def run(self, output_names, input_feed):
        self.fed = input_feed
        return [self.output]


def candidates(*rows: tuple[float, float, float, float, int, float], nc: int = 4) -> np.ndarray:
    """Model output [1, 4 + nc, N] from (x1, y1, x2, y2 in aligned-image px, class, score) rows."""
    out = np.zeros((1, 4 + nc, len(rows)), dtype=np.float32)
    for i, (x1, y1, x2, y2, cls, score) in enumerate(rows):
        out[0, :4, i] = [
            (x1 + x2) / 2 * SCALE,
            (y1 + y2) / 2 * SCALE + PAD_Y,
            (x2 - x1) * SCALE,
            (y2 - y1) * SCALE,
        ]
        out[0, 4 + cls, i] = score
    return out


IMAGE = np.zeros((640, 1000, 3), dtype=np.uint8)


def test_decodes_boxes_back_to_image_pixels() -> None:
    counter = OnnxCounter(
        session=FakeSession(candidates((100, 100, 150, 150, 0, 0.9), (300, 200, 340, 260, 3, 0.8)))
    )
    pockets = counter.find_pockets(IMAGE)
    assert [(p.cls, p.score) for p in pockets] == [("full_front", 0.9), ("empty_back", 0.8)]
    assert pockets[0].box == pytest.approx((100, 100, 150, 150), abs=0.01)
    assert pockets[1].box == pytest.approx((300, 200, 340, 260), abs=0.01)
    assert counter.session.fed["images"].shape == (1, 3, 640, 640)


def test_nms_is_class_agnostic_and_low_scores_are_dropped() -> None:
    output = candidates(
        (100, 100, 150, 150, 0, 0.9),
        (102, 101, 151, 152, 2, 0.6),  # the same pocket, other class: suppressed
        (104, 99, 149, 150, 0, 0.7),  # the same pocket, same class: suppressed
        (500, 300, 540, 340, 1, 0.1),  # below the threshold
    )
    pockets = OnnxCounter(session=FakeSession(output)).find_pockets(IMAGE)
    assert [(p.cls, p.score) for p in pockets] == [("full_front", 0.9)]


def test_boxes_are_clipped_to_the_image() -> None:
    pockets = OnnxCounter(session=FakeSession(candidates((-20, 600, 30, 700, 0, 0.9)))).find_pockets(IMAGE)
    assert pockets[0].box == pytest.approx((0, 600, 30, 640), abs=0.01)


def test_nothing_found() -> None:
    assert OnnxCounter(session=FakeSession()).find_pockets(IMAGE) == []
    assert OnnxCounter(session=FakeSession(candidates((1, 1, 9, 9, 0, 0.2)))).find_pockets(IMAGE) == []


def test_unknown_model_classes_are_dropped() -> None:
    names = "{0: 'Full Front', 1: 'empty-front', 2: 'Light Front'}"
    output = candidates(
        (10, 10, 50, 50, 0, 0.9), (100, 10, 150, 50, 1, 0.9), (200, 10, 250, 50, 2, 0.9), nc=3
    )
    counter = OnnxCounter(session=FakeSession(output, {"names": names}))
    assert counter.class_map == {0: "full_front", 1: "empty_front"}
    assert [p.cls for p in counter.find_pockets(IMAGE)] == ["full_front", "empty_front"]


def test_transposed_output_is_accepted() -> None:
    output = candidates((100, 100, 150, 150, 2, 0.9)).transpose(0, 2, 1)
    assert [p.cls for p in OnnxCounter(session=FakeSession(output)).find_pockets(IMAGE)] == ["full_back"]


@pytest.mark.parametrize("shape", [(8, 10), (1, 7, 10), (2, 8, 10)])
def test_wrong_output_shape_raises(shape) -> None:
    with pytest.raises(ValueError, match="model output"):
        OnnxCounter(session=FakeSession(np.zeros(shape, dtype=np.float32))).find_pockets(IMAGE)


def test_names_as_list_or_missing() -> None:
    assert OnnxCounter(session=FakeSession(metadata={"names": "['empty_back', 'full_back']"})).class_map == {
        0: "empty_back",
        1: "full_back",
    }
    assert OnnxCounter(session=FakeSession(metadata={})).names == {
        0: "full_front",
        1: "empty_front",
        2: "full_back",
        3: "empty_back",
    }


@pytest.mark.parametrize("names", ["{0: oops", "42", "{0: 'pill', 1: 'blister'}"])
def test_bad_names_raise(names: str) -> None:
    with pytest.raises(ValueError):
        OnnxCounter(session=FakeSession(metadata={"names": names}))


def test_dynamic_input_size_falls_back_to_640() -> None:
    counter = OnnxCounter(session=FakeSession(shape=("batch", 3, "height", "width")))
    assert counter.input_size == (640, 640)


def test_version_from_metadata_or_file_hash(tmp_path: Path) -> None:
    model = tmp_path / "model.onnx"
    model.write_bytes(b"pretend model")
    tagged = OnnxCounter(model, session=FakeSession(metadata={"names": NAMES, "medicue_version": "pill-v3"}))
    assert tagged.version == "pill-v3"
    hashed = OnnxCounter(model, session=FakeSession())
    assert hashed.version == "onnx-" + hashlib.sha256(b"pretend model").hexdigest()[:12]
    assert OnnxCounter(session=FakeSession()).version == "onnx-unknown"


def test_missing_model_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        OnnxCounter(tmp_path / "nope.onnx")
    with pytest.raises(FileNotFoundError):
        OnnxCounter()


def test_builds_an_onnxruntime_session_on_cpu(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    model = tmp_path / "model.onnx"
    model.write_bytes(b"pretend model")
    calls = []

    def fake_session(path: str, providers: list[str]) -> FakeSession:
        calls.append((path, providers))
        return FakeSession()

    monkeypatch.setattr(onnxruntime, "InferenceSession", fake_session)
    OnnxCounter(model)
    assert calls == [(str(model), ["CPUExecutionProvider"])]


def test_letterbox_pads_like_ultralytics() -> None:
    image = np.full((640, 1000, 3), 200, dtype=np.uint8)
    blob, scale, pad_x, pad_y = letterbox(image, (640, 640))
    assert blob.shape == (1, 3, 640, 640) and blob.dtype == np.float32
    assert (scale, pad_x, pad_y) == (SCALE, 0.0, PAD_Y)
    assert blob[0, :, 0, 0] == pytest.approx([onnx_counter.LETTERBOX_GRAY / 255] * 3)
    assert blob[0, :, 320, 320] == pytest.approx([200 / 255] * 3)


def test_read_photo_with_a_fake_model_counts_upside_down_strips() -> None:
    """End to end with the ONNX counter: pockets found on both sides give the same pills_left."""
    layout_slots = [(92, 20), (300, 20)]  # top-left corners of slot 1 and 2 (drawer-v1)
    rows = []
    for (sx, sy), (full_cls, empty_cls) in zip(layout_slots, [(0, 1), (2, 3)], strict=True):
        for i in range(6):
            y = sy + 40 + i * 80
            rows.append((sx + 30, y, sx + 80, y + 50, full_cls if i < 4 else empty_cls, 0.92))
    counter = OnnxCounter(session=FakeSession(candidates(*rows)))
    photo = make_drawer_photo([SlotSpec(6, 4), SlotSpec(6, 4, side="back"), EMPTY_SLOT, EMPTY_SLOT], seed=3)
    reading = read_photo(photo.jpeg, "drawer-v1", counter)
    front, back, empty3, _ = reading.slots
    assert (front.pills_left, front.pockets_used, front.strip_side) == (4, 2, "front")
    assert (back.pills_left, back.pockets_used, back.strip_side) == (4, 2, "back")
    assert front.confidence == back.confidence == pytest.approx(0.92)
    assert (empty3.pills_left, empty3.strip_side) == (0, "none")
