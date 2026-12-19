# Model card: pockets-yolo11n-2026-12-04 (replaced)

Replaced by [pockets-yolo11n-slot-2026-12-04](pockets-yolo11n-slot-2026-12-04.md): counted per slot at drawer
size, this model got only 58% exact (the new one 91%).

The first trained pocket detector for the MediCue drawer camera. The `.onnx` file is not in git (10.7 MB);
see "Getting the file" below.

| | |
|---|---|
| File | `model.onnx` (10,666,435 bytes) |
| SHA-256 | `85aa5a62c014585363affb0671c145e0cca692bce6b20fea34ce4c793bc82f5a` |
| Trained | 2026-12-04, Google Colab, Tesla T4, 150 epochs, 22 minutes |
| Architecture | YOLO11n (Ultralytics 8.4.221), 2.6 M parameters, input 640 x 640, ONNX opset 17 |
| Classes | full_front, empty_front, full_back, empty_back (only the two `full_*` classes have training data) |
| Server settings | `VISION_COUNTER=onnx`, `VISION_MODEL_PATH=<path>/model.onnx`; score threshold 0.35 (the default) |

## Data

Free public datasets only (`computer_vision/training/sources.yaml`); no photos of patients. The Roboflow
datasets were skipped (no API key), so this model saw:

- **RF100-VL "pill"** (MIT): RF100-VL "pill" dataset, Roboflow100-VL benchmark (Robicheaux et al., 2025),
  https://universe.roboflow.com/rf100-vl/pill-j8vgy-o5udx-7xdez-ehbb. The only source with foil-side pockets.
  Its whole-package "No Pill" boxes were dropped (they don't mark single pockets).
- **Ultralytics Medical Pills** (AGPL-3.0): https://docs.ultralytics.com/datasets/detect/medical-pills/.

After removing near-identical photos: train 407 photos (4,307 bubbles-up and 393 foil-up pills), validation 172,
test 107 (RF100-VL's own test split, never used for training or tuning).

## Results on the 107 test photos

Detection (Ultralytics validation):

| Class | Precision | Recall | mAP50 | mAP50-95 |
|---|---|---|---|---|
| full_front (bubbles up) | 0.985 | 0.988 | 0.993 | 0.695 |
| full_back (foil up) | 0.624 | 0.566 | 0.603 | 0.255 |
| all | 0.804 | 0.777 | 0.798 | 0.475 |

Pill count per photo, through the server's own `OnnxCounter` (score threshold 0.35, chosen on the validation
photos):

| Photos | Exact count | Within 1 pill | Count too low |
|---|---|---|---|
| Bubbles up only (88) | **94%** | **98%** | 1% |
| With foil-up pockets (19) | 16% | 26% | 74% |
| All (107) | 80% | 85% | 14% |

## How the server uses it safely

- Bubbles-up strips are counted well enough to decide doses (target: 95% exact).
- Foil-up counts are not reliable yet, and a count that is too low could look like a pill was taken. So the
  pipeline caps their confidence at 0.5 (`FOIL_SIDE_MAX_CONFIDENCE`), below `CAMERA_CONFIDENCE_MIN` (0.80):
  a foil-up reading never decides a dose by itself; the patient is asked to confirm or to turn the strip
  bubbles up.
- These are public close-up photos, not our drawer. Measure on about 100 real drawer photos
  (`training/evaluate.py`) and run `CAMERA_MODE=shadow` first before switching the camera on.

## Getting the file

The file lives outside git: `G:\medicue-cv\models\model.onnx` on the training PC. To deploy, copy it to the
worker machine and set the two settings above. To retrain, run `computer_vision/training/colab_train.ipynb`
(or the scripts) and compare with this card.

## Improving it

- Add the Roboflow datasets (set `ROBOFLOW_API_KEY`): about 5,000 more bubbles-up photos with per-pocket empty
  labels.
- More foil-side examples are the biggest gain: label foil-up strips from the real bottle.

## Licences

Ultralytics and the yolo11n.pt starting weights are AGPL-3.0, so this model is too (or get an Ultralytics
Enterprise licence). Name the datasets above in the project report.
