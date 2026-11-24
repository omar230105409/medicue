# MediCue backend demo (Term 1)

A 10-minute run-through of the full loop: patient, caregiver, smart bottle, missed-dose alert.
Works with the real ESP32 bottle or with the simulator (`scripts/bottle_sim.py`).

## 0. Start everything

```bash
alembic upgrade head                      # always after a git pull
python -m scripts.seed                    # catalog + 3 test bottles; note MC-0001's code and secret
uvicorn app.main:app --reload             # API + Swagger at http://127.0.0.1:8000/docs
python -m app.worker                      # second terminal: dose generation + missed-dose checks
```

## 1. Patient and caregiver (Swagger `/docs`)

1. `POST /api/v1/auth/register` the patient (`timezone: "Africa/Cairo"`, `consent: true`) and a caregiver (`role: 2`).
2. `POST /api/v1/auth/login` as the patient, click **Authorize** and paste the access token.
3. `POST /api/v1/caregivers` with the caregiver's email.

## 2. Medicine, bottle, slot, schedule

1. `GET /api/v1/catalog?q=glucofag` → typo-tolerant search finds Glucophage.
2. `POST /api/v1/medicines` with that `catalog_id`.
3. `POST /api/v1/devices/pair` with `MC-0001` and the 6-digit code printed by the seed script.
4. `PUT /api/v1/devices/{id}/slots/1` with the medicine id and `pills_remaining: 6`.
5. `POST /api/v1/schedules` with a time 2–3 minutes from now (local time) and today's date.
   `GET /api/v1/doses/today` already shows the pending dose.

## 3. The bottle takes the dose

```bash
python -m scripts.bottle_sim --serial MC-0001 --secret <secret> schedule      # what the bottle downloads
python -m scripts.bottle_sim --serial MC-0001 --secret <secret> take --slot 1  # lid opened, pill removed
python -m scripts.bottle_sim --serial MC-0001 --secret <secret> resend --slot 1  # duplicates are ignored
```

`GET /api/v1/doses/today` → `taken`, source `device`. Slot 1 drops to 5 pills, which is the
low-supply limit, so `GET /api/v1/notifications` shows a `low_supply` alert.

## 4. A missed dose alerts the caregiver

1. `PATCH /api/v1/users/me/settings` with `missed_after_min: 30` (the shortest allowed window).
2. Add another schedule time 1 minute from now and do **not** take it.
3. About 30 minutes later the worker marks it `missed` (it checks every 60 s).
4. Patient: `GET /api/v1/notifications` → `dose_missed`.
   Caregiver (log in as them): `GET /api/v1/notifications` → `caregiver_missed`, and
   `GET /api/v1/caregivers/patients/{patient_id}/adherence` shows the drop.

Tip for a short demo: in `psql`, move a pending dose into the past instead of waiting:
`update dose_logs set scheduled_at = now() - interval '2 hours' where id = '<dose id>';`
and the next worker run (≤ 60 s) closes it.

## 5. Offline bottle

Stop sending heartbeats for 30 minutes (or set `last_seen_at` back in `psql`); within 10 minutes
the owner gets a `device_offline` notification.

## What to point out

- Doses are stored in UTC but scheduled in the patient's timezone, DST included.
- Re-sent or out-of-order bottle events never double-count a dose.
- A caregiver only sees patients who added them; anyone else gets 404.
- MediCue gives information only; it does not replace a doctor or pharmacist.
