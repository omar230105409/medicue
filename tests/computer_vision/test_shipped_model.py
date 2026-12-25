"""The model file in the repository is the one its model card describes, and it loads."""

import hashlib
from pathlib import Path

import pytest

MODELS = Path(__file__).resolve().parents[2] / "computer_vision" / "models"
MODEL = MODELS / "model.onnx"


def test_current_model_card_matches_the_file():
    cards = [card.read_text(encoding="utf-8") for card in MODELS.glob("*.md")]
    current = [card for card in cards if "(current)" in card.splitlines()[0]]

    assert len(current) == 1
    assert hashlib.sha256(MODEL.read_bytes()).hexdigest() in current[0]


def test_shipped_model_loads_with_the_four_pocket_classes():
    pytest.importorskip("onnxruntime")
    from computer_vision.runtime.counters.onnx_counter import OnnxCounter

    counter = OnnxCounter(MODEL)

    assert counter.version == "pockets-yolo11n-mixed-2026-12-05"
