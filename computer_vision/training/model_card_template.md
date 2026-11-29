# Model card: {version}

| | |
|---|---|
| File | `model.onnx` |
| SHA-256 | `{sha256}` |
| Exported | {date} |
| Architecture | YOLO11n (Ultralytics {ultralytics_version}), input {imgsz} x {imgsz}, ONNX opset {opset} |
| Trained from | `{weights}` |
| Classes | {classes} |
| Runs with | `VISION_COUNTER=onnx`, `VISION_MODEL_PATH=/path/to/model.onnx` (computer_vision/README.md) |

## What it does

Finds blister pockets in the aligned photo of the MediCue drawer and labels each one full_front,
empty_front, full_back or empty_back. The server adds them up per slot: pills_left = full_front +
full_back, so a strip lying foil-up still counts the same.

## Data

Trained only on free public datasets (computer_vision/training/sources.yaml); no photos of patients.

{datasets}

## Results

{metrics}

Count accuracy on real bottle photos (evaluate.py): fill in after testing on the bottle.

## Limits

- The public photos are close-ups of single strips taken with phones; the bottle camera sees 4 strips
  from above under one LED. Check the count accuracy on real drawer photos before relying on it.
- Few foil-side (*_back) examples exist (RF100-VL only); foil-up strips are less reliable.
- Transparent or very dark pills, strong glare and strips cut through a pocket are hard cases.
- The backend asks the patient whenever confidence is below camera_confidence_min (default 0.80).

## Licences

- Ultralytics and the yolo11n.pt starting weights are AGPL-3.0, so this model is too (or get an
  Ultralytics Enterprise licence). The Ultralytics medical-pills dataset is AGPL-3.0 as well.
- CC BY 4.0 datasets need the attribution lines above in the project report.
