# Camera plan (approved): counting pills on the server

Status: **approved, in progress on the `computer-vision` branch.** This replaces the earlier draft that
compared option A (model on the bottle) and option B (model on the server). The team chose **option B**.
The detailed plan with every task is the "MediCue Server Vision Plan" page; this file is the repo copy.

## 1. The bottle

- One **drawer** split into **4 slots**. Each slot holds one piece of **blister strip**.
- One **camera on top**, centred over the drawer, looking straight down, with diffused LEDs (ideally
  cross-polarised against foil glare). The closed drawer shuts out room light.
- This was the plan. **The printed bottle is different:** it has no drawer switch (the CONFIRM button sends both drawer
  events), and its drawer is too small for corner marks, so the slot positions are marked once in the app
  (`computer_vision/README.md`, "Printed drawer").
- After every drawer close the bottle takes **one 1024×768 JPEG (≤ 250 KB)** of all 4 slots and uploads it.
- The bottle sends `drawer_opened` / `drawer_closed` events **without a slot number** (old firmware that sends
  `slot_opened` per slot keeps working).

Because one drawer exposes all 4 slots, the drawer sensor can't tell which slot was used: **the camera is the
main signal**, the drawer rule is the fallback.

## 2. Flow

1. Drawer closes → the bottle takes one photo → `POST /api/v1/device-api/snapshots` (multipart, `capture_id`
   for safe resends). Offline: the bottle queues photos in flash.
2. The API checks size and type, stores the JPEG (local disk or a **private Supabase Storage bucket**, never
   Postgres), writes a `device_snapshots` row (`queued`) and answers `202`.
3. The worker job `classify_snapshots` reads the photo with `computer_vision.runtime.read_photo`: finds the
   marks, cuts the 4 slots, finds every blister pocket and counts the pills left per slot.
4. Per slot: `removed = pills left before − pills left now` → camera events and dose decisions (§4).
5. The app shows "Verified by camera", a confirm prompt, a wrong-slot warning, or "turn the strip bubbles up".

## 3. What the camera sees: 4 pocket classes

| Side facing the camera | Pocket still has its pill | Pocket used |
|---|---|---|
| Bubbles up (normal) | `full_front` | `empty_front` |
| Foil up (upside down) | `full_back`: foil intact | `empty_back`: foil torn / pushed through |

`pills_left = full_front + full_back`. A strip that is only turned over keeps the same count, so it is never
counted as a dose. Pushing a pill out always breaks the foil, so a taken pill is visible from either side.
If a slot can't be read clearly (`confidence < CAMERA_CONFIDENCE_MIN`, default 0.80), the slot is
`strip_unreadable`: drawer rule + "turn the strip bubbles up".

## 4. How a dose gets its status

| What the camera finds | Dose result |
|---|---|
| Slot with a dose due: removed = dose, confidence ≥ threshold | taken / late, `verified_by = camera` |
| removed = dose but low confidence, or 0 < removed < dose | taken, `needs_confirmation` + `dose_unconfirmed` |
| Drawer opened, nothing removed from the slot with a dose due | stays pending (`intake_not_seen`) |
| Pills removed from a slot with no dose due | due dose stays pending, `wrong_slot` warning |
| removed > dose | taken + `possible_double_dose` |
| Pills left went up | refill: `pills_remaining` = new count |
| Strip unreadable | that slot uses the drawer rule + `strip_unreadable` |
| Photo unreadable / marks not found / failed 3× / no result 2 min after the drawer opened | drawer rule: one dose due → taken (`verified_by = device`); several → each taken + needs confirming |
| Drawer never opened | missed at the window end (unchanged) |

`CAMERA_MODE`: `off` rejects uploads (drawer rule only). `shadow` stores readings and camera events but the
drawer rule decides, so the two can be compared. `on` applies the table above.

**New-strip reminder** (`shadow` and `on`; `CAMERA_STRIP_REMINDER=false` turns it off). When a clear reading
(confidence ≥ threshold, so never a foil-up strip) shows 0 or 1 pills in a slot, the patient gets a `low_supply`
alert that asks them to check the slot and add a new strip. It never changes a dose or a pill count.

- One photo can be a miscount, so the slot's previous clear reading must agree: it was also 0 or 1, or the drop
  is at most 2 doses. Unclear readings in between (such as a foil-up strip) are skipped. A first reading, or a
  jump like 8 → 0, waits for the next clear photo.
- Only for a slot with a medicine whose schedule still runs, and never from a photo that arrived out of order.
- At most once per slot per day (the patient's local day). It repeats on later days while photos still show it
  and stops once a photo shows a new strip. Caregivers don't get it.
- After a reminder is sent, the count-based "running low" alert stays quiet for that slot for the rest of that
  day and the day after. If "running low" was sent first, the patient gets both that day. This is normal on the
  first day in `shadow`: CONFIRM lowers the count before the photo is read.

## 5. Model and data (no team photo shoot)

**Status (2026-12-05):** model `pockets-yolo11n-mixed-2026-12-05` (model 4) is trained (Colab T4) on four
public sources, two of them new from Roboflow Universe, and runs in the worker with `VISION_COUNTER=onnx`. On
32 strips no model had seen, it counts 75% of bubbles-up strips exactly (model 3: 65%), decides 24 slots
(model 3: 14), and made one confident wrong reading (10 pills read as 9; model 3: none). On validation strips
from all four sources it made 19 confident wrong readings to model 3's 79. Foil-up strips are still not
reliable (worse than model 3 on unseen strips), so their confidence is capped below the decision threshold and
the patient is asked to turn the strip. No overfitting in the training curves. Details:
`computer_vision/models/pockets-yolo11n-mixed-2026-12-05.md`.

- Training uses **free public datasets only**, merged into the 4 classes: RF100-VL "pill" (MIT; front and
  foil side), Ultralytics Medical Pills (AGPL-3.0; full pockets from the front), and Roboflow Universe blister
  sets (CC BY 4.0 where listed: name them in the report). Details: `computer_vision/training/`.
- Model: YOLO11n trained on Colab/Kaggle, exported to ONNX, run on the server CPU with ONNX Runtime
  (`VISION_COUNTER=onnx`, `VISION_MODEL_PATH=...`). Until then an OpenCV baseline (`VISION_COUNTER=opencv`)
  handles clear strips bubbles up.
- About 100 photos the bottle uploads during the team's own bottle test are labelled as **our test set** (never
  trained on) to measure accuracy in the real drawer. Targets: ≥ 95 % exact pills left per slot (bubbles up),
  ≥ 99 % right slot, false "taken" ≤ 1 %.

## 6. Privacy (Law 151/2020)

The camera only sees the closed drawer. Photos are health data: the patient's photo consent
(`users.photo_consent_at`) is required, the bucket is private, only the patient can open a photo through a
link that expires in 5 minutes, photos are deleted after 7 days (`SNAPSHOT_RETENTION_DAYS`), and deleting the
account deletes its photos first.

## 7. Database (migration `0006_camera`)

`device_snapshots`, `camera_readings` (both with RLS); `schedule_events` drawer/camera types + `confidence`,
`pills_seen`, `reading_id`; `dose_logs.verified_by`, `confidence`, `needs_confirmation`; new notification types
`dose_unconfirmed`, `wrong_slot`, `strip_unreadable`, `possible_double_dose`; `devices.hardware_version`,
`camera_enabled`; `users.photo_consent_at`.

Migration `0007_camera_polish`: `notifications.details` (wrong_slot names the medicine due instead: "You took
Concor from slot 2, but Glucophage in slot 1 is due."), `device_snapshots.claimed_at` (the worker commits its
claim before reading, so a crashed worker's photo is reclaimed after 5 minutes and fails for good after 3
attempts), and a "decided" marker for every past drawer opening, so switching `CAMERA_MODE` to `on` never
re-decides openings the drawer rule already decided.

## 8. Where the code lives

- `computer_vision/`: everything vision-specific (runtime used by the worker, synthetic test images, marker
  sheet, training scripts). See `computer_vision/README.md`.
- Backend wiring: `app/storage.py`, `app/services/snapshot_service.py`, `app/services/camera_service.py`,
  `app/routers/camera.py`, the drawer events in `app/services/event_service.py`, jobs in `app/jobs.py`.
