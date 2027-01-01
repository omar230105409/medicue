"""PocketCounter running a YOLO detector exported to ONNX by Ultralytics (computer_vision/training/export.py).

The export has one input "images" [1, 3, H, W] (RGB, 0..1) and one output [1, 4 + nc, N]: per candidate
box cx, cy, w, h in input pixels followed by nc class scores (already 0..1, no objectness). Ultralytics
writes the class names into the ONNX metadata as "names" ("{0: 'full_front', 1: 'empty_front', ...}").

NMS is class-agnostic: one pocket has one class, so two boxes of different classes on the same pocket
are the same pocket and only the best one is kept.
"""

import ast
import hashlib
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import cv2
import numpy as np

from computer_vision.runtime.types import POCKET_CLASSES, Pocket

DEFAULT_INPUT_SIZE = 640
# Score below which a box is dropped. 0.45 gave the most exact pill counts per slot, with the fewest confident
# wrong ones, on drawer-size validation strips (both sides) for model pockets-yolo11n-mixed-2026-12-05
# (0.35 to 0.6 tried; computer_vision/README.md, "Current model"). Model 3 (foil-2026-12-04) used 0.55.
# Re-tune it with each new model.
DEFAULT_CONF_THRESHOLD = 0.45
LETTERBOX_GRAY = 114  # Ultralytics pads with this value


if TYPE_CHECKING:

    class InferenceSession(Protocol):
        """The part of onnxruntime.InferenceSession we use (tests pass a fake)."""

        def get_inputs(self) -> list[Any]: ...

        def get_modelmeta(self) -> Any: ...

        def run(
            self, output_names: list[str] | None, input_feed: dict[str, np.ndarray]
        ) -> list[np.ndarray]: ...


class OnnxCounter:
    """Finds pockets with a YOLO ONNX model on CPU.

    model_path: the .onnx file (needed unless a session is injected).
    session: an already built session or a fake one (tests).
    """

    is_trained_model = True  # wants pills at the size it learned (pipeline.find_slot_pockets)

    def __init__(
        self,
        model_path: Path | None = None,
        *,
        session: "InferenceSession | None" = None,
        conf_threshold: float = DEFAULT_CONF_THRESHOLD,
        iou_threshold: float = 0.45,
    ) -> None:
        if session is None:
            if model_path is None or not Path(model_path).is_file():
                raise FileNotFoundError(f"ONNX model not found: {model_path}")
            import onnxruntime  # only the worker with a trained model needs it

            # The arena keeps the memory of the largest run for the next one. Photos are rare and a small host
            # bills memory by the minute, so give it back: a photo takes a few tenths of a second longer.
            options = onnxruntime.SessionOptions()
            options.enable_cpu_mem_arena = False
            # One thread per core of a big shared host only costs memory: a photo has 4 small pictures.
            options.intra_op_num_threads = 2
            session = onnxruntime.InferenceSession(
                str(model_path), options, providers=["CPUExecutionProvider"]
            )
        self.session = session
        self.conf_threshold = conf_threshold
        self.iou_threshold = iou_threshold

        model_input = session.get_inputs()[0]
        self.input_name: str = model_input.name
        height, width = model_input.shape[2:4]
        self.input_size = (
            height if isinstance(height, int) else DEFAULT_INPUT_SIZE,
            width if isinstance(width, int) else DEFAULT_INPUT_SIZE,
        )

        metadata = dict(getattr(session.get_modelmeta(), "custom_metadata_map", None) or {})
        self.names = _parse_names(metadata.get("names"))
        # model class index -> our pocket class; classes we don't know (e.g. "Light Front") are dropped
        self.class_map = {i: _normalise(n) for i, n in self.names.items() if _normalise(n) in POCKET_CLASSES}
        if not self.class_map:
            raise ValueError(
                f"the model's classes {list(self.names.values())} don't include any of {POCKET_CLASSES}"
            )
        self.version = metadata.get("medicue_version") or _file_version(model_path)

    def find_pockets(self, crop: np.ndarray) -> list[Pocket]:
        blob, scale, pad_x, pad_y = letterbox(crop, self.input_size)
        output = np.asarray(self.session.run(None, {self.input_name: blob})[0])
        return self.decode(output, scale, pad_x, pad_y, crop.shape[1], crop.shape[0])

    def decode(
        self, output: np.ndarray, scale: float, pad_x: float, pad_y: float, width: int, height: int
    ) -> list[Pocket]:
        """Turn the raw model output into pockets in crop pixels (threshold, NMS, class mapping)."""
        if output.ndim != 3 or output.shape[0] != 1:
            raise ValueError(f"unexpected model output shape {output.shape}")
        rows = 4 + len(self.names)
        if output.shape[1] == rows:
            predictions = output[0].T  # [1, 4 + nc, N] -> [N, 4 + nc]
        elif output.shape[2] == rows:
            predictions = output[0]
        else:
            raise ValueError(f"model output {output.shape} doesn't match {len(self.names)} classes")

        scores = predictions[:, 4:]
        classes = scores.argmax(axis=1)
        best = scores[np.arange(len(scores)), classes]
        keep = (best >= self.conf_threshold) & np.isin(classes, list(self.class_map))
        if not keep.any():
            return []
        boxes, best, classes = predictions[keep, :4], best[keep], classes[keep]

        cx = (boxes[:, 0] - pad_x) / scale
        cy = (boxes[:, 1] - pad_y) / scale
        w, h = boxes[:, 2] / scale, boxes[:, 3] / scale
        x1, y1 = np.clip(cx - w / 2, 0, width), np.clip(cy - h / 2, 0, height)
        x2, y2 = np.clip(cx + w / 2, 0, width), np.clip(cy + h / 2, 0, height)
        rects = np.stack([x1, y1, x2 - x1, y2 - y1], axis=1)
        kept = cv2.dnn.NMSBoxes(rects.tolist(), best.tolist(), self.conf_threshold, self.iou_threshold)
        return [
            Pocket(
                cls=self.class_map[int(classes[i])],
                score=round(float(best[i]), 3),
                box=(float(x1[i]), float(y1[i]), float(x2[i]), float(y2[i])),
            )
            for i in np.asarray(kept).flatten().tolist()
        ]


def letterbox(image: np.ndarray, size: tuple[int, int]) -> tuple[np.ndarray, float, float, float]:
    """Resize keeping the aspect ratio, pad to size (height, width) like Ultralytics, return the NCHW float
    blob plus the scale and padding needed to map boxes back."""
    height, width = image.shape[:2]
    target_h, target_w = size
    scale = min(target_h / height, target_w / width)
    new_w, new_h = round(width * scale), round(height * scale)
    pad_x, pad_y = (target_w - new_w) / 2, (target_h - new_h) / 2
    resized = cv2.resize(image, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    top, left = round(pad_y - 0.1), round(pad_x - 0.1)
    bottom, right = target_h - new_h - top, target_w - new_w - left
    padded = cv2.copyMakeBorder(
        resized, top, bottom, left, right, cv2.BORDER_CONSTANT, value=(LETTERBOX_GRAY,) * 3
    )
    rgb = cv2.cvtColor(padded, cv2.COLOR_BGR2RGB)
    blob = np.ascontiguousarray(rgb.transpose(2, 0, 1)[None], dtype=np.float32) / 255.0
    return blob, scale, float(left), float(top)


def _parse_names(raw: str | None) -> dict[int, str]:
    """Ultralytics stores names as a Python dict literal; without it assume our own class order."""
    if not raw:
        return dict(enumerate(POCKET_CLASSES))
    try:
        names = ast.literal_eval(raw)
    except (ValueError, SyntaxError) as exc:
        raise ValueError(f"can't read the model's class names: {raw!r}") from exc
    if isinstance(names, list):
        names = dict(enumerate(names))
    if not isinstance(names, dict):
        raise ValueError(f"can't read the model's class names: {raw!r}")
    return {int(k): str(v) for k, v in names.items()}


def _normalise(name: str) -> str:
    return name.strip().lower().replace(" ", "_").replace("-", "_")


def _file_version(model_path: Path | None) -> str:
    """onnx-<first 12 hex chars of the file's SHA-256>, so every model file gets its own version."""
    if model_path is None:
        return "onnx-unknown"
    digest = hashlib.sha256(Path(model_path).read_bytes()).hexdigest()
    return f"onnx-{digest[:12]}"
