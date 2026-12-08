# Plan: camera (computer vision) instead of a weight sensor

Status: **plan only, nothing implemented.** Written 2026-11-29 after the hardware team switched
from a weight sensor to a camera for detecting whether a dose was taken.

## 1. Where we are today

- A dose is marked **taken** when the bottle sends `slot_opened` for that slot inside the dose window.
  The matching is in `app/services/event_service.py` (`_match`).
- The backend never used weight. It was listed as an open question for the hardware team.
- `pills_remaining` is estimated by subtracting `pills_amount_taken` on each take.
- Bottle events live in `schedule_events` (the renamed `device_events`). Its CHECK constraint allows
  `slot_opened`, `slot_closed`, `reminder_started`, `reminder_ignored` and `sensor_error`.
- `dose_logs.source` allows `device`, `app` and `auto`.

So the camera adds **stronger evidence** of a dose. Nothing that exists has to be removed.

## 2. Decision needed first (hardware team)

| Question | Why it matters |
|---|---|
| **Where does the model run?** On the bottle (ESP32-S3 + TFLite) or on the server (ESP32-CAM uploads photos)? | Decides between Option A (small change) and Option B (upload, storage, inference worker). |
| What does the camera see: the pill tray, or the patient? | Tray only: low privacy risk. Patient: faces, so consent and retention become much stricter. |
| What does it output: "pill removed yes/no", or a pill count? | A count lets us replace the `pills_remaining` estimate with real numbers. |
| Does the lid sensor stay? | It gives a fallback when the camera fails. |
| Photo size and how often? | Sets the upload limit, rate limit and storage cost (Option B only). |

**Recommendation:** Option A if the bottle can run the model, because the backend only receives
results. Option B otherwise.

## 3. Option A: the bottle sends results (recommended)

### 3.1 Database (Alembic migration `0004_camera_events`)
- `schedule_events`:
  - extend the type CHECK with `pill_removed`, `intake_not_seen` and `camera_error`;
  - add `confidence numeric(4,3) NULL` (0–1) and `pills_seen smallint NULL`.
- `dose_logs`:
  - add `verified_by text NULL` with CHECK `camera | lid | app | auto`;
  - add `confidence numeric(4,3) NULL`;
  - add `needs_confirmation boolean NOT NULL DEFAULT false`.
- `user_settings` (optional): `camera_confidence_min numeric(3,2) DEFAULT 0.80`.
- The migration needs a full downgrade, the same as 0002 and 0003.

### 3.2 Bottle API contract (`/device-api/events`)
```json
{ "events": [
  { "slot_number": 1, "type": "slot_opened",  "occurred_at": "2026-12-01T06:00:02Z" },
  { "slot_number": 1, "type": "pill_removed", "occurred_at": "2026-12-01T06:00:09Z",
    "confidence": 0.93, "pills_seen": 17 },
  { "slot_number": 1, "type": "slot_closed",  "occurred_at": "2026-12-01T06:00:15Z" }
]}
```
- `DeviceEventIn` (`app/schemas/device_api.py`) gets optional `confidence` (0–1) and `pills_seen`
  (0–1000). They are only valid on camera event types and rejected on the others.
- `EventType` and `EVENT_TYPES` in `app/constants.py` get the three new types.
- Duplicates still collapse on the existing unique key, so resends stay safe.

### 3.3 Matching rules (`event_service._match`)
| Evidence in the dose window | Result |
|---|---|
| `pill_removed`, confidence ≥ threshold | `taken` or `late`, `verified_by = camera` |
| `pill_removed`, confidence < threshold | `taken`/`late`, `needs_confirmation = true` → the app asks the patient |
| `slot_opened` then `intake_not_seen` | stays `pending`, notify the patient: "Bottle opened but no pill taken" |
| `slot_opened` and a `camera_error` (or no camera result within 2 min) | fall back to today's rule: `taken`, `verified_by = lid` |
| nothing | unchanged: the worker marks it `missed` at the window end |

- Feature flag `CAMERA_MODE=off|shadow|on` in `app/config.py`:
  - `shadow` stores camera events but keeps the lid rule, so we can compare before trusting it;
  - `on` switches to the table above.
- The bottle keeps sending `slot_opened`, so old firmware keeps working.

### 3.4 Pill count
- When `pills_seen` arrives, set `slots.pills_remaining = pills_seen` instead of subtracting.
- A jump up of more than 3 pills counts as a refill (no low-supply alert). A drop larger than the
  dose is logged as a possible double take.
- The low-supply notification is unchanged, but it now uses real counts.

### 3.5 App-facing API
- `DoseOut` gets `verified_by`, `confidence` and `needs_confirmation`.
- New: `POST /doses/{id}/confirm` (the patient confirms or rejects a flagged camera take).
- New notification type `dose_unconfirmed` ("Did you take your Glucophage?"). It needs the
  notification type CHECK extended in the same migration.
- Caregiver views show the same fields (read-only).
- Flutter (`integrated-v1`): a "verified by camera" badge, and a confirm prompt on flagged doses.

### 3.6 Tests
- Unit: each row of the matching table, the threshold boundary, the fallback timer, refill and
  double-take detection, and validation (confidence on a non-camera type is rejected).
- Integration: resending a camera batch stays idempotent; `shadow` mode doesn't change dose status.
- `bottle_sim.py`: add `take --camera [--confidence 0.6]` and `--no-pill` for demos.
- Keep the 95% coverage gate.

## 4. Option B: the server runs the model (only if the bottle can't)

Everything in Option A, plus:

1. **Upload:** `POST /device-api/snapshots` takes a multipart JPEG (≤ 200 KB, `image/jpeg` only)
   with the same `X-Device-Serial` / `X-Device-Secret` auth. It's rate limited (e.g. 20/min per
   bottle) and returns `202` with a `snapshot_id`.
2. **Storage:** files go on disk (`/data/snapshots/<device>/<date>/<id>.jpg`) or object storage,
   never in Postgres. New table `device_snapshots`:
   - `id`, `device_id`, `slot_number`, `captured_at`;
   - `path`, `sha256`;
   - `status` (`queued` / `done` / `failed`);
   - `result`, `confidence`, `pills_seen`, `model_version`, `dose_id`.
3. **Inference:** a new worker job `classify_snapshots` (APScheduler, advisory lock like the other
   jobs). It loads the model once (OpenCV / YOLOv8n via `onnxruntime`), classifies queued photos
   and writes an internal `pill_removed` / `intake_not_seen` event, so the matching code from
   Option A is reused. Inference never runs inside an API request.
4. **Dependencies:** `onnxruntime`, `opencv-python-headless` and the model file. This makes the
   worker image larger, so the API image can stay slim.
5. **Privacy (Law 151/2020):**
   - photos are health data;
   - aim the camera at the tray only;
   - update the consent text;
   - a retention job deletes photos after 7 days (configurable);
   - only the owner can view a photo (`GET /doses/{id}/snapshot`, optional), never caregivers by default;
   - deleting the account deletes the photos.
6. **Ops:** disk usage alert, failed-inference retry (max 3), and `model_version` stored per result
   so a model upgrade can be compared.

## 5. What does not change
Dose generation, the dose windows (DST included), missed-dose detection, caregivers, auth, pairing,
rate limits and the existing app screens.

## 6. Order of work and rough effort
| Step | Option A | Option B |
|---|---|---|
| Agree the contract with the hardware team (section 2) | 0.5 day | 0.5 day |
| Migration + schemas + constants | 0.5 day | 1 day |
| Matching rules + flag + pill count | 1 day | 1 day |
| Confirm endpoint + notification + DoseOut fields | 0.5 day | 0.5 day |
| Upload endpoint + storage + inference worker + retention | – | 2–3 days |
| Tests + simulator + docs/OpenAPI | 1 day | 1.5 days |
| Flutter badge + confirm prompt | 0.5 day | 0.5 day |
| **Total** | **≈ 4 days** | **≈ 7–8 days** |

Run it in `shadow` mode first, compare camera results with lid events on real use, and switch to
`on` before the demo only if the results match well.
