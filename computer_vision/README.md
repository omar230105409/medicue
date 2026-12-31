# computer_vision: counting pills from the drawer photo

After every drawer close the bottle takes one 1024x768 JPEG of its drawer (4 slots, one blister strip
per slot) and uploads it. This package turns that photo into a count per slot: pills left, pockets
used, which side of the strip faces up, and how sure it is.

## Folder map

```
computer_vision/
  runtime/                 used by the backend worker (numpy, OpenCV, ONNX Runtime)
    types.py               the contract: Pocket, SlotReading, PhotoReading, PocketCounter, POCKET_CLASSES
    __init__.py            public API: read_photo, get_counter (+ the types)
    pipeline.py            read_photo / get_counter: decode -> align -> count -> per-slot summary
    align.py               warps the photo to the canonical drawer, from the marked slot positions or markers
    layouts.py             loads a drawer layout per hardware version
    layouts/drawer-v2.json the 3D-printed drawer (99.2 x 59.5 mm), no corner markers
    layouts/drawer-v1.json the first plan: bigger drawer with a marker in each corner
    counters/
      opencv_counter.py    no-training baseline ("opencv-baseline-1")
      onnx_counter.py      the trained YOLO detector exported to ONNX
  tools/
    synthetic.py           synthetic drawer photos with their true counts (tests, demos, bottle simulator)
    make_markers.py        printable A4 sheet of the markers
  training/                Colab/Kaggle only: datasets, training, export, evaluation (see training/README.md)
```

Tests: `tests/computer_vision/` (synthetic photos, no database needed, no model file needed).

## How it plugs into the backend

Only the worker (`app/services/camera_service.py`) imports `computer_vision.runtime`; the API process
never does, so it doesn't need OpenCV. The worker calls:

```python
from computer_vision.runtime import get_counter, read_photo

counter = get_counter(settings.vision_counter, settings.vision_model_path)  # built once, cached
photo = read_photo(jpeg_bytes, device.hardware_version, counter, positions)  # positions: marked in the app
if not photo.aligned:
    ...  # photo.error: "not a JPEG", "slot positions not set", "the camera moved: ...", ...
for slot in photo.slots:  # slot_number, pills_left, pockets_used, strip_side, confidence
    ...
```

- `read_photo` never raises for a bad photo. It raises only for configuration errors: unknown
  `hardware_version` (`LayoutError`, a `ValueError`) and, from `get_counter`, a missing model file.
- `pills_left` is `None` only when a slot is physically unreadable (mostly black or blown out, e.g. part of
  the drawer outside the picture). Low confidence is not turned into `None`: the backend compares
  `confidence` with its own `camera_confidence_min` (default 0.80) and asks the patient when it is lower.
- An empty slot (no pockets, nothing lying there) reads `pills_left=0, strip_side="none"` with confidence
  0.95. If something is lying in the slot but no pocket was recognised, confidence is 0.3.

### What happens inside read_photo

1. Load the layout for the hardware version (`layouts/<version>.json`).
2. Decode the JPEG.
3. Printed drawer (`drawer-v2`): each slot is cut out at the position marked in the app (see "Printed drawer").
   Older `drawer-v1`: find the 4 ArUco markers (DICT_4X4_50, ids 0-3, one per drawer corner). At least 3 must be seen
   exactly once; a homography maps them to their canonical positions and the photo is warped to the
   canonical 1000x640 drawer image. If a marker corner still misses its spot by more than 6 px (~1 mm)
   the markers don't fit the layout. Never a guess: too few markers means `aligned=False`.
4. Run the counter once on the whole aligned drawer and give each pocket to the slot that contains the
   centre of its box. A pocket lying across a divider is counted once; a box centred on a divider or a
   marker belongs to no slot.
5. Per slot: `pills_left = full_front + full_back`, `pockets_used = empty_front + empty_back`,
   `strip_side` = front if >= 80 % of the pockets are `*_front`, back if >= 80 % are `*_back`, mixed
   otherwise, none without pockets. `confidence` = mean pocket score x 0.9 for every pocket scoring below
   0.5 x the share of pockets agreeing on the side x 0.7 more when the side is mixed.

## The 4 pocket classes and upside-down strips

| class | what the camera sees |
|---|---|
| `full_front` | strip bubbles-up, a pill inside the bubble |
| `empty_front` | strip bubbles-up, the bubble is empty / crushed, foil pushed through |
| `full_back` | strip foil-up, the foil over the pocket is intact |
| `empty_back` | strip foil-up, the foil is torn open |

Patients put strips back either way up. Because pills_left adds full_front and full_back, turning a
strip over does not change the count; strip_side just reports which way it lies.

## The two counters

- `opencv` (default, `opencv-baseline-1`): no training. Finds strips as bright regions on the dark floor,
  full pockets as light pills clearly brighter than the plastic, empty pockets as dark holes inside the
  strip. Works on clear strips lying **bubbles-up** with light pills on the dark matte floor. Limits: it
  never reports `*_back` (a foil-up strip is miscounted; when its pockets explain little of the strip it
  lowers its scores so the backend asks the patient, and a foil-up strip with no torn pocket reads
  confidence 0.3); dark, coloured or transparent pills, strong glare, strips touching each other or
  overlapping a divider confuse it. Size limits assume drawer-v1's scale (about 5.6 px per mm).
- `onnx`: the trained YOLO11n detector (training/README.md). Its classes cover both sides of a strip.

## Current model

**`pockets-yolo11n-mixed-2026-12-05`** (card:
[models/pockets-yolo11n-mixed-2026-12-05.md](models/pockets-yolo11n-mixed-2026-12-05.md)): model 3 fine-tuned
on two more Roboflow Universe datasets (PHMS pill_dataset_11_08 and Can Handling, CC BY 4.0), so it has seen
strips from more than one camera. Score threshold 0.45, chosen on validation strips. Counting per slot through
the server's own code, in a synthetic drawer:

| Strips | Model 3 | **Model 4 (current)** |
|---|---|---|
| Never seen by either (Wikimedia Commons), bubbles up: exact / within 1 | 65% / 82% | **75% / 91%** |
| Never seen, bubbles up: decided (confidence ≥ 0.80) / decided and wrong | 14 / 0 | 24 / 1 (10 read as 9) |
| Never seen, foil up: exact | 33% | 13% |
| Validation, 4 sources: exact / decided and wrong | 53% / 79 | **83% / 19** |
| RF100-VL test, bubbles up / foil up: exact | 99% / 28% | 97% / 33% |

Earlier models: [model 1](models/pockets-yolo11n-2026-12-04.md) (58% exact at drawer size),
[model 2](models/pockets-yolo11n-slot-2026-12-04.md) (drawer-size training copies) and
[model 3](models/pockets-yolo11n-foil-2026-12-04.md) (foil side; rollback: its file is kept, threshold 0.55).

Foil-up counts aren't reliable, so the pipeline caps their confidence at 0.5 (`FOIL_SIDE_MAX_CONFIDENCE` in
`runtime/pipeline.py`): they never decide a dose alone, and the app asks the patient to confirm or to turn the
strip bubbles up. Real-drawer accuracy is still to be measured (`training/evaluate.py`, about 100 photos).
Keep the camera's JPEG quality at 85 or more and its LED and exposure fixed (model 3 card, "Independent
checks").

### First real drawer photos (16 Dec 2026)

The team's 10 photos from the cardboard drawer prototype (no markers yet, so the slots were guessed as 4 equal
columns), each counted per column by both counters:

| Strip side | OpenCV baseline | Model 4 (`onnx`) |
|---|---|---|
| Bubbles up | over-counts pills (photo 1: 7 for 6) | right or within 1 (photo 1: 6 pills, 4 empty, exact) |
| Foil up | about twice the real pills | calls sealed pockets empty |

So the server uses model 4 (`VISION_COUNTER=onnx`); OpenCV stays only for the simulator's drawn photos.
Foil-up counts stay capped below the decision threshold, so the patient is asked. Before `CAMERA_MODE=on`,
follow "Printed drawer" below, and label these photos plus more foil-up ones for the next training round.

### Strips that are empty or have one pill left (31 Dec 2026)

The new-strip reminder (`CAMERA_STRIP_REMINDER`, `docs/CAMERA_VISION_PLAN.md`) needs a count of 0 or 1 with a
confidence of 0.80 or more. Real strip photos from the validation and test splits, cut into pieces of 3 or 4
pockets and placed in a **simulated** printed drawer with black inserts, one photo each time, bubbles up:

| True count | Read as "0 or 1 left" |
|---|---|
| 0 pills (60 pieces, 26 photos) | 180 of 240 readings (75%) |
| 1 pill (73 pieces, 34 photos) | 225 of 292 (77%) |
| 2 or more (463 pieces, 88 photos) | 3 of 1,852 (0.2%), all "2 read as 1" |
| No strip in the slot | 240 of 240 |

Misses are mostly "not sure", which sends nothing, so the count-based low-supply alert stays as a backup. Foil-up
strips never trigger it. The real drawer can be worse: many of these photos look like training photos, and no real
drawer photo was used. Repeat the test with real strips that have 0, 1 and 2 pills left before relying on it.

## Deploying a model

The current model (model 4) is in the repository: `computer_vision/models/model.onnx`, 10.7 MB. There is
nothing to train or download. Install `requirements-vision.txt` and set in the environment / `.env` of the
API and the worker (`.env.example` already has it):

```
VISION_COUNTER=onnx
VISION_MODEL_PATH=computer_vision/models/model.onnx
```

Then restart both. Every reading stores `model_version` (the `medicue_version` written by
`export.py`, else `onnx-<first 12 hex of the file's SHA-256>`), so you can tell old and new readings
apart. To roll back, point `VISION_MODEL_PATH` at the old file or set `VISION_COUNTER=opencv`.

To replace it, train and export a new one (training/README.md), overwrite `model.onnx`, and add its model
card with the new SHA-256; a test checks that the current card matches the file. Every version stays in the
git history, so commit only a model that is better, never experiments, `.pt` files or datasets.

## Printed drawer (`drawer-v2`)

The drawer is 99.2 x 59.5 mm, with four slots of about 21.9 x 53.5 mm, 28 mm deep. Its walls are 2 to 2.5 mm
thick, too thin for corner markers, so the slot positions are marked once in the app instead.

**What fits.** A flat piece of strip up to about 21 x 52 mm: one row of 3 or 4 normal pills. A whole strip of
10 must be cut between the pockets. Keep the pockets sealed and keep the box, because the name and expiry date
may be cut off. One layer per slot.

**Set up a bottle**

1. Line every slot with something **matte black**, walls too. The print is white, and on white the software can't
   tell that a slot is empty. An insert 18 to 20 mm high also lifts the strip, so the camera sees more of it.
2. Fix the camera so it can't move, straight above the middle of the drawer. It must see all four slots. The
   usual ESP32-CAM lens is probably too narrow from 80 mm, so expect to need a wide-angle lens (about 120
   degrees). Set the focus for that distance.
3. Existing bottles: `python -m scripts.seed --devices 0 --printed-drawer MC-0001`. New ones have it already.
4. Take a Camera test photo and mark the slots in the app (My Bottle, Camera test, slot positions). Mark them at
   the drawer's **rim**. The server keeps them with the bottle until it is unpaired.
5. Optional but useful: `python -m computer_vision.tools.make_markers --out markers.png`, printed at 100 %, gives
   two 7.5 mm guard markers (ids 10 and 11). Glue them on the flat shelf of the body beside the drawer, never on
   the drawer. If they move in the picture, the photo is refused with "the camera moved: set the slot positions
   again". Without them a moved camera isn't noticed.
6. Take about 100 photos with the true counts written down, then run `training/evaluate.py`. Keep
   `CAMERA_MODE=shadow` until that number exists.

**Size shown to the model.** A cut strip fills its slot, so its pills look much bigger than in the photos the model
learned from. `model_scale` in the layout shows it each slot at half size, in a gray frame. The size was chosen on one
half of the validation strips. These results are from the other half and the test strips, with real strip photos cut to
size and placed in a **simulated** drawer:

| Drawer | Outer slots: exact | Inner slots: exact | Empty slots recognised | Confident and wrong |
|---|---|---|---|---|
| White, as printed | 117 of 155 (75%) | 161 of 169 (95%) | 0 of 36 | 8 of 146 |
| Black inserts, 19 mm | 139 of 155 (90%) | 153 of 169 (91%) | 36 of 36 | 11 of 201 |

"Confident and wrong" counts the filled slots read with a confidence of 0.80 or more. This is a simulation, not the
accuracy in the real drawer.

**A new drawer design** gets a new file (`drawer-v3.json`) and hardware version; old bottles keep working. For
`drawer-v1`, print its corner markers with `make_markers --hardware-version drawer-v1` (10 mm, one per corner).

## Synthetic photos

`python -m computer_vision.tools.synthetic --out samples/ --count 5 --seed 1` writes realistic-enough
drawer photos (markers, dark floor, dividers, strips bubbles-up or foil-up, random shift/rotation/tilt/
brightness) plus their true counts as JSON. The tests use them; so can demos and the bottle simulator.
They are not training data for the detector (they would teach it what our drawing code looks like).

## Datasets and licences

All training data is free and public; no team photo shoot. Details and download instructions:
`training/sources.yaml`.

| dataset | licence | used for |
|---|---|---|
| RF100-VL "pill" (Hugging Face mirror LibreYOLO/rf100-vl) | MIT | all 4 classes incl. foil side |
| Ultralytics medical-pills | AGPL-3.0 | full_front |
| PHMS pill_dataset_11_08 (Roboflow Universe; replaces the removed Pill_Dataset_800/600) | CC BY 4.0 | full/empty front |
| blister_pack_28th_aug_2023 (Roboflow Universe) | CC BY 4.0 | full/empty front |
| Blister Pills Segmentation (Roboflow Universe) | CC BY 4.0 | held-out test set |
| defect_tablet_detection (Roboflow Universe) | CC BY 4.0 | listed, not usable (no images published) |

- **CC BY 4.0** requires attribution: copy the `attribution` lines from `sources.yaml` into the project
  report (the model card gets them automatically).
  The lines for the model in use are collected in `docs/CREDITS_AND_LICENCES.md`, with the open licence question.
- **AGPL-3.0**: Ultralytics (the training code) and the `yolo11n.pt` starting weights are AGPL-3.0, and
  so is the medical-pills dataset. A model trained with them is covered too; serving it over a network
  means offering the corresponding source under AGPL-3.0 (fine for an open grad project) or buying an
  Ultralytics Enterprise licence. The runtime itself only uses ONNX Runtime (MIT) and OpenCV (Apache-2.0).
