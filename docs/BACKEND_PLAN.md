# MediCue Backend — Implementation Plan (v2)

> Owner: Backend team (3 devs) · Stack: Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.0 + psycopg 3, Alembic, PostgreSQL 18, APScheduler 3.11, pytest
> Status: **Draft v2 for team approval** · Last updated: 2026-12-09
> Progress: Term 1 is built. Built early from Term 2: phone push (migration 0008, `docs/PUSH.md`), the bottle camera that counts pills from a drawer photo (migrations 0006–0007, `docs/CAMERA_VISION_PLAN.md`) and daily/weekly reports with streaks (no migration). Also built: Google sign-in (migration 0009). Also built this term: offline sync, app snooze and caregiver invite codes (migrations 0010–0011, `docs/OFFLINE_SYNC.md`). Merged from Amr's `computer-vision-0.1`: caregiver consent, where an invite by email waits for the caregiver to accept (migration 0012, `docs/CAREGIVER_CONSENT.md`), the app's Camera test page, the bottle firmware (`firmware/`) and the app's Arabic, settings and reminder screens. Load test done: p95 65 ms at the target load (`docs/LOAD_TEST.md`). Still to do: the chatbot waits for the AI team.
> v2 merges the team design document *MediCue_Backend_API_and_Roadmap* (22 Nov 2026) into this plan. What changed and why is listed in `docs/PLAN_CHANGES_REPORT.md`.
>
> MediCue is an educational assistive monitoring system. Every insight it produces is informational and carries a disclaimer. It never diagnoses.

---

## 0. How to use this document

- **Section 1** sets the scope and dates. **Section 2** holds the locked design decisions with their evidence. Change one only by editing this file in a PR that all three devs approve.
- **Sections 3–7** are the contracts: folder ownership, database, API and domain rules. Code must match them. If code and doc disagree, fix one in the same PR.
- **Section 8** is the roadmap. A phase is done only when its exit checklist is ticked and CI is green.
- **Section 12** lists the questions the team doc left open, with the answer this plan proposes.
- Dev roles:
  - **Dev 1 (API):** routers, Pydantic schemas, validation, OpenAPI docs.
  - **Dev 2 (Data):** `models.py`, Alembic migrations, seed data, query-heavy service functions (dose generation, adherence, catalog search).
  - **Dev 3 (Logic):** security, dose/event/notification logic, background jobs, test harness and coverage.

---

## 1. Scope and dates

The proposal timeline is: design in week 10, prototype in week 11, testing in week 12. The work therefore splits into two terms.

| Term | Dates | Scope |
|---|---|---|
| **Term 1 — prototype** | Week 10 (19–25 Nov) → Week 12 (3–5 Dec 2026) | Auth, profile and settings, medicines and catalog, bottle pairing and slots, schedules, dose generation, bottle device API, missed-dose detection, caregivers, notification feed, adherence, ≥ 95 % test coverage. |
| **Term 2 — full system** | 2nd term (dates to set with the supervisor) | Wearable vitals and falls, side-effect correlation, FCM push (**built early**), prescription chatbot (RAG), daily/weekly reports, weight-verified doses, caregiver invite flow. Also built early, beyond the original scope: camera-verified doses (`docs/CAMERA_VISION_PLAN.md`). |

The Term 1 database is the existing dump **`mydb.sql`** (12 tables). Everything Term 2 needs is added through Alembic migrations on top of it, without changing the Term 1 structure.

---

## 2. Locked design decisions

### D1. Dose window, taken / late / missed

**Evidence.** No standard minute-based definition exists for electronic adherence data; the window should be configurable and stated ([Frontiers in Pharmacology 2024](https://doaj.org/article/cd97f51f1878464e892b3bb51b86d0a6), [PMC7379515](https://pmc.ncbi.nlm.nih.gov/articles/PMC7379515)). Hospital timing policies derived from ISMP give time-critical drugs ±30 min and daily drugs up to ±2 h ([ISMP/ECRI](https://home.ecri.org/blogs/ismp-resources/guidelines-for-timely-administration-of-scheduled-medications-acute), [NSW SESLHD policy](https://www.seslhd.health.nsw.gov.au/sites/default/files/documents/SESLHDPR%20769%20-%20Timely%20Administration%20of%20Medicines.pdf)). Pharmacist guidance: a forgotten dose is skipped once more than half the time to the next dose has passed ([SPS NHS](https://www.sps.nhs.uk/articles/what-should-people-do-if-they-miss-a-dose-of-their-medicine/), [SGH](https://www.sgh.com.sg/patient-care/Medicine/dothiepin/dosage)).

**Decision** (fits the existing `user_settings.missed_after_min` column; no new column needed):

| Term | Value | Rule |
|---|---|---|
| `half_gap` | computed | Half the time to the neighbouring dose of the **same schedule** (previous one for the early edge, next one for the late edge). |
| `window_start` | `scheduled_at − min(60 min, half_gap)` | A slot opening before this is not matched to this dose. |
| `on_time_until` | `scheduled_at + 30 min` | Taken by here → `taken`. |
| `window_end` | `scheduled_at + min(missed_after_min, half_gap)` | `missed_after_min` defaults to **60** (DB default; user can set 30–240). Taken after `on_time_until` and before `window_end` → `late`. |
| Missed | at `window_end` | Still `pending` → `missed` (`source = auto`). Notify the patient and caregivers **within 5 min** (SLA). |

The team doc suggested 15 min for on-time and 30 min before for the early edge. This plan uses 30 min (the ISMP time-critical band) and up to 60 min early, both capped by `half_gap` so a 4×/day schedule never overlaps. **Agree these numbers with the hardware team before Phase 3** (open question Q2/Q3).

- **Snooze (Term 1).** Snooze is handled on the bottle: it re-reminds every `snooze_min` and stops when the window closes. The DB has no snooze state, so the backend does not track it; snooze never counts as taken. The schedule payload sends `max_snoozes: 3` as a constant. Term 2 migration adds tracked snooze (section 5.3).
- **Taken after `window_end`.** The event is stored unmatched; the dose stays `missed`. Term 2 adds a `double_dose_risk` notification.
- **Late-arriving offline event.** If a batched event's `occurred_at` falls inside the window of a dose already marked `missed`, the dose is corrected to `taken`/`late`. The `dose_missed` notifications stay in the feed (they were true at the time) but the app shows the corrected status from `/doses`.

### D2. Background jobs

**Evidence.** APScheduler 4.0 is still alpha and not for production ([4.0.0a6](https://newreleases.io/project/pypi/APScheduler/release/4.0.0a6)). A scheduler started in the FastAPI lifespan runs once per uvicorn worker ([FastAPI #10603](https://github.com/tiangolo/fastapi/discussions/10603)); sharing a persistent job store between processes causes duplicate runs ([APScheduler 3.x FAQ](https://apscheduler.readthedocs.io/en/3.x/faq.html)). The team doc itself notes the scheduler must run once.

**Decision.**
1. **APScheduler 3.11.x** `BlockingScheduler` in its own process (`app/worker.py`), in-memory job store, jobs defined in `app/jobs.py` (`JOBS` registry).
2. Jobs run in a **separate worker process** (`python -m app.worker`, its own Docker service). For quick local runs only, `RUN_SCHEDULER_IN_API=true` lets `main.py` start them, and uvicorn must then run with one worker.
3. Every job takes `pg_try_advisory_xact_lock(<job id>)` first and skips if another process holds it.
4. Every job is idempotent: `INSERT … ON CONFLICT DO NOTHING` for doses, `UPDATE … WHERE status = 'pending' … RETURNING` for missed doses, and fixed text ids for notifications. Running a job twice never double-alerts.
5. Each job opens its own session (`SessionLocal()`), never `get_db`.

| Job | Interval | Term | Purpose |
|---|---|---|---|
| `generate_pending_doses` | at start + hourly, and right after any schedule change | 1 | Pending doses for today and tomorrow in each user's timezone. |
| `mark_missed_doses` | **60 s** | 1 | `pending` past `window_end` → `missed`; notify patient + caregivers. Detection + notification ≈ 60–90 s. |
| `notify_device_offline` | 10 min | 1 | `last_seen_at` older than 30 min → `device_offline` (once per device per day). |
| `fall_watchdog` | 15 s | 2 | Escalate a detected fall with no follow-up after `confirm_timeout + 30 s`. |
| `baseline_refresh` | hourly | 2 | Recompute vital baselines. |
| `daily_reports` | 15 min | 2 | Evening summary at local 21:00; finalize at 00:15. |
| `retention` | daily | 2 | Downsample raw vitals older than 90 days. |

### D3. Abnormal vitals and side-effect correlation (Term 2)

**Evidence.**
- Trial safety protocols flag drug-related tachycardia as **an absolute cut-off plus a change from baseline** (HR > 100 bpm **and** ≥ +10 bpm; HR < 50 **and** ≥ −10 bpm) ([centanafadine SAP](https://cdn.clinicaltrials.gov/large-docs/49/NCT03605849/SAP_001.pdf), [mirabegron protocol](https://cdn.clinicaltrials.gov/large-docs/14/NCT02216214/Prot_000.pdf)).
- Fever in older adults (IDSA): single oral > 37.8 °C, repeated > 37.2 °C, or **> 1.1 °C over baseline** ([PMC5022369](https://pmc.ncbi.nlm.nih.gov/articles/PMC5022369), [IDSA](https://pubmed.ncbi.nlm.nih.gov/19278394/)).
- NEWS2 red bands: pulse ≤ 40 or ≥ 131; SpO₂ ≤ 91 % ([RCP NEWS2](https://www.rcp.ac.uk/media/a4ibkkbf/news2-final-report_0_0.pdf), [NWAS](https://www.nwas.nhs.uk/publications/news2-national-early-warning-score)).
- Oral Tmax medians are often 1–4 h with individual ranges up to ~8 h ([PMC6220931](https://pmc.ncbi.nlm.nih.gov/articles/PMC6220931/table/cpt1023-tbl-0002), [ABC of PK](https://pressbooks.openeducationalberta.ca/abcofpkpd/chapter/t-max/)).
- Wrist PPG (MAX30102 class) is fine for HR trends, but wrist SpO₂ is often unreliable and motion artifacts sit in the HR band ([U Toronto](https://www.cs.toronto.edu/~mgabel/papers/WristSense2021_WristO2%20-%20camera.pdf), [arXiv 1906.07545](https://arxiv.org/pdf/1906.07545.pdf)). The MAX30205 on the wrist reads **skin** temperature.

**Decision.** A reading counts only when it crosses an **absolute limit AND** moves from the patient's **personal baseline** (median of the last 7 days of good-quality readings, ≥ 50 readings; population defaults until then).

| Effect | Absolute limit | And change from baseline |
|---|---|---|
| `hr_up` | HR > 100 bpm | ≥ +15 bpm |
| `hr_down` | HR < 50 bpm | ≥ −10 bpm |
| `temp_up` | calibrated ≥ 37.8 °C | **or** ≥ +1.1 °C |
| `spo2_down` | SpO₂ ≤ 93 % | ≥ −3 points |

- **Critical, regardless of medication:** HR ≤ 40 or ≥ 131; SpO₂ ≤ 91 %; calibrated temp ≤ 35.0 or ≥ 39.1 °C.
- **Noise controls:** must persist ≥ 2 readings over ≥ 2 min; readings with `signal_quality < 50` or high motion are stored but ignored; same alert type at most once per 30 min.
- **Active window per medicine:** `onset_min` / `window_max_min` per side-effect rule, default **30 min → 6 h** after a `taken`/`late` dose.
- Correlation uses `recorded_at` / `occurred_at`, never arrival time. A late-synced dose triggers a re-scan of vitals already stored in its window.
- Wording always says "possible" and ends with: *"MediCue is not a diagnostic tool. Contact your doctor or pharmacist about any concern; call emergency services for severe symptoms."*

### D4. Falls (Term 2)

The wearable runs a **45 s** "Are you OK?" countdown (typical range 30–60 s: [freeCodeCamp](https://www.freecodecamp.org/news/how-wearable-iot-enables-real-time-fall-detection-and-alerts/), [Apple](https://support.apple.com/en-vn/HT208944)). The backend receives `detected`, then `cancelled` or `emergency`. `emergency` alerts every caregiver at once, ignoring quiet hours. A `detected` with no follow-up after timeout + 30 s is escalated by `fall_watchdog`.

### D5. Other locked choices

| Topic | Decision | Source of decision |
|---|---|---|
| Database | Restore `mydb.sql` with **psql 18**. `models.py` mirrors it column for column; never run `Base.metadata.create_all()` on it. | Team doc |
| Migrations | Alembic, **baseline revision 0001 = the dump** (`alembic stamp 0001` after restore). Every later change is a migration. | This plan |
| DB access | **Synchronous** SQLAlchemy 2.0 + psycopg 3 (`postgresql+psycopg://`), sync `def` routes, `TestClient`. Simpler for a two-week prototype; psycopg 3 supports async if Term 2 load needs it. | Team doc (replaces the async/asyncpg choice in v1) |
| IDs / time | UUID (`gen_random_uuid()`), except `medicine_catalog` (serial) and `notifications` (text key). All timestamps `timestamptz` in UTC; schedule times are `"HH:MM"` in `users.timezone` (IANA name, e.g. `Africa/Cairo`). | Team doc |
| Passwords | **`pwdlib[bcrypt]`** (bcrypt, as the team chose), not `passlib`: passlib is unmaintained and breaks with bcrypt ≥ 4.1. | This plan |
| User tokens | JWT access **30 min** (HS256, PyJWT), refresh **14 days**, opaque, stored as SHA-256, rotated on every use. Reusing a revoked refresh token revokes all of that user's refresh tokens. | Team doc + reuse rule from v1 |
| Roles | `users.role` smallint: **0 = admin, 1 = patient (default), 2 = caregiver**. Role picks the app's home screen; access to a patient's data always requires a `caregivers` row. | Answers team Q1 |
| Bottle auth | Headers `X-Device-Serial` + `X-Device-Secret`; secret checked against `device_secret_hash` (SHA-256 of a 32-byte random secret) with `hmac.compare_digest`. HTTPS when deployed. | Team doc |
| Bottle sync | Bottle polls `GET /device-api/schedule` after boot and every 5 min, keeps the next 24 h locally, batches events while offline. No MQTT. | Team doc |
| Device clocks | Bottle sets its clock from NTP or from `server_time` in the schedule response. Events more than 5 min in the future or older than 7 days → rejected per item. | This plan |
| Idempotency | Bottle events: unique `(device_id, slot_number, type, occurred_at)` (made `NULLS NOT DISTINCT`, section 4.2). Notifications: fixed text id. Doses: unique `(schedule_id, scheduled_at)`. | Team doc |
| Errors | FastAPI default `{"detail": "…"}` plus a stable `"code"` (e.g. `SLOT_OCCUPIED`) for the Flutter team. Services raise domain exceptions (`NotFound`, `Conflict`, `Forbidden`) that one handler in `main.py` maps to HTTP, so jobs can call services too. | Merge |
| Not yours | Another user's item → **404**. Caregiver route for a patient you are not linked to → **404** as well, so patient ids are not confirmed. | This plan (team doc used 403 for caregivers) |
| Offline app sync | List endpoints accept `?updated_since=` once Term 2 adds `updated_at`; Term 1 app reloads `/doses/today` and `/notifications` every minute while open. | Merge |
| Phone reminders | Term 1: Flutter schedules local reminders (`flutter_local_notifications`) from `GET /doses/today`. Term 2: FCM push via `push_tokens`. | Team doc |
| Privacy | Health data under Egypt's **Personal Data Protection Law No. 151/2020**: hashes only for secrets, no secrets in responses, consent timestamp, account deletion, no health data in logs. | Team doc |
| Rate limits | `slowapi`: login 5/min/IP, device API 120/min/device, chat 20/min/user (Term 2). | This plan |

---

## 3. Project structure and ownership

The team agreed structure is kept, with four additions marked **+**.

```
medicue_backend/
├─ .env.example  .gitignore  README.md
├─ pyproject.toml + requirements.lock     + (replaces the UTF-16 requirements.txt)
├─ docker-compose.yml  Dockerfile          + db (postgres:18), api, worker
├─ alembic.ini  alembic/versions/          + 0001_baseline, 0002_term1_fixes, …       [Dev 2]
├─ app/
│  ├─ main.py           app, routers under /api/v1, CORS, /health, error handlers
│  ├─ config.py         settings from .env
│  ├─ database.py       engine, SessionLocal, Base                                   [Dev 2]
│  ├─ models.py         the 12 models (split into a package in Term 2)              [Dev 2]
│  ├─ exceptions.py  +  NotFound, Conflict, Forbidden, DeviceAuthError              [Dev 3]
│  ├─ jobs.py        +  job functions + advisory-lock wrapper                       [Dev 3]
│  ├─ worker.py      +  starts the scheduler (python -m app.worker)                 [Dev 3]
│  ├─ core/             security.py, deps.py                                         [Dev 3]
│  ├─ schemas/          auth user medicine device schedule dose device_api caregiver notification   [Dev 1]
│  ├─ services/         auth user medicine device schedule dose event caregiver notification
│  │                    [Dev 3: auth, dose, event, notification · Dev 2: medicine (catalog search), schedule generation, adherence queries]
│  └─ routers/          auth users medicine devices schedules doses device_api caregivers notifications  [Dev 1]
├─ scripts/          +  seed.py (catalog, test bottles + slots + secrets + pairing codes), bottle_sim.py
└─ tests/               conftest.py + one file per area (section 9)
```

**Layer rules:** routers get the user/device from `core/deps.py`, call one service function, return a schema; no SQL in routers. Services hold the logic and queries and raise domain exceptions (not `HTTPException`). Never return a model with secret fields.

**Parallel-work rule:** at the start of each phase, Dev 1 merges the schemas and Dev 2 merges models + service function signatures (stubs are fine), so Dev 3 can write logic and tests the same day.

Term 2 adds `services/vitals_service.py`, `baseline_service.py`, `correlation_service.py`, `fall_service.py`, `report_service.py`, `chat/` (protocol + mock + LangChain adapter), `integrations/push.py`, and matching routers/schemas.

---

## 4. Database

### 4.1 Baseline: `mydb.sql` (Term 1, 12 tables)

| Table | Columns (abridged) | Keys and checks |
|---|---|---|
| `users` | id, email, password_hash, full_name, timezone (default `'UTC'`), role smallint (0/1/2, default 1), phone_number, created_at | unique email |
| `user_settings` | user_id PK, snooze_min=10, missed_after_min=60, low_supply_pills=5, buzzer=true, led_color='blue', quiet_hours_start/end | created on register |
| `refresh_tokens` | id, user_id, token_hash, expires_at, revoked_at | unique token_hash; cascade |
| `devices` | id, serial_number, owner_id (SET NULL), name='My bottle', firmware_version, last_seen_at, device_secret_hash, pairing_code_hash, created_at | unique serial_number |
| `slots` | id, device_id, slot_number ≥ 1, medicine_id NULL, pills_remaining ≥ 0 | unique (device_id, slot_number) |
| `medicine_catalog` | id serial, name, generic_name, strength, form, uses, warnings | trigram indexes on name, generic_name (pg_trgm) |
| `medicines` | id, user_id, catalog_id NULL, name, pills_amount_taken > 0, notes | cascade from users |
| `schedules` | id, medicine_id, slot_id, times jsonb, days_of_week jsonb (1 = Mon), start_date, end_date ≥ start, every_n_days ≥ 1, is_active | cascade from medicines and slots |
| `dose_logs` | id, schedule_id, scheduled_at, taken_at, status (pending/taken/missed/skipped/late), source (device/app/auto) | unique (schedule_id, scheduled_at) |
| `schedule_events` | id, device_id, slot_number NULL, type (slot_opened/slot_closed/reminder_started/reminder_ignored/sensor_error), occurred_at, matched_dose_id NULL, schedule_id NULL | unique (device_id, slot_number, type, occurred_at) |
| `caregivers` | id, patient_id, caregiver_id (≠ patient), notify_on_missed=true | unique (patient_id, caregiver_id) |
| `notifications` | id text (dedup key), user_id, type, created_at, read_at, medicine_name, slot_number, scheduled_at, patient_id NULL | type check: dose_due, dose_missed, low_supply, device_offline, caregiver_missed |

### 4.2 Migration 0002 — Term 1 fixes (small, needed for correctness)

These close gaps found while reviewing the dump design (details in the change report):

1. **Keep dose history when a medicine or schedule is removed.** `schedules` and `dose_logs` cascade-delete today, so deleting a medicine erases its adherence history. Add `medicines.is_active` and `medicines.archived_at`; `DELETE /medicines/{id}` and `DELETE /schedules/{id}` **archive** (set inactive, delete future `pending` doses) instead of deleting rows. A hard delete happens only through `DELETE /users/me`.
2. **Unpairing a bottle must clear it.** On unpair, set every slot's `medicine_id = NULL`, `pills_remaining = 0`, deactivate schedules on those slots and delete their future pending doses. Otherwise the next owner of that bottle receives the previous owner's doses. (Service logic, no schema change.)
3. **`schedule_events` duplicate key with NULL slot.** NULLs count as distinct in a unique constraint, so a resent `sensor_error` without a slot is stored twice. Recreate the constraint with `NULLS NOT DISTINCT` (PostgreSQL 15+).
4. **Consent.** `users.consent_accepted_at timestamptz NULL`; register requires `consent: true` (Law 151/2020).
5. **Recommended, needs hardware agreement (Q6):** `schedule_events.weight_grams numeric NULL`. The bottle checks the weight drop locally before sending `slot_opened` and also reports the measured drop, so the backend can flag a double dose (drop ≈ 2 × expected) and report how many doses were weight-verified (proposal metric ≥ 90 %).

### 4.3 Migrations: built and planned

Migrations 0001–0008 exist. The rest of Term 2 takes the next free numbers in the order it is built; the numbers below are the planned order, not reserved.

| Migration | Status | Adds |
|---|---|---|
| 0001 baseline | built | The `mydb.sql` dump (12 tables) |
| 0002 Term 1 fixes | built | Section 4.2 |
| 0003 pairing attempts | built | `devices.pairing_failed_attempts`: after a few wrong pairing codes the code is cancelled and the bottle must show a new one |
| 0004 row-level security | built | RLS on every table, so Supabase's public API exposes no data |
| 0005 password reset | built | `password_reset_codes` (hashed 6-digit codes, expiry, attempts) |
| 0006–0007 camera | built | `device_snapshots`, `camera_readings`; dose `verified_by`, `confidence`, `needs_confirmation`; camera notification types incl. `possible_double_dose`; `notifications.details jsonb`; `users.photo_consent_at`; `devices.camera_enabled`, `hardware_version`. See `docs/CAMERA_VISION_PLAN.md`. |
| 0008 push | built | `push_tokens` (user_id, token unique, platform, created_at) and `notifications.pushed_at`. See `docs/PUSH.md`. |
| 0009 Google sign-in | built | `users.google_sub` (text, unique): the Google account linked to the user (`POST /auth/google`) |
| — reports | built, no table | Daily/weekly reports and streaks are computed from `dose_logs` on each request (`app/services/report_service.py`), so they never go stale. A `daily_reports` table is only needed if an evening summary push is added. |
| 0010 sync + snooze | built | `updated_at` on medicines, schedules, dose_logs (trigger, only on real changes); `sync_deletions` (deleted doses, filled by a trigger, kept 30 days); `dose_logs.snooze_count`, `snoozed_until`, `client_event_id` unique. See `docs/OFFLINE_SYNC.md`. |
| 0011 caregiver invites | built | `caregiver_invites` (patient_id, code_hash unique, expires_at, used_at, used_by): one-time 48-hour codes. A code link starts accepted (typing the code is the caregiver's consent). |
| 0012 caregiver consent | built | `caregivers.status` ('pending' / 'accepted'), `created_at`, `accepted_at`; notification types `caregiver_invite`, `caregiver_accepted`. Adding by email now starts 'pending' until the caregiver accepts (`docs/CAREGIVER_CONSENT.md`); existing links became 'accepted'. |
| 0013 slot positions | built | `devices.slot_positions` (jsonb, null until marked): where the four slots of the printed drawer are in the bottle's photos. Cleared when the bottle is paired or unpaired. |
| next: wearable | planned | `devices.type` (`bottle`/`wearable`, default `bottle`); `vital_readings` (patient_id, device_id, recorded_at, received_at, heart_rate, spo2, temperature_c, signal_quality, motion; unique (device_id, recorded_at); index (patient_id, recorded_at desc)); `fall_events` (patient_id, device_id, status detected/cancelled/emergency/escalated, detected_at, resolved_at, confirm_timeout_s; unique (device_id, detected_at)); `wearable_settings` on `user_settings` (fall_confirm_timeout_s=45) |
| 0013 vitals engine | planned | `vital_baselines` (patient_id, vital, median, mad, sample_count, computed_at); `vital_aggregates` (5-min buckets); vital thresholds on `user_settings` (hr_high=100, hr_low=50, hr_up_delta=15, hr_down_delta=10, temp_high=37.8, temp_delta=1.1, spo2_low=93, spo2_delta=3) |
| 0014 side effects | planned | `side_effect_rules` (catalog_id or medicine_id, effect_type hr_up/hr_down/temp_up/spo2_down, onset_min=30, window_max_min=360); `insights` (patient_id, effect_type, dose_log_ids uuid[], medicine_ids uuid[], episode_start/end, observed jsonb, disclaimer; unique (patient_id, effect_type, episode_start)) |
| 0015 notifications v2 | planned | New types: `fall_detected`, `fall_emergency`, `abnormal_vital`, `possible_side_effect`, `dose_corrected`; column `severity` (info/warning/critical). `pushed_at` (0008), `details jsonb` (0007) and `possible_double_dose` (0006) already exist. |
| 0016 chat | planned | `prescriptions` (patient_id, medicine_id, prescriber_name, instructions, start/end, document_text); `chat_messages` (patient_id, role, content, context_snapshot jsonb, created_at). The vector store belongs to the AI team. |

---

## 5. REST API (`/api/v1`)

Conventions: JSON; app auth `Authorization: Bearer <access>`; bottle auth `X-Device-Serial` + `X-Device-Secret`; times are UTC ISO 8601, schedule times `"HH:MM"` local; errors `{"detail", "code"}`; status codes 200/201/204/400/401/403/404/409/422/500.

### 5.1 Term 1 — app

| Area | Endpoints |
|---|---|
| Auth | `POST /auth/register` (creates user_settings, requires consent) · `POST /auth/login` · `POST /auth/refresh` (rotates) · `POST /auth/logout` · `POST /auth/forgot-password` (emails a 6-digit code via Brevo, always 202) · `POST /auth/reset-password` (code + new password, logs out everywhere) · `POST /auth/google` (Google ID token; links to an existing email account only after its password is entered, or creates the account when role + consent are sent) |
| Profile | `GET /users/me` · `PATCH /users/me` (name, timezone, phone) · `DELETE /users/me` · `GET /users/me/settings` · `PUT /users/me/settings` |
| Catalog | `GET /catalog?q=` (pg_trgm, limit 20) |
| Medicines | `POST /medicines` · `GET /medicines` · `GET /medicines/{id}` · `PATCH /medicines/{id}` · `DELETE /medicines/{id}` (archives) |
| Devices | `POST /devices/pair` · `GET /devices` · `GET /devices/{id}` (with `is_online`) · `PATCH /devices/{id}` (rename) · `DELETE /devices/{id}` (unpair + clear slots) |
| Slots | `GET /devices/{id}/slots` · `PUT /devices/{id}/slots/{slot_number}` (assign or empty) · `PATCH /devices/{id}/slots/{slot_number}/refill` |
| Schedules | `POST /schedules` · `GET /schedules?active_only=` · `GET /schedules/{id}` · `PATCH /schedules/{id}` · `DELETE /schedules/{id}` (archives) |
| Doses | `GET /doses/today` · `GET /doses?from=&to=&status=` · `POST /doses/{id}/take` · `POST /doses/{id}/skip` · `GET /doses/adherence?from=&to=` |
| Caregivers | `POST /caregivers` (patient adds by email) · `GET /caregivers` · `GET /caregivers/patients` · `PATCH /caregivers/{link_id}` · `DELETE /caregivers/{link_id}` · `GET /caregivers/patients/{patient_id}/doses` · `GET /caregivers/patients/{patient_id}/adherence` |
| Notifications | `GET /notifications?unread_only=` · `POST /notifications/{id}/read` · `POST /notifications/read-all` |
| Ops | `GET /health` |

Keep the catalog at `/catalog` so it never clashes with `/medicines/{id}`.

### 5.2 Term 1 — bottle (`/device-api`)

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/device-api/schedule` | `server_time`, settings (buzzer, led_color, snooze_min, max_snoozes, quiet hours) and pending doses for the next 24 h: `dose_id`, `slot_number`, `scheduled_at`, `pills`, `window_end` |
| POST | `/device-api/events` | Batch of events → `{saved, duplicates, rejected, matched_dose_ids}` |
| POST | `/device-api/heartbeat` | `firmware_version` → updates `last_seen_at`; 204 |

Pairing: the seed script registers each bottle (serial, hashed secret, hashed pairing code, slot rows); the secret is flashed into firmware; the OLED shows the pairing code; the app calls `POST /devices/pair`; the backend sets `owner_id` and clears `pairing_code_hash`.

### 5.3 Term 2 additions

| Area | Endpoints |
|---|---|
| Push | `POST /users/me/push-tokens` · `DELETE /users/me/push-tokens/{token}` · `POST /users/me/push-test` (built; docs/PUSH.md) |
| Wearable (device auth) | `GET /device-api/wearable/config` · `POST /device-api/vitals` (batch ≤ 120) · `POST /device-api/falls` |
| Vitals | `GET /vitals?from=&to=&resolution=raw|5m|1h` · `GET /vitals/latest` · `GET /vitals/baseline` · caregiver versions under `/caregivers/patients/{patient_id}/…` |
| Insights and falls | `GET /insights` · `GET /falls` (+ caregiver versions) |
| Side-effect rules | `GET|POST|DELETE /medicines/{id}/side-effects` |
| Snooze from app (**built**) | `POST /doses/{id}/snooze` · `take`/`skip`/`snooze` accept `client_event_id`; `take` accepts `taken_at` for offline taps |
| Reports (**built**) | `GET /reports/daily?date=` · `GET /reports?from=&to=` · `GET /reports/weekly?week=` (ISO week, e.g. `2026-W48`) · `GET /doses/streak` · caregiver versions under `/caregivers/patients/{patient_id}/reports…` and `/streak` |
| Prescriptions | `GET|POST /prescriptions` · `GET|PATCH|DELETE /prescriptions/{id}` |
| Chat | `POST /chat/query` · `GET /chat/history` · `DELETE /chat/history` |
| Caregiver invites (**built**) | `POST /caregivers/invites` · `DELETE /caregivers/invites` · `POST /caregivers/accept` |
| Offline sync (**built**) | `GET /sync?since=` (see `docs/OFFLINE_SYNC.md`) |
| Admin | `POST /admin/devices` (provision, returns secret once) · catalog import |

---

## 6. Domain rules

### 6.1 Which days a schedule runs — `is_due_on(schedule, date)`
True only when: `is_active`; `start_date ≤ date` and (`end_date` is null or `date ≤ end_date`); `date.isoweekday()` in `days_of_week`; `(date − start_date).days % every_n_days == 0`.

### 6.2 Local time → UTC
Combine each `"HH:MM"` with the date in `ZoneInfo(user.timezone)`, convert to UTC. Example: 08:00 on 26 Nov in Africa/Cairo → `2026-11-26T06:00:00Z`. **Egypt observes daylight saving time again (since 2023)**, so handle the spring-forward gap (a time that does not exist → move forward to the first valid minute) and the autumn overlap (a time that occurs twice → use the first, `fold=0`). Tests cover both.

### 6.3 Dose generation and schedule edits
- `generate_pending_doses(from, to)` inserts with `ON CONFLICT DO NOTHING`.
- After **create** or **update** of a schedule: delete that schedule's future `pending` doses, then regenerate today and tomorrow so the bottle and app see the change at once.
- Changing `users.timezone` regenerates future pending doses of all the user's schedules.

### 6.4 Bottle event → dose matching (`event_service.match_event_to_dose`)
1. Only `slot_opened` confirms a dose. Find `pending` doses of schedules on that device + slot whose window (D1) contains `occurred_at`; the nearest `scheduled_at` wins.
2. Found → `taken` if `occurred_at ≤ scheduled_at + 30 min`, else `late`; `taken_at = occurred_at`; `source = device`; store `matched_dose_id` and `schedule_id` on the event; `decrement_pills(slot, pills_amount_taken)` (never below 0), then check low supply.
3. Not found → event stored unmatched (extra opening).
4. Duplicate (unique key hit) → counted in `duplicates`, no side effects.
5. With `weight_grams` (migration 0002 item 5): drop ≈ 2 × expected → `double_dose` notification (Term 2 type).

### 6.5 Taking or skipping from the app
`POST /doses/{id}/take` (`source = app`) uses the same taken/late rule and decrements pills only if the medicine sits in a slot. Taking a `missed` dose is allowed only inside its window (late sync); otherwise 409 `DOSE_WINDOW_CLOSED`. `skip` sets `skipped`.

### 6.6 Notifications (Term 1)

| Type | To | When | Id |
|---|---|---|---|
| `dose_due` | patient | dose becomes due (optional for the prototype, Q7) | `dose_due:<dose_id>` |
| `dose_missed` | patient | dose becomes missed | `dose_missed:<dose_id>` |
| `caregiver_missed` | each caregiver with `notify_on_missed` | dose becomes missed | `caregiver_missed:<dose_id>:<caregiver_id>` |
| `low_supply` | patient | `pills_remaining ≤ low_supply_pills` | `low_supply:<slot_id>:<YYYY-MM-DD>` |
| `low_supply` | patient | the camera sees 0 or 1 pills in a slot (`CAMERA_VISION_PLAN.md` section 4) | `low_supply:strip:<slot_id>:<YYYY-MM-DD>` |
| `device_offline` | owner | `last_seen_at` > 30 min | `device_offline:<device_id>:<YYYY-MM-DD>` |

`is_online` = seen in the last 10 min. Quiet hours silence the bottle buzzer only; the feed always records. Phone push is built (migration 0008, `docs/PUSH.md`); Term 2 adds severity (section 4.3, 0015).

### 6.7 Adherence
- `adherence % = (taken + late) / (taken + late + missed + skipped) × 100`, `pending` excluded.
- Also return `on_time %` = taken / same denominator (timing-based measures run lower than count-based ones, so show both: [Frontiers 2024](https://doaj.org/article/cd97f51f1878464e892b3bb51b86d0a6)).
- No closed doses in the range → `total = 0` and `adherence_percent = null` (not 0, which would read as "took nothing").
- Days follow the patient's timezone.

### 6.8 Chat integration contract (Term 2, for the AI team)
```python
class ChatService(Protocol):
    def answer(self, *, question: str, context: PatientContext,
               history: list[ChatTurn]) -> ChatAnswer: ...
```
`PatientContext` = active medicines, prescriptions (with `document_text`), schedules, side-effect rules, last 24 h adherence; never other patients' data. `CHAT_PROVIDER=mock|langchain`; the mock answers deterministically from the prescription list (used in all tests). The backend appends the disclaimer, applies a 30 s timeout, and puts "call emergency services" first when the question mentions emergency symptoms.

---

## 7. Security and privacy
- bcrypt via pwdlib; SHA-256 hashes for refresh tokens, device secrets and pairing codes. Never return `password_hash`, `device_secret_hash` or `pairing_code_hash`.
- Ownership checked in every service; caregiver access only through `ensure_caregiver_of` (404 when not linked).
- Secrets only in `.env`; HTTPS when deployed; no health data or tokens in logs.
- Law 151/2020: consent timestamp at register, `DELETE /users/me` removes all personal data, data stays on our server.
- The app shows: *MediCue gives information only and does not replace a doctor or pharmacist.*

---

## 8. Roadmap

### Term 1 — prototype (dates from the proposal)

**Phase 1 — Foundation (Week 10: 19–25 Nov)**
- **Dev 2:** restore `mydb.sql` (psql 18) in Docker; `database.py`; all 12 models matching the dump; Alembic baseline 0001 + `stamp`; migration 0002 (archive columns, events constraint, consent).
- **Dev 1:** `config.py`, `main.py` (routers, CORS, `/health`, error handler); schemas auth/user; routers auth/users.
- **Dev 3:** `core/security.py`, `core/deps.py`, `exceptions.py`; `auth_service` (register creates settings, refresh rotation + reuse rule); `user_service`; `conftest.py` (test DB from the same dump, transaction rollback per test, fixtures db/client/user/auth_headers/device); CI with coverage report.
- **All:** replace the UTF-16 `requirements.txt` with `pyproject.toml` + lock; Ruff + pre-commit.
- **Done when:** register → login → `GET /users/me` works from `/docs`; refresh reuse revokes; CI green.

**Phase 2 — Medicines, devices, slots, schedules (Week 11, first half)**
- **Dev 2:** catalog search (pg_trgm), `seed.py` (catalog rows, test bottles with slots/secrets/pairing codes), `schedule_service.is_due_on` / `dose_times_for_date` / `generate_pending_doses` SQL.
- **Dev 1:** medicine, device, slot, schedule schemas (HH:MM regex, `end_date ≥ start_date`, Literal types) and routers.
- **Dev 3:** medicine/device services (pairing, unpair clears slots, assign/refill, ownership 404); archive-instead-of-delete; tests incl. DST and every_n_days.
- **Done when:** from `/docs` you add a medicine, pair a test bottle, put the medicine in slot 1 and create a schedule; pending doses for today and tomorrow appear.

**Phase 3 — Doses and the bottle API (Week 11, second half)**
- **Dev 1:** `device_api` and `doses` schemas/routers.
- **Dev 2:** adherence queries; `get_device_schedule` query.
- **Dev 3:** `get_current_device`; `event_service.ingest_events` + matching (6.4); `dose_service.mark_taken/skip/mark_missed`; `jobs.py` + `worker.py` with advisory locks; `scripts/bottle_sim.py` (normal day, offline batch, duplicate resend, extra opening, missed dose).
- **Done when:** the simulator downloads doses, an opening marks the dose taken and lowers pills, a resend is a duplicate, an unanswered dose becomes missed within 60–90 s.

**Phase 4 — Caregivers and notifications (Week 11–12)**
- **Dev 1:** caregiver + notification schemas/routers.
- **Dev 2:** caregiver queries, notification list query (newest first, unread filter).
- **Dev 3:** `caregiver_service` (`ensure_caregiver_of`), `notification_service` (fixed ids), `notify_device_offline` job, low supply.
- **Done when:** a missed dose creates exactly one notification for the patient and one per caregiver with `notify_on_missed`; a non-linked user gets 404 on the patient's data.

**Phase 5 — Testing and hardening (Week 12: 3–5 Dec)**
- Coverage **≥ 95 %** (`pytest --cov=app --cov-branch --cov-fail-under=95`); auth-boundary matrix (every route × logged out / owner / other user / linked caregiver / unlinked caregiver); validation messages; logging; README (install, restore dump, migrate, seed, run api + worker + simulator); demo run with the real bottle or simulator.
- **Done when:** coverage target met and the full demo flow works with no manual fixes.

### Term 2 — full system (dates set at term start)

| Phase | Work | Done when |
|---|---|---|
| T2-1 Push + reports | Push **done** (migration 0008, FCM sender behind an interface, `docs/PUSH.md`). Reports **done** this term: `/reports/daily`, `/reports/weekly`, `/reports`, `/doses/streak` and caregiver versions, computed on request (no table). Left: optional evening summary push | ~~Missed dose arrives as a phone push~~ (done); ~~report matches a hand-checked 7-day fixture~~ (done, `tests/test_reports.py`) |
| T2-2 Wearable | New migration; wearable device auth; vitals batch ingest (bounds HR 20–250, SpO₂ 50–100, temp 25–45), clock correction; falls + `fall_watchdog`; `wearable_sim.py` | Duplicate/out-of-order batches stored once; fall emergency reaches caregivers in < 10 s; silent wearable escalated |
| T2-3 Vitals engine | Migrations 0013–0015; baselines; critical vital alerts; side-effect rules seeded for catalog drugs; correlation engine incl. re-scan | Post-dose HR rise gives one insight; a single spike gives none; re-running the job adds nothing |
| T2-4 Chatbot | Migration 0016; prescriptions CRUD; `ChatService` + mock + context builder + guardrails; AI team plugs in LangChain | Answers only from that patient's prescriptions; switch to the real adapter with one env var |
| T2-5 Sync + hardening (this term) | **Done:** migrations 0010–0011, `GET /sync`, app snooze, offline take time and safe retries, invite codes (`docs/OFFLINE_SYNC.md`). Load test (50 bottles every 10 s + 200 users): p95 65 ms, 0 errors, `docs/LOAD_TEST.md`. OpenAPI export for Flutter already exists (`scripts/export_openapi.py`) | Coverage still ≥ 95 %; load target met |

---

## 9. Testing (≥ 95 %)

| File | Covers |
|---|---|
| `conftest.py` | Test DB `medicue_test` restored from the same dump + migrations; rollback per test; fixtures db, client, user, auth_headers, device, frozen clock (`time-machine`) |
| `test_auth.py` | Register (+ settings row, consent required), duplicate email 409, login ok / wrong password 401, refresh rotation, reuse revokes, logout |
| `test_users.py` | Profile update, timezone change regenerates doses, settings validation, delete account |
| `test_medicines.py` | CRUD, other user's medicine 404, `pills_amount_taken > 0`, archive keeps history, catalog search with a typo |
| `test_devices.py` | Pair right/wrong code, code cleared, unpair clears slots and doses, assign/refill, slot medicine must be yours |
| `test_schedules.py` | Create, `"25:00"` → 422, `is_due_on` weekdays/every_n_days/end_date, Cairo DST gap and overlap, edit regenerates doses |
| `test_doses.py` | No duplicate doses, window maths for 1–4 doses/day, taken/late/missed, late-sync correction, take after window 409, adherence incl. empty range → null |
| `test_device_api.py` | Wrong secret 401, schedule payload, events saved once (incl. NULL slot), event marks dose and lowers pills, future/too-old timestamps rejected |
| `test_caregivers.py` | Add by email, not yourself, unknown email 404, unlinked 404, caregiver sees doses and adherence |
| `test_notifications.py` | Missed dose notifies once per recipient, job re-run adds nothing, low supply once per day, device offline, mark read / read all |
| `test_jobs.py` | Advisory lock skip, missed-dose SLA with frozen clock, generation idempotent |

Unit-test pure logic directly (`is_due_on`, time conversion, window maths, matching, adherence); use `TestClient` for routes. No `# pragma: no cover` except `if TYPE_CHECKING`, `__main__` blocks and the AI team's real adapter.

---

## 10. Interfaces owed to other teams

| Team | Deliverable | When |
|---|---|---|
| Hardware | `/device-api` payloads with examples, header auth, event types, 24 h offline cache, clock rule, window numbers, weight field decision | agree in Phase 2, frozen end of Phase 3 |
| Flutter | `openapi.json`, `{"detail","code"}` error codes, `/doses/today` for local reminders, refresh-every-minute rule; Term 2: push payloads, `updated_since` | draft end of Phase 2, final Phase 5 |
| AI | `ChatService` protocol, `PatientContext`, mock adapter, prescriptions schema | T2-4 |

---

## 11. Risks

| Risk | Mitigation |
|---|---|
| Two-week Term 1 deadline | Term 1 scope is frozen to section 1; Term 2 items wait. |
| Real DB differs from this description | Dev 2 diffs `models.py` against the restored dump in Phase 1; any mismatch is fixed in `models.py`, not the DB. |
| Pills too light for the 100 g load cell | Bottle confirms locally; per-dose weight reported when available; app take as fallback. |
| One load cell for several slots (Q4) | Match by `slot_number` from the reed switch, use the weight only as confirmation. |
| ESP32 clock drift / no time after reboot | NTP or `server_time` sync; reject timestamps > 5 min in the future. |
| Wrist skin temperature ≠ body temperature (Term 2) | Calibration offset from hardware team; rely on change from baseline. |
| Wrist SpO₂ noise (Term 2) | Quality filter, 2-minute persistence. |
| Coverage slips | Coverage report in CI from Phase 1; gate at 95 % from Phase 3. |

---

## 12. Open questions from the team doc — proposed answers

| # | Question | Proposed answer |
|---|---|---|
| Q1 | Meaning of `users.role` 0/1/2 | 0 admin, 1 patient (default), 2 caregiver. Data access still needs a `caregivers` row. |
| Q2 | When is a dose late instead of taken? | More than **30 min** after `scheduled_at` (ISMP time-critical band), until `window_end`. |
| Q3 | How long before/after does an opening count? | From `min(60 min, half gap)` before to `min(missed_after_min, half gap)` after. |
| Q4 | Slots per bottle / one load cell? | Hardware decides; backend supports any count via `slots` rows. With one load cell, the reed switch identifies the slot and the weight confirms removal. |
| Q5 | Catalog dataset and Arabic names? | Needs a team decision. Suggest a curated list of ~50 common chronic-disease drugs (generic + Egyptian brand names, Arabic name column added in 0002 if wanted) rather than a large import, since Term 2 side-effect rules must be written per drug. |
| Q6 | Should the bottle send a weight? | Yes, if the hardware team agrees: check locally, also send `weight_grams` (migration 0002 item 5). |
| Q7 | Is `dose_due` needed as a stored notification? | Not for Term 1: the bottle beeps and the app schedules local reminders. Add it with FCM in T2-1. |

**Still needed from the team:** the `mydb.sql` file itself (not in the repo yet) and the work sheet `MediCue_Backend_Work_Sheet.xlsx`, so owners and status can be synced with this plan.

---

## 13. Sources

- Dose timing: [ISMP/ECRI guidelines](https://home.ecri.org/blogs/ismp-resources/guidelines-for-timely-administration-of-scheduled-medications-acute), [NSW SESLHD policy](https://www.seslhd.health.nsw.gov.au/sites/default/files/documents/SESLHDPR%20769%20-%20Timely%20Administration%20of%20Medicines.pdf), [AHRQ PSNet on the 30-minute rule](https://psnet.ahrq.gov/issue/guidelines-timely-medication-administration-response-cms-30-minute-rule), [SPS NHS](https://www.sps.nhs.uk/articles/what-should-people-do-if-they-miss-a-dose-of-their-medicine/), [SGH](https://www.sgh.com.sg/patient-care/Medicine/dothiepin/dosage), [Medsafe NZ](https://medsafe.govt.nz/profs/PUarticles/June2016/MyPatientsMissedADose.htm)
- Adherence measurement: [Frontiers in Pharmacology 2024](https://doaj.org/article/cd97f51f1878464e892b3bb51b86d0a6), [PMC7379515](https://pmc.ncbi.nlm.nih.gov/articles/PMC7379515)
- Tachycardia criteria: [Centanafadine SAP](https://cdn.clinicaltrials.gov/large-docs/49/NCT03605849/SAP_001.pdf), [Mirabegron protocol](https://cdn.clinicaltrials.gov/large-docs/14/NCT02216214/Prot_000.pdf)
- Fever in older adults: [PMC5022369](https://pmc.ncbi.nlm.nih.gov/articles/PMC5022369), [IDSA 2008 update](https://pubmed.ncbi.nlm.nih.gov/19278394/)
- NEWS2: [RCP report](https://www.rcp.ac.uk/media/a4ibkkbf/news2-final-report_0_0.pdf), [NWAS](https://www.nwas.nhs.uk/publications/news2-national-early-warning-score)
- Tmax: [ABC of PK/PD](https://pressbooks.openeducationalberta.ca/abcofpkpd/chapter/t-max/), [PMC6220931](https://pmc.ncbi.nlm.nih.gov/articles/PMC6220931/table/cpt1023-tbl-0002)
- Wrist sensors: [U Toronto WristO2](https://www.cs.toronto.edu/~mgabel/papers/WristSense2021_WristO2%20-%20camera.pdf), [arXiv 1906.07545](https://arxiv.org/pdf/1906.07545.pdf), [PMC9952291](https://pmc.ncbi.nlm.nih.gov/articles/PMC9952291)
- Falls: [freeCodeCamp](https://www.freecodecamp.org/news/how-wearable-iot-enables-real-time-fall-detection-and-alerts/), [Apple fall detection](https://support.apple.com/en-vn/HT208944)
- Scheduler: [APScheduler 3.x FAQ](https://apscheduler.readthedocs.io/en/3.x/faq.html), [APScheduler 4.0.0a6](https://newreleases.io/project/pypi/APScheduler/release/4.0.0a6), [FastAPI #10603](https://github.com/tiangolo/fastapi/discussions/10603), [advisory-lock caveats](https://appmaster.io/blog/postgresql-advisory-locks-double-processing)
