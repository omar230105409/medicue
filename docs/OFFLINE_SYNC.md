# Offline sync, snooze, safe retries and caregiver invites (for the app team)

Backend side of plan T2-5 (migrations 0010–0011). Full request/response shapes are in `docs/openapi.json`.

## 1. Keeping a local copy in sync: `GET /sync?since=`

1. **First time** (or after `SYNC_TOO_OLD`): load `/medicines`, `/schedules` and `/doses?from=&to=` in full. Remember the moment you started, minus one minute, as `since`.
2. **Every later sync:** `GET /sync?since=<since>`. `since` must include a timezone (e.g. `2026-12-09T10:00:00Z`).
3. Apply the answer:
   - `medicines`, `schedules`, `doses`: **upsert by id**. Archived medicines (`is_active: false`) and stopped schedules (`is_active: false`) are included so you can hide them.
   - `deleted_dose_ids`: delete these doses locally (a schedule was edited or stopped, so its future doses were replaced).
4. Save `next_since` and send it next time. It is two minutes before `server_time` on purpose, so you may get a row twice: upserting makes that harmless.

Errors: `400 SYNC_TOO_OLD` (more than 30 days since the last sync: do step 1 again), `400 SYNC_SINCE_IN_FUTURE` (send `next_since`, not the phone's clock).

## 2. Actions made offline: `client_event_id` and `taken_at`

`POST /doses/{id}/take`, `/skip` and `/snooze` take an optional JSON body. Old calls without a body still work.

| Field | Use |
|---|---|
| `client_event_id` | A random UUID you create **when the user taps**, stored with the queued action. If the request is retried (lost connection), the server sees the same id and answers with the dose as it is, without applying the action twice. Never reuse an id for another dose (`409 CLIENT_EVENT_REUSED`). |
| `taken_at` (take only) | When the user tapped "Taken", if the phone was offline. At most 7 days ago (`400 TAKEN_AT_TOO_OLD`); not in the future (`400 TAKEN_AT_IN_FUTURE`, a few minutes of clock difference are allowed). A dose the server already marked missed is corrected if `taken_at` is inside its window. |

## 3. Snooze: `POST /doses/{id}/snooze`

- Body (optional): `{"minutes": 1..120, "client_event_id": "..."}`. Without `minutes` the user's `snooze_min` setting is used (default 10).
- Only for a **pending** dose whose window has started; at most **3** times. Errors: `409 DOSE_NOT_DUE`, `409 DOSE_WINDOW_CLOSED`, `409 SNOOZE_LIMIT`, `409 DOSE_ALREADY_RECORDED`.
- The answer is the dose with `snooze_count` and `snoozed_until` (never later than `window_end`). Schedule the phone's next reminder for `snoozed_until`. The bottle gets `snoozed_until` too and waits before buzzing again.
- Snoozing doesn't move the window: a snoozed dose that is never taken is still missed at `window_end`.

## 4. Caregiver invite codes

Adding a caregiver by email (`POST /caregivers`) works as before. Invite codes are a second way, where the caregiver opts in themselves:

1. Patient: `POST /caregivers/invites` → `{"code": "ABCD-EFGH", "expires_at": ...}`. Show the code (and a share button). It works **once**, for **48 hours**. Making a new code cancels the old one; `DELETE /caregivers/invites` cancels it.
2. Caregiver: `POST /caregivers/accept` with `{"code": "abcd efgh"}` (case, spaces and dashes don't matter) → `201` with the patient link, like `GET /caregivers/patients`.
3. Errors: `400 INVALID_INVITE` (wrong, used or expired), `400 CANNOT_ADD_SELF`, `409 ALREADY_LINKED` (the code stays usable), `429` after 10 tries a minute.

## 5. Reports (built this term too)

`GET /reports/daily?date=`, `GET /reports/weekly?week=2026-W48`, `GET /reports?from=&to=`, `GET /doses/streak`, and caregiver versions under `/caregivers/patients/{patient_id}/…`. Computed live from the dose history, in the patient's timezone.
