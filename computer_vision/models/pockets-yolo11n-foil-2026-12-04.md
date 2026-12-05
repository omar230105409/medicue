# Model card: pockets-yolo11n-foil-2026-12-04 (replaced)

Replaced on 2026-12-05 by [pockets-yolo11n-mixed-2026-12-05](pockets-yolo11n-mixed-2026-12-05.md) (model 4),
trained on more kinds of strip. Kept for the record and for rollback (its score threshold is 0.55).

The pocket detector for the MediCue drawer camera ("model 3"). It replaced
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

## Independent checks (2026-12-05)

**Overfitting.** Validation losses kept falling to the last epoch (box 1.45 to 1.33, class 0.71 to 0.59) and
validation mAP50 rose 0.83 to 0.89; when mosaic stopped (epoch 51) training loss dropped while validation
stayed flat. Test mAP50-95 (0.595) is not below validation (0.562). No sign of the model memorising its
training photos.

**The test set above is optimistic.** RF100-VL was shot in one camera box, and many of its test photos show
the same physical strip as a training photo, re-shot in another state: 39 of 51 test photos are within 4
bits (perceptual hash) of a training photo, and one is an exact copy the dataset's author made
(`test-15_8_random_scaling`). `merge.py` now groups such author copies with their original; the next merge
will keep them in one split.

**Photos it has never seen (Wikimedia Commons, 32 hand-counted strips, test only, never trained on),** placed
into a synthetic drawer and read with `read_photo` exactly as the worker does, 3 rounds:

| Unseen strips | Model 2 | **Model 3** |
|---|---|---|
| Bubbles up: exact / within 1 pill | 70% / 84% | 65% / 82% |
| Bubbles up: slots decided (confidence ≥ 0.80) | 42 | 14 |
| **Decided and wrong** (could mark a dose wrongly) | **5** | **0** |
| Foil up: side recognised | 7% | 87% |

So model 3 counts unfamiliar strips only about two times in three, but when it isn't sure it says so: it
made no confident wrong reading, and the patient is asked instead. Failure modes seen: empty clear pockets
counted as pills (0 read as 11), pills missed on unusual strips (gold foil, very dark pills).

**Drawer conditions** (RF100-VL test strips, 153 slots each, bubbles up; exact / decided-and-wrong): normal
97% / 0; dim light 96% / 0; tilt and 8° rotation 97% / 0; blur 92% / 1; bright light 87% / 5; JPEG quality 40
87% / 5. Keep the camera's JPEG quality at 85 or more (about 60 KB per photo, far under the 250 KB limit)
and its LED and exposure fixed.

**Bug found and fixed.** A dark strip in dim light could pass for an empty slot (11 pills read as 0 with
confidence 0.95). `read_slot` now also checks how far the slot's pixels stray from the floor
(`floor_disturbed`): every real strip strays on 11% or more of its pixels, the empty floor on none.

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

- Variety is the gap: almost all training strips come from one camera box, so unfamiliar strips are counted
  about 65% exact. Real drawer photos of the strips patients use, and more public datasets, would help most.
- Foil side: label foil-up strips from the real bottle (a few dozen photos would help most).
- Add the Roboflow datasets (`ROBOFLOW_API_KEY`): about 5,000 more bubbles-up photos.

## Licences

Ultralytics and the yolo11n.pt starting weights are AGPL-3.0, so this model is too (or get an Ultralytics
Enterprise licence). Name the datasets above in the project report.
