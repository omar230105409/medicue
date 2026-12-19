"""Export trained weights to ONNX for the server and write its model card.

    python -m computer_vision.training.export --weights ~/medicue-cv/runs/pockets/weights/best.pt \
        --version pockets-yolo11n-2026-12-01

Writes <out>/model.onnx and <out>/model_card.md. The ONNX keeps Ultralytics' metadata ("names", "imgsz",
...) and gets "medicue_version", which the server reports as model_version with every reading. Finally it
loads the file with the same OnnxCounter the server uses and runs it on a synthetic drawer photo.
"""

import argparse
import hashlib
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

import yaml

from computer_vision.training.common import CLASSES, DEFAULT_WORK, SOURCES_FILE, TRAINING_DIR

OPSET = 17


def add_version(onnx_path: Path, version: str) -> None:
    """Store our model version in the ONNX metadata next to Ultralytics' keys."""
    import onnx

    model = onnx.load(str(onnx_path))
    for prop in list(model.metadata_props):
        if prop.key == "medicue_version":
            model.metadata_props.remove(prop)
    entry = model.metadata_props.add()
    entry.key, entry.value = "medicue_version", version
    onnx.save(model, str(onnx_path))


def used_sources(work: Path) -> set[str] | None:
    """Names of the datasets that actually went into the merged data (from merge_report.json), or None."""
    report = work / "merged" / "merge_report.json"
    if not report.is_file():
        return None
    splits = json.loads(report.read_text(encoding="utf-8"))["splits"].values()
    return {name for split in splits for name in split.get("sources", {})}


def datasets_section(used: set[str] | None = None) -> str:
    """One line per dataset used (title, licence, attribution) from sources.yaml. With `used`, only those
    datasets (e.g. Roboflow ones skipped for lack of an API key are left out); otherwise every `use: true`."""
    sources = yaml.safe_load(SOURCES_FILE.read_text(encoding="utf-8"))["sources"]
    lines = []
    for source in sources:
        if source["name"] in used if used is not None else source.get("use", True):
            lines.append(
                f"- **{source['title']}** ({source['licence']}): {' '.join(source['attribution'].split())}"
            )
    return "\n".join(lines)


def smoke_test(onnx_path: Path) -> str:
    """Run the exported model through the server's own code path; returns a one-line summary."""
    from computer_vision.runtime.counters.onnx_counter import OnnxCounter
    from computer_vision.runtime.pipeline import read_photo
    from computer_vision.tools.synthetic import make_drawer_photo

    counter = OnnxCounter(onnx_path)
    if [counter.class_map.get(i) for i in range(len(CLASSES))] != list(CLASSES):
        raise SystemExit(f"class names in the model are {counter.names}, expected {CLASSES}")
    reading = read_photo(make_drawer_photo(seed=1).jpeg, "drawer-v1", counter)
    slots = ", ".join(f"slot {s.slot_number}: {s.pills_left} ({s.confidence:.2f})" for s in reading.slots)
    return f"{counter.version}: aligned={reading.aligned} {slots}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export YOLO weights to ONNX and write the model card.")
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--version", required=True, help="e.g. pockets-yolo11n-2026-12-01")
    parser.add_argument("--out", type=Path, default=DEFAULT_WORK / "export")
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--metrics", default="", help="text for the Results section (e.g. test mAP50)")
    args = parser.parse_args(argv)

    import ultralytics
    from ultralytics import YOLO

    exported = Path(
        YOLO(str(args.weights)).export(format="onnx", imgsz=args.imgsz, opset=OPSET, simplify=True)
    )
    args.out.mkdir(parents=True, exist_ok=True)
    onnx_path = args.out / "model.onnx"
    shutil.copy2(exported, onnx_path)
    add_version(onnx_path, args.version)

    sha256 = hashlib.sha256(onnx_path.read_bytes()).hexdigest()
    template = (TRAINING_DIR / "model_card_template.md").read_text(encoding="utf-8")
    card = template.format(
        version=args.version,
        sha256=sha256,
        date=datetime.now(UTC).strftime("%Y-%m-%d"),
        ultralytics_version=ultralytics.__version__,
        imgsz=args.imgsz,
        opset=OPSET,
        weights=args.weights.name,
        classes=", ".join(CLASSES),
        datasets=datasets_section(used_sources(DEFAULT_WORK)),
        metrics=args.metrics or "Fill in: test-split mAP50 / mAP50-95 printed by train.py.",
    )
    (args.out / "model_card.md").write_text(card, encoding="utf-8")
    print(f"wrote {onnx_path} (sha256 {sha256[:12]}) and model_card.md")
    print("smoke test:", smoke_test(onnx_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
