# Model card: pockets-yolo11n-mixed-2026-12-05 (current)

The deployed pocket detector for the MediCue drawer camera ("model 4"). It replaces
[pockets-yolo11n-foil-2026-12-04](pockets-yolo11n-foil-2026-12-04.md) (model 3), which had seen strips from
one camera box only. Model 4 was trained on three more kinds of strip photo from Roboflow Universe. The
file is next to this card: `model.onnx` (10.7 MB).

| | |
|---|---|
| File | `model.onnx` (10,666,441 bytes) |
| SHA-256 | `c2082cf4d4e9e7e9018233e9d19eabb76b42b365b4fabfc42550ff7991375d58` |
| Trained | 2026-12-05, Google Colab, Tesla T4: model 3 fine-tuned for 50 epochs (132 minutes) |
| Architecture | YOLO11n (Ultralytics 8.4.221), 2.6 M parameters, input 640 x 640, ONNX opset 17 |
| Classes | full_front, empty_front, full_back, empty_back |
| Server settings | `VISION_COUNTER=onnx`, `VISION_MODEL_PATH=computer_vision/models/model.onnx`; score threshold 0.45 (the default) |

## Data

Free public datasets only (`computer_vision/training/sources.yaml`); no photos of patients. The Roboflow sets
were exported as YOLO zips with the Roboflow connector (`download.py --zip`), so no API key was needed.

- **RF100-VL "pill"** (MIT): Roboflow100-VL benchmark (Robicheaux et al., 2025),
  https://universe.roboflow.com/rf100-vl/pill-j8vgy-o5udx-7xdez-ehbb. Still the only source with foil-side
  pockets.
- **Ultralytics Medical Pills** (AGPL-3.0): https://docs.ultralytics.com/datasets/detect/medical-pills/.
- **PHMS pill_dataset_11_08** (CC BY 4.0): "pill_dataset_11_08" by PHMS workspace on Roboflow Universe,
  https://universe.roboflow.com/phms-workspace-ptgtz/pill_dataset_11_08, licensed under CC BY 4.0.
- **Can Handling, version 2** (CC BY 4.0): "Can Handling" by Edraak Highoon Project on Roboflow Universe,
  https://universe.roboflow.com/edraak-highoon-project/can-handling, licensed under CC BY 4.0.

Train 2,459 photos (RF100-VL 1,274, PHMS 695, Can Handling 434, Medical Pills 56) plus drawer-size copies
(`slot_views.py --copies 2 --back-copies 6`); validation 346 photos; test 49 RF100-VL photos (never used for
training or tuning). Near-duplicates removed: 1,693 Can Handling, 71 PHMS, 49 Medical Pills.

Six other Universe sets were checked and left off, each for a reason written in `sources.yaml`: two label
only the defective pockets (their full pills would be learned as background), two show strips both ways up
with classes that don't say which side (a foil-up strip learned as bubbles up would lift the safety cap),
and one is the same camera box as RF100-VL with some of the very same photos.

## Results

**Detection** (Ultralytics validation, test photos): mAP50 0.944, mAP50-95 0.638 (model 3: 0.915 / 0.595).
Per class mAP50: full_front 1.00, empty_front 0.997, full_back 0.851 (model 3: 0.784), empty_back 0.928.

**Overfitting.** Validation losses fell to the last epoch (box 1.12 to 0.92, class 0.63 to 0.44) and
validation mAP50 rose 0.80 to 0.89; when mosaic stopped (epoch 41) training loss dropped and validation loss
kept falling slowly. Test mAP50-95 (0.638) is not below validation (0.577).

**Threshold.** Chosen on validation strips placed in a synthetic drawer and read with `read_photo` (0.35 to
0.6 tried): 0.45 gave the most exact counts (83.0%) with the fewest confident wrong readings (19 of 346
strips). The test and Commons photos below were not used to choose it.

**Pills counted per slot, in a synthetic drawer, through the server's own code** (confident = confidence ≥
0.80, the backend's `CAMERA_CONFIDENCE_MIN`):

| Strips | Model 3 | **Model 4 (this)** |
|---|---|---|
| Validation, 4 sources (346): exact | 53% | **83%** |
| Validation: confident and wrong | 79 of 206 decided | **19 of 269** |
| Test, RF100-VL, bubbles up (69 slots): exact / confident and wrong | 99% / 0 | 97% / 0 |
| Test, foil up (78 slots): exact / side recognised | 28% / 97% | 33% / 99% |
| Test, harsh light/blur/JPEG, bubbles up: exact / confident and wrong | 86% / 4 | 87% / 4 |

The validation row is fair to model 4 only in part: it saw other photos from the same sources, while model 3
never saw PHMS or Can Handling. It does show that model 3 is often confidently wrong on strips unlike its
training photos (PHMS: 48 confident wrong readings, Can Handling: 27).

**Photos neither model has seen (Wikimedia Commons, 32 hand-counted strips, test only, never trained on),**
3 rounds in the synthetic drawer:

| Unseen strips | Model 3 | **Model 4** |
|---|---|---|
| Bubbles up: exact / within 1 pill | 65% / 82% | **75% / 91%** |
| Bubbles up: slots decided (confidence ≥ 0.80) | 14 | **24** |
| **Decided and wrong** (could mark a dose wrongly) | 0 | **1** (10 pills read as 9, confidence 0.86) |
| Foil up: exact / side recognised | 33% / 87% | 13% / 80% |

So model 4 counts unfamiliar bubbles-up strips better and decides more of them, and its one confident
mistake was one pill out of ten. On foil-up strips it is worse than model 3, but foil-up readings never
decide a dose (below), so the patient is asked either way. Failure modes seen: an empty clear strip counted
as pills (0 read as 5 to 10, unsure), very dark or gold-foil strips under-counted.

## How the server uses it safely

- Foil-up counts are capped at confidence 0.5 (`FOIL_SIDE_MAX_CONFIDENCE`), below `CAMERA_CONFIDENCE_MIN`
  (0.80): they never decide a dose; the patient is asked to confirm or to turn the strip bubbles up.
- A drop of more than `MAX_PLAUSIBLE_DOSES` (2) doses at once is treated as a miscount, not as pills taken
  (`app/services/camera_service.py`).
- The test photos are public photos placed into a slot, not real drawer photos. Measure on about 100 real
  drawer photos (`training/evaluate.py`) and run `CAMERA_MODE=shadow` first before switching the camera on.

## Getting the file

`computer_vision/models/model.onnx` in this repository. Older models are only on the training PC (model 3 is
`G:\medicue-cv\models\model-v3-foil-2026-12-04.onnx`; to roll back, point `VISION_MODEL_PATH`
at it and set the threshold back to 0.55). To retrain: download (with `--zip` for the Roboflow exports), merge, `slot_views`, train
(`--weights` of the current model to fine-tune), export.

## Improving it

- Foil side is still the weak spot (one source, one camera box). Photos of foil-up strips from the real bottle
  would help most; a few dozen labelled photos.
- Real drawer photos of the strips patients use.

## Licences

Ultralytics and the yolo11n.pt starting weights are AGPL-3.0, so this model is too (or get an Ultralytics
Enterprise licence). The CC BY 4.0 datasets above need their attribution lines in the project report.
