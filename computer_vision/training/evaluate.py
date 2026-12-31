"""Count accuracy per slot on labelled bottle photos, using read_photo: exactly the code the server runs.

    python -m computer_vision.training.evaluate --photos bottle_photos/ --truth truth.csv \
        --counter onnx --model model.onnx

truth.csv has one row per photo and slot (the photo's file name, its slot, the pills really left):

    photo,slot_number,pills_left
    drawer_001.jpg,1,8
    drawer_001.jpg,2,0

The printed drawer (drawer-v2) has no markers, so give the slot positions marked in the app as well:
--slot-positions positions.json, the answer of GET /devices/{id}/camera/slot-positions.

Without --truth it reads the photo_NNN.json files written next to synthetic photos
(python -m computer_vision.tools.synthetic --out samples/). A slot counts as "readable" when the server
would trust it: pills_left is not None and confidence >= --min-confidence (camera_confidence_min).
Writes a per-slot CSV (--out) and prints the summary.
"""

import argparse
import json
from pathlib import Path

import pandas as pd

from computer_vision.runtime.layouts import load_layout
from computer_vision.runtime.pipeline import get_counter, read_photo
from computer_vision.runtime.types import SlotPositions


def load_truth(photos: Path, truth: Path | None) -> pd.DataFrame:
    if truth is not None:
        table = pd.read_csv(truth)
        missing = {"photo", "slot_number", "pills_left"} - set(table.columns)
        if missing:
            raise SystemExit(f"{truth} is missing columns {sorted(missing)}")
        return table[["photo", "slot_number", "pills_left"]]
    rows = []
    for path in sorted(photos.glob("*.json")):
        for slot in json.loads(path.read_text(encoding="utf-8"))["slots"]:
            rows.append({"photo": path.with_suffix(".jpg").name, **slot})
    if not rows:
        raise SystemExit("no --truth CSV and no synthetic .json truth files in the photos folder")
    return pd.DataFrame(rows)[["photo", "slot_number", "pills_left"]]


def synthetic_positions(photo: Path) -> SlotPositions | None:
    """The slot positions stored next to a synthetic photo, if any."""
    side_file = photo.with_suffix(".json")
    if not side_file.is_file():
        return None
    return SlotPositions.from_json(json.loads(side_file.read_text(encoding="utf-8")).get("slot_positions"))


def load_positions(path: Path | None) -> SlotPositions | None:
    if path is None:
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not data.get("edges"):
        raise SystemExit(f"{path} has no slot positions: set them in the app first (Camera test)")
    return SlotPositions.from_json({"edges": data["edges"]})


def evaluate(
    photos: Path,
    truth: pd.DataFrame,
    counter_name: str,
    model: Path | None,
    hardware: str,
    min_conf: float,
    positions: SlotPositions | None = None,
) -> pd.DataFrame:
    counter = get_counter(counter_name, model)
    rows = []
    for photo_name, expected in truth.groupby("photo"):
        marked = positions
        if marked is None and not load_layout(hardware).markers:
            marked = synthetic_positions(photos / photo_name)
        reading = read_photo((photos / photo_name).read_bytes(), hardware, counter, marked)
        by_slot = {s.slot_number: s for s in reading.slots}
        for _, row in expected.iterrows():
            slot = by_slot.get(int(row["slot_number"]))
            predicted = slot.pills_left if slot else None
            readable = slot is not None and predicted is not None and slot.confidence >= min_conf
            rows.append(
                {
                    "photo": photo_name,
                    "slot_number": int(row["slot_number"]),
                    "true_pills_left": int(row["pills_left"]),
                    "pills_left": predicted,
                    "confidence": slot.confidence if slot else None,
                    "strip_side": slot.strip_side if slot else None,
                    "aligned": reading.aligned,
                    "error": reading.error,
                    "readable": readable,
                    "correct": predicted is not None and predicted == int(row["pills_left"]),
                    "model_version": reading.model_version,
                }
            )
    return pd.DataFrame(rows)


def summary(results: pd.DataFrame) -> dict[str, float]:
    readable = results[results["readable"]]
    errors = (readable["pills_left"].astype(float) - readable["true_pills_left"]).abs()
    return {
        "photos": int(results["photo"].nunique()),
        "slots": len(results),
        "photos_aligned": float(results.groupby("photo")["aligned"].first().mean()),
        "slots_readable": float(results["readable"].mean()),
        "accuracy_readable": float(readable["correct"].mean()) if len(readable) else 0.0,
        "accuracy_all": float((results["readable"] & results["correct"]).mean()),
        "mae_readable": float(errors.mean()) if len(readable) else 0.0,
        "confident_but_wrong": int((results["readable"] & ~results["correct"]).sum()),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Per-slot count accuracy of read_photo on labelled photos.")
    parser.add_argument("--photos", type=Path, required=True)
    parser.add_argument(
        "--truth", type=Path, help="CSV photo,slot_number,pills_left (default: synthetic .json)"
    )
    parser.add_argument("--counter", choices=["opencv", "onnx"], default="onnx")
    parser.add_argument("--model", type=Path, help="model.onnx (for --counter onnx)")
    parser.add_argument("--hardware-version", default="drawer-v2")
    parser.add_argument("--slot-positions", type=Path, help="JSON with the marked slot positions (drawer-v2)")
    parser.add_argument("--min-confidence", type=float, default=0.80)
    parser.add_argument("--out", type=Path, default=Path("evaluation.csv"))
    args = parser.parse_args(argv)

    truth = load_truth(args.photos, args.truth)
    results = evaluate(
        args.photos,
        truth,
        args.counter,
        args.model,
        args.hardware_version,
        args.min_confidence,
        load_positions(args.slot_positions),
    )
    results.to_csv(args.out, index=False)
    for key, value in summary(results).items():
        print(f"{key:>20}: {value:.3f}" if isinstance(value, float) else f"{key:>20}: {value}")
    print(f"per-slot results: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
