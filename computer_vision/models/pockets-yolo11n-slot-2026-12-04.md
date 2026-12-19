# Model card: pockets-yolo11n-slot-2026-12-04

Replaced by [pockets-yolo11n-foil-2026-12-04](pockets-yolo11n-foil-2026-12-04.md): fine-tuned from this
model with the foil-side photos the merge used to drop.

The deployed pocket detector for the MediCue drawer camera. It replaces
[pockets-yolo11n-2026-12-04](pockets-yolo11n-2026-12-04.md), which counted well on close-up photos but badly
at the size pills have in the drawer. The `.onnx` file is not in git (10.7 MB); see "Getting the file".

| | |
|---|---|
| File | `model.onnx` (10,666,440 bytes) |
| SHA-256 | `baeeb2f7599705947466ffdd14ce011c53c7e9be82b6787f6b4ffed1a9e24faf` |
| Trained | 2026-12-04, Google Colab, Tesla T4, 150 epochs, 64 minutes |
| Architecture | YOLO11n (Ultralytics 8.4.221), 2.6 M parameters, input 640 x 640, ONNX opset 17 |
| Classes | full_front, empty_front, full_back, empty_back (only the two `full_*` classes have training data) |
| Server settings | `VISION_COUNTER=onnx`, `VISION_MODEL_PATH=<path>/model.onnx`; score threshold 0.5 (the default) |

## What changed from the first model

The server now runs the detector on each slot's crop (`runtime/pipeline.py`). In a slot a strip is small, so
`training/slot_views.py` added two "drawer-size" copies of every training photo: the strip turned upright,
shrunk into a 196 x 600 slot at a random size and place on a dark matte floor, with its boxes moved the same
way. Same datasets, same 150 epochs.

## Data

Free public datasets only (`computer_vision/training/sources.yaml`); no photos of patients. Roboflow datasets
were skipped (no API key):

- **RF100-VL "pill"** (MIT): Roboflow100-VL benchmark (Robicheaux et al., 2025),
  https://universe.roboflow.com/rf100-vl/pill-j8vgy-o5udx-7xdez-ehbb. The only source with foil-side pockets.
- **Ultralytics Medical Pills** (AGPL-3.0): https://docs.ultralytics.com/datasets/detect/medical-pills/.

Train 407 photos + 814 drawer-size copies, validation 172 + 344, test 107 (never used for training or
tuning).

## Results: pills counted per slot, through the server's own `OnnxCounter`

Threshold chosen on drawer-size validation photos. Test photos never seen in training:

| Test photos | Model 1 | **Model 2 (this)** |
|---|---|---|
| Drawer size, bubbles up (88): exact / within 1 / too low | 58% / 88% / 7% | **91% / 99% / 3%** |
| Close-up, bubbles up (88): exact / within 1 / too low | 94% / 98% / 1% | 94% / 98% / 3% |
| Close-up, foil up (19): exact / within 1 / too low | 5% / 16% / 89% | 5% / 5% / 95% |

Detection on the close-up test photos (Ultralytics validation): full_front mAP50 0.997 (precision 0.994,
recall 0.991); full_back mAP50 0.405.

## How the server uses it safely

- Bubbles-up strips are counted well enough to decide doses (target 95% exact on real drawer photos; 91% on
  public photos at drawer size).
- Foil-up counts are not reliable, and a count that is too low could look like a pill was taken, so the
  pipeline caps their confidence at 0.5 (`FOIL_SIDE_MAX_CONFIDENCE`), below `CAMERA_CONFIDENCE_MIN` (0.80):
  a foil-up reading never decides a dose by itself; the patient is asked to confirm or to turn the strip
  bubbles up.
- The test photos are public photos placed into a slot, not real drawer photos. Measure on about 100 real
  drawer photos (`training/evaluate.py`) and run `CAMERA_MODE=shadow` first before switching the camera on.

## Getting the file

`G:\medicue-cv\models\model.onnx` on the training PC (model 1 is kept next to it as
`model-v1-2026-12-04.onnx`). To deploy, copy it to the worker machine and set the two settings above. To
retrain: `colab_train.ipynb`, or download, merge, `slot_views`, train, export.

## Improving it

- Foil-side examples are the biggest gap: label foil-up strips from the real bottle, or add a foil-side
  dataset.
- Add the Roboflow datasets (`ROBOFLOW_API_KEY`): about 5,000 more bubbles-up photos.

## Licences

Ultralytics and the yolo11n.pt starting weights are AGPL-3.0, so this model is too (or get an Ultralytics
Enterprise licence). Name the datasets above in the project report.
