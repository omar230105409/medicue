"""Train the pocket detector: YOLO11n on the merged dataset (Colab/Kaggle GPU).

    python -m computer_vision.training.train                     # <work>/merged/data.yaml, 120 epochs
    python -m computer_vision.training.train --epochs 30 --batch 16

Augmentation, and why:
- hsv_h/hsv_s/hsv_v: the bottle's LED, pill colours and foil tints differ from the public photos;
- degrees/translate/scale: strips lie at any small angle and position in a slot, camera height varies;
- flipud and fliplr 0.5: a strip can lie either way round in the slot (pocket classes don't depend on
  orientation). "Upside down" as in foil-up is a different look, learned from the *_back classes;
- mosaic (+ close_mosaic): several strips in one picture, like the 4 slots of the drawer;
- mixup 0.1 and erasing: glare, fingers and partly hidden pockets.
"""

import argparse
from pathlib import Path

from computer_vision.training.common import DEFAULT_WORK

AUGMENTATION = {
    "hsv_h": 0.02,
    "hsv_s": 0.6,
    "hsv_v": 0.5,
    "degrees": 15.0,
    "translate": 0.1,
    "scale": 0.5,
    "shear": 2.0,
    "perspective": 0.0005,
    "flipud": 0.5,
    "fliplr": 0.5,
    "mosaic": 1.0,
    "close_mosaic": 10,
    "mixup": 0.1,
    "erasing": 0.3,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Train YOLO11n on the merged pocket dataset.")
    parser.add_argument("--work", type=Path, default=DEFAULT_WORK)
    parser.add_argument("--data", type=Path, help="data.yaml (default <work>/merged/data.yaml)")
    parser.add_argument(
        "--weights", default="yolo11n.pt", help="starting weights (downloaded by Ultralytics)"
    )
    parser.add_argument("--epochs", type=int, default=120)
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--batch", type=int, default=32)
    parser.add_argument("--name", default="pockets")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument(
        "--cache",
        choices=["ram", "disk"],
        help="keep decoded images (disk: next to the images) so each epoch doesn't decode every JPEG again; "
        "Colab's 2 CPUs are otherwise the bottleneck",
    )
    parser.add_argument(
        "--resume",
        type=Path,
        help="last.pt of a run that was cut off (e.g. Colab reclaimed the GPU): carry on from its last epoch "
        "with the run's own settings. The dataset must be rebuilt at the same path first.",
    )
    args = parser.parse_args(argv)

    from ultralytics import YOLO

    data = args.data or args.work / "merged" / "data.yaml"
    if args.resume:
        YOLO(str(args.resume)).train(resume=True)
    else:
        YOLO(args.weights).train(
            data=str(data),
            epochs=args.epochs,
            imgsz=args.imgsz,
            batch=args.batch,
            project=str(args.work / "runs"),
            name=args.name,
            exist_ok=True,
            seed=args.seed,
            patience=30,
            plots=True,
            cache=args.cache or False,
            **AUGMENTATION,
        )
    best = args.work / "runs" / args.name / "weights" / "best.pt"
    print(f"best weights: {best}")
    # Held-out test set (a different dataset than the training data): the number for the report.
    metrics = YOLO(str(best)).val(
        data=str(data), split="test", imgsz=args.imgsz, project=str(args.work / "runs")
    )
    print(f"test mAP50 {metrics.box.map50:.3f}  mAP50-95 {metrics.box.map:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
