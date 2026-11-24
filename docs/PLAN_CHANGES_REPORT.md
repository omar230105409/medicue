# Plan v2 — Change Report

**Date:** 2026-11-22
**Inputs compared:** `docs/BACKEND_PLAN.md` v1 and the team document *MediCue_Backend_API_and_Roadmap* (22 Nov 2026), which describes the existing database `mydb.sql`.
**Result:** `docs/BACKEND_PLAN.md` v2.

---

## 1. Summary

The team document changes three big things about the plan:

1. **The deadline is much closer.** The prototype is due in **week 12 (3–5 Dec 2026)**, not in ten weeks. The plan is now split into **Term 1** (bottle + app prototype, by 5 Dec) and **Term 2** (wearable, side effects, push, chatbot, reports).
2. **The database already exists.** `mydb.sql` (PostgreSQL 18, 12 tables) is the source of truth. v1 had designed its own schema; v2 adopts the real one as Alembic baseline `0001` and adds every new table as a later migration.
3. **The team agreed a structure and stack.** v2 adopts it (single `models.py`, `routers/`, sync SQLAlchemy + psycopg 3, bcrypt, `/device-api`, header auth) and keeps only the v1 choices that fix real problems.

The review also found **five correctness gaps** in the team design (section 4) that v2 fixes, mostly in one small migration.

**Counts:** 28 groups of items added from the team doc · 14 v1 items changed to match it · 8 v1 items kept over the doc (need team agreement) · 5 gaps fixed · 7 open questions answered.

---

## 2. Added to the plan from the team document

### Scope and timeline
- Term 1 / Term 2 split with the proposal's dates (week 10: 19–25 Nov, week 11, week 12: 3–5 Dec).
- The phase list and "done when" checks of the team roadmap (Foundation → Medicines/devices/slots/schedules → Doses and bottle API → Caregivers and notifications → Testing).
- "Future — 2nd term" items, now planned as Term 2 phases T2-1 to T2-5.

### Database
- The exact 12 tables and columns of `mydb.sql`, including fields v1 did not have: `users.phone_number`, `users.role` as smallint, `user_settings.led_color` / `buzzer`, `medicines.pills_amount_taken`, `schedule_events` (renamed from `device_events`, with `schedule_id`), notification columns `medicine_name`, `slot_number`, `scheduled_at`, `patient_id`.
- Rules: restore with psql 18; never run `create_all()`; `server_default` in models; CHECK values kept as Python constants and reused in schemas; `UUID(as_uuid=True)` and `JSONB`; `foreign_keys=` on the two `users` relationships.
- Unique keys used for idempotency: `(schedule_id, scheduled_at)`, `(device_id, slot_number, type, occurred_at)`, text notification ids.
- The team's list of database changes needed for Term 2 (device type, vitals, falls, side-effect rules, push tokens, weight, prescriptions, new notification types, consent) — merged into the Term 2 migration list (0003–0011).

### API
- Endpoints v1 did not have: `DELETE /users/me`, `PUT /users/me/settings`, `GET /doses/today`, `GET /doses/adherence`, `GET /devices/{id}`, `PATCH /devices/{id}` (rename), `PUT /devices/{id}/slots/{slot_number}`, `PATCH …/refill`, `GET /schedules?active_only=`, `PATCH /caregivers/{link_id}`, `GET /caregivers/patients/{patient_id}/doses` and `/adherence`.
- Bottle API at `/device-api/schedule`, `/device-api/events`, `/device-api/heartbeat`, with the team's request/response examples (`server_time`, settings block, `{saved, duplicates, matched_dose_ids}`).
- Caregiver added by the patient **by email**.
- Pairing flow: seed script registers bottles, OLED shows the code, `POST /devices/pair`, code cleared after pairing.
- Keep `/catalog` separate from `/medicines/{id}`.
- Error body `{"detail": …}` (v2 adds a `code` field).

### Logic
- `is_due_on` rule (active, date range, weekday, `every_n_days`).
- `"HH:MM"` local → UTC with `zoneinfo`.
- After a schedule create/update: delete future pending doses, regenerate today and tomorrow.
- Bottle offline behaviour: 24 h local cache, events stored with real time and batched, duplicates ignored, poll every few minutes.
- `decrement_pills` never below 0, then low-supply check.
- Adherence formula with `skipped` in the denominator and the divide-by-zero case.
- Notification table: `dose_due`, `dose_missed`, `caregiver_missed`, `low_supply`, `device_offline`, with the team's id formats and the device-offline rule (30 min, once per day; online = seen in 10 min).
- Term 1 delivery: the app refreshes every minute and schedules local phone reminders from `/doses/today`.
- Full service-function list per file (now the per-dev task list in Phase 1–4).

### Security, testing, ops
- Egypt **Personal Data Protection Law No. 151/2020** and the privacy rules that follow from it.
- Never return secret hash fields.
- Per-area test files (`test_auth.py` … `test_notifications.py`) with the team's specific cases (duplicate email 409, `"25:00"` → 422, wrong device secret 401, cannot add yourself as caregiver).
- Separate `medicue_test` database restored from the same dump.
- Seed script contents (catalog rows, test bottles with slots, secrets, pairing codes) and a bottle simulator.
- `.env` variables: `JWT_SECRET`, `JWT_ALGORITHM`, `ACCESS_TOKEN_EXPIRE_MINUTES=30`, `REFRESH_TOKEN_EXPIRE_DAYS=14`, `CORS_ORIGINS`.

---

## 3. v1 items changed to match the team document

| # | v1 said | v2 says | Why |
|---|---|---|---|
| 1 | 10-week roadmap, Phases 0–6 | Term 1 by 5 Dec (5 phases) + Term 2 (5 phases) | Proposal dates |
| 2 | Own schema designed from scratch | `mydb.sql` is the baseline; new tables via migrations | DB already exists |
| 3 | Async SQLAlchemy + asyncpg | **Sync** SQLAlchemy + psycopg 3, `TestClient` | Team choice; simpler under a 2-week deadline; psycopg 3 can go async later |
| 4 | PostgreSQL 16 | PostgreSQL 18 | Dump uses psql 18 `\restrict` lines |
| 5 | Python 3.11 | Python 3.12 | Team choice |
| 6 | `app/api/v1/routers`, `repositories/` layer, models package | Team structure: `routers/`, `services/`, single `models.py` | Team agreement; Dev 2 owns the query-heavy service functions instead of a repository layer |
| 7 | `X-Device-Key: id.secret`, `/iot/bottle/*` | `X-Device-Serial` + `X-Device-Secret`, `/device-api/*` | Matches `devices` table and team doc |
| 8 | `(device_id, seq)` event idempotency | `(device_id, slot_number, type, occurred_at)` | Existing unique key |
| 9 | Notification uuid + severity + dedup_key | Text id is the dedup key; severity arrives in Term 2 migration 0007 | Existing table |
| 10 | Caregiver invite code with pending/active status | Patient adds caregiver by email (Term 1); invite flow optional in Term 2 | No status column in the DB |
| 11 | Access 15 min / refresh 30 days | Access 30 min / refresh 14 days | Team settings |
| 12 | Problem+json errors | `{"detail", "code"}` | Team chose FastAPI default; `code` added for Flutter |
| 13 | Per-schedule `grace_min`, default 120 | `user_settings.missed_after_min` (default 60), capped by half the gap | Existing column |
| 14 | Tracked SNOOZED status on doses | Snooze handled by the bottle in Term 1; tracked in Term 2 (migration 0010) | No snooze state in the DB |

---

## 4. Gaps found in the team design (fixed in v2)

| # | Problem | Effect if not fixed | Fix in v2 |
|---|---|---|---|
| G1 | `schedules` and `dose_logs` cascade-delete from `medicines` | Deleting a medicine erases its dose history and adherence | Archive instead of delete (`medicines.is_active`, `archived_at`; migration 0002) |
| G2 | Unpair only sets `owner_id = NULL` | Slots keep the old owner's medicines; the next owner's bottle downloads the old owner's doses | Unpair clears slots, deactivates their schedules, deletes future pending doses |
| G3 | Unique key on `schedule_events` includes nullable `slot_number` | NULLs count as distinct, so resent `sensor_error` events without a slot are stored twice | Recreate constraint with `NULLS NOT DISTINCT` (migration 0002) |
| G4 | Egypt observes daylight saving time again (since 2023) | 08:00 on a spring-forward day doesn't exist; autumn times occur twice; doses shift or duplicate | Explicit gap/overlap rule (6.2) + tests |
| G5 | Adherence returns 0 when nothing is scheduled | A new patient looks like they took nothing | Return `null` with `total = 0` |

Smaller issues also addressed:
- **passlib** is unmaintained and fails with bcrypt ≥ 4.1 → use `pwdlib[bcrypt]` (still bcrypt).
- **Services raising `HTTPException`** can't be reused by background jobs → domain exceptions mapped to HTTP in one handler.
- **Scheduler in `main.py`** runs once per uvicorn worker → separate worker process plus advisory lock (the team doc already warned about this).
- **Taking a missed dose from the app** had no rule → allowed only inside its window, else 409.
- **Changing timezone** didn't regenerate doses → now it does.
- **Bottle clock** had no rule → NTP or `server_time` sync; reject timestamps > 5 min in the future or > 7 days old.
- **Caregiver 403 vs 404** → 404 for unlinked patients, so patient ids are not confirmed.
- **Consent for Law 151/2020** was listed as "later" → `consent_accepted_at` added in Term 1 (migration 0002).

---

## 5. v1 items kept over the team document (need team agreement)

| Item | Kept because |
|---|---|
| Alembic with the dump as baseline | Term 2 adds ~9 migrations; hand-edited dumps break between three devs |
| Separate worker process for jobs | Avoids duplicate missed-dose alerts when uvicorn runs more than one worker |
| On-time = 30 min (doc: 15) | ISMP band for time-critical drugs; agree with hardware team |
| Early edge = up to 60 min (doc: 30), capped by half the gap | ISMP allows up to 1 h for scheduled meds; cap prevents overlap at 4×/day |
| Half-gap cap on `missed_after_min` | Stops a long setting from overlapping the next dose |
| `on_time %` reported next to adherence % | Timing-based and count-based adherence differ a lot |
| Refresh-token reuse revokes all sessions | Basic token-theft protection; no schema change |
| Recommended `weight_grams` on events | Needed for double-dose detection and the ≥ 90 % verified-dose metric |

All Term 2 decisions from v1 (vital thresholds, side-effect rule, falls, chat contract) are unchanged; they now sit in the Term 2 phases.

---

## 6. Open questions answered

| # | Question | Proposed answer |
|---|---|---|
| Q1 | `users.role` 0/1/2 | 0 admin, 1 patient (default), 2 caregiver |
| Q2 | Late vs taken | Late after 30 min |
| Q3 | Matching window | `min(60 min, half gap)` before → `min(missed_after_min, half gap)` after |
| Q4 | Slots / load cells | Any number of slots; reed switch picks the slot, weight confirms |
| Q5 | Catalog dataset | Curated ~50 chronic-disease drugs, optional Arabic name column — team decision |
| Q6 | Bottle sends weight? | Yes, if hardware agrees (`weight_grams`) |
| Q7 | Store `dose_due`? | Not in Term 1; local reminders + bottle are enough |

---

## 7. What I still need from the team

- **`mydb.sql`** — not in the repo. Phase 1 starts by restoring it and checking `models.py` against it; this report relies on the team document's description of it.
- **`MediCue_Backend_Work_Sheet.xlsx`** — to sync owners and status with the v2 phases.
- Team approval of the items in section 5 and the answers in section 6.
