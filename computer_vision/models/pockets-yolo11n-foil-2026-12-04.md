# Model card: pockets-yolo11n-foil-2026-12-04 (current)

The deployed pocket detector for the MediCue drawer camera ("model 3"). It replaces
[pockets-yolo11n-slot-2026-12-04](pockets-yolo11n-slot-2026-12-04.md) (model 2), which counted bubbles-up
strips well but could not read strips lying foil up. The `.onnx` file is not in git (10.7 MB); see "Getting
the file".

| | |
|---|---|
| File | `model.onnx` (10,666,440 bytes) |
| SHA-256 | `4ef0f001c80c40f8c0af82122b123cda60c5d0a7642c015d58e6145637f10f3d` |
| Trained | 2026-12-04, Google Colab, Tesla T4: model 2 fine-tuned for 60 epochs (about 70 minutes) |
| Architecture | YOLO11n (Ultralytics 8.4.221), 2.6 M parameters, input 640 x 640, ONNX opset 17 |
| Classes | full_front, empty_front, full_back, empty_back (all four now have training data) |
| Server settings | `VISION_COUNTER=onnx`, `VISION_MODEL_PATH=<path>/model.onnx`; score threshold 0.55 (the default) |

## What changed from model 2

The merge had been throwing away most foil-side training data (`training/merge.py`, `sources.yaml`):

- RF100-VL's "No Pill Front" / "No Pill Back" pockets were mapped to "ignore", so empty pockets were learned
  as background;
- RF100-VL was shot in one fixed camera box, so the duplicate filter (perceptual hash) took different strips
  for copies and dropped 721 of its photos. Copies are now recognised by their Roboflow file names instead.

With both fixed, training has 1,648 foil-side full pockets (was 360) and 261 torn ones (was 88).
`slot_views.py --back-copies 6` makes 6 drawer-size copies of every foil-side photo (2 of the others), half
of them cut close around the strip. Model 2 was then fine-tuned on this data (`train.py --weights`), so it
kept what it knew about bubbles-up strips.

## Data

Free public datasets only (`computer_vision/training/sources.yaml`); no photos of patients. Roboflow datasets
were skipped (no API key):

- **RF100-VL "pill"** (MIT): Roboflow100-VL benchmark (Robicheaux et al., 2025),
  https://universe.roboflow.com/rf100-vl/pill-j8vgy-o5udx-7xdez-ehbb. The only source with foil-side pockets.
- **Ultralytics Medical Pills** (AGPL-3.0): https://docs.ultralytics.com/datasets/detect/medical-pills/.

Train 1,325 photos + 3,302 drawer-size copies, validation 79, test 51 (one photo per original; never used for
training or tuning, and model 2 never saw them either).

## Results: pills counted per slot, through the server's own `OnnxCounter`

Each model's threshold was chosen on drawer-size validation strips (model 2: 0.6, model 3: 0.55). Test photos:

| Test photos (exact count) | Model 2 | **Model 3 (this)** |
|---|---|---|
| Bubbles up, strip at drawer size (25) | 96% | **100%** |
| Bubbles up, whole photo shrunk to drawer size (25) | 88% | **100%** |
| Bubbles up, close-up (25) | 84% | **96%** |
| Foil up, strip at drawer size (26) | 0% | **46%** (50% too low) |
| Foil up, close-up (26) | 0% | **35%** (62% too low) |
| Foil up, whole photo shrunk to drawer size (26) | 4% | 4% (pockets too small) |

Detection on the test photos (Ultralytics validation): mAP50 0.915, mAP50-95 0.595. Per class mAP50:
full_front 0.999, empty_front 0.979, full_back 0.784 (model 2: 0.405), empty_back 0.896.

Two foil-up strips photographed by the team and one web photo (test only, never trained on): model 3 sees
the foil side (model 2 read them as bubbles up or found nothing), but its foil-side counts are still wrong
(for example 1 to 3 full pockets found of 9).

## How the server uses it safely

- Bubbles-up strips are counted well enough to decide doses (target 95% exact on real drawer photos).
- Foil-up counts are not reliable and are usually too low, which could look like a pill was taken, so the
  pipeline caps their confidence at 0.5 (`FOIL_SIDE_MAX_CONFIDENCE`), below `CAMERA_CONFIDENCE_MIN` (0.80):
  a foil-up reading never decides a dose by itself; the patient is asked to confirm or to turn the strip
  bubbles up. Because model 3 recognises the foil side, that request now reaches the patient.
- The test photos are public photos placed into a slot, not real drawer photos. Measure on about 100 real
  drawer photos (`training/evaluate.py`) and run `CAMERA_MODE=shadow` first before switching the camera on.

## Getting the file

`G:\medicue-cv\models\model.onnx` on the training PC (model 2 is kept next to it as
`model-v2-slot-2026-12-04.onnx`). To deploy, copy it to the worker machine and set the two settings above. To
retrain: `colab_train.ipynb`, or download, merge, `slot_views`, train (`--weights` of the current model to
fine-tune), export.

## Improving it

- Foil side is still the gap: label foil-up strips from the real bottle (a few dozen photos would help most).
- Add the Roboflow datasets (`ROBOFLOW_API_KEY`): about 5,000 more bubbles-up photos.

## Licences

Ultralytics and the yolo11n.pt starting weights are AGPL-3.0, so this model is too (or get an Ultralytics
Enterprise licence). Name the datasets above in the project report.
