"""Runtime part of the computer-vision code: imported by the backend worker. The API process imports it only
when the app's Camera test page asks for a photo (inspect_photo).

Public API (the backend relies on exactly these names):

    read_photo(jpeg: bytes, hardware_version: str, counter: PocketCounter, positions=None) -> PhotoReading
    inspect_photo(jpeg, hardware_version, counter, positions=None) -> PhotoInspection  (with outlines)
    get_counter(name: "opencv" | "onnx", model_path: Path | None = None) -> PocketCounter
    SlotReading, PhotoReading, Pocket, PocketCounter, POCKET_CLASSES

read_photo must never raise for a bad photo: it returns PhotoReading(aligned=False, error=...) instead.
It raises only for programming/config errors (unknown hardware version, missing model file).
"""

from computer_vision.runtime.types import POCKET_CLASSES, PhotoReading, Pocket, PocketCounter, SlotReading

__all__ = [
    "POCKET_CLASSES",
    "PhotoReading",
    "Pocket",
    "PocketCounter",
    "SlotReading",
    "get_counter",
    "inspect_photo",
    "read_photo",
]


def __getattr__(name: str):  # implemented in pipeline.py / counters (lazy so importing types stays cheap)
    if name in ("read_photo", "get_counter"):
        from computer_vision.runtime import pipeline

        return getattr(pipeline, name)
    if name == "inspect_photo":
        from computer_vision.runtime import inspection

        return inspection.inspect_photo
    raise AttributeError(name)
