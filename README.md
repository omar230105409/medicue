# MediCue backend

MediCue is a graduation project: a smart pill bottle, a Flutter companion app and (in Term 2) a wearable,
backed by this FastAPI service. The backend stores users, medicines, bottles and their slots, and medication
schedules; it generates the expected doses, receives open/close events from the bottle, marks doses as
taken, late or missed, and notifies the patient and linked caregivers. MediCue is an **educational assistive
monitoring system**: everything it reports is informational, and it never diagnoses.

The full design, API contract and roadmap are in [docs/BACKEND_PLAN.md](docs/BACKEND_PLAN.md); what changed
from the team design document and why is in [docs/PLAN_CHANGES_REPORT.md](docs/PLAN_CHANGES_REPORT.md).

## Tech stack

- Python 3.12+, FastAPI, Pydantic v2, pydantic-settings
- SQLAlchemy 2.0 (synchronous) + psycopg 3, Alembic migrations
- PostgreSQL 18 (`db/mydb.sql` is the team's schema dump; Alembic revision `0001` is that baseline)
- PyJWT + pwdlib[bcrypt] for auth, APScheduler 3.11 for background jobs
- Brevo HTTP API (via httpx) for password reset emails
- pytest + pytest-cov + httpx (`TestClient`) + time-machine; Ruff for lint and format; pre-commit; GitHub Actions

## Project structure ->

```
.
├─ .env.example            settings template (copy to .env)
├─ pyproject.toml          project metadata + Ruff / pytest / coverage config
├─ requirements.txt        runtime dependencies
├─ requirements-vision.txt runtime + numpy / OpenCV / ONNX Runtime (worker, and the API's camera test)
├─ requirements-dev.txt    worker + test/lint dependencies
├─ docker-compose.yml  Dockerfile    db (postgres:18), api, worker
├─ alembic.ini  alembic/versions/    0001 baseline (= db/mydb.sql), 0002 Term 1 fixes, ...
├─ db/mydb.sql             PostgreSQL 18 schema dump (generated; do not hand-edit)
├─ app/
│  ├─ main.py              FastAPI app, routers under /api/v1, CORS, /health, error handlers
│  ├─ config.py            settings read from the environment / .env
│  ├─ database.py          engine, SessionLocal, Base, get_db
│  ├─ models.py            SQLAlchemy models mirroring the dump
│  ├─ constants.py
│  ├─ exceptions.py        domain exceptions (NotFound, Conflict, Forbidden, ...)
│  ├─ jobs.py, worker.py   background jobs and the worker process (python -m app.worker)
│  ├─ core/                security.py, deps.py
│  ├─ schemas/             Pydantic request/response models
│  ├─ services/            business logic and queries (no HTTP here)
│  └─ routers/             HTTP endpoints (one service call per route)
├─ computer_vision/       pill counting from the bottle's drawer photo (runtime for the worker,
│                         synthetic photos, marker sheet, training scripts); see its README.md
├─ scripts/                seed.py, bottle_sim.py
├─ tests/                  conftest.py + one test file per area
├─ docs/                   BACKEND_PLAN.md, PLAN_CHANGES_REPORT.md, CAMERA_VISION_PLAN.md
└─ frontend/               the Flutter app connected to this API (integration-v1 only, see below)
```

Some of these files arrive during Term 1 (see section 8 of the plan); folder ownership is in section 3.

## Local setup

You need Python 3.12 or newer and PostgreSQL 18 (installed locally, or the `db` service from Docker Compose).

**1. Virtual environment and dependencies**

Windows (PowerShell):

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
Copy-Item .env.example .env
```

Linux / macOS:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
```

Then edit `.env`: set `DATABASE_URL` and `TEST_DATABASE_URL` to your PostgreSQL user and password, and set
`JWT_SECRET` to a long random string (for example `python -c "import secrets; print(secrets.token_urlsafe(48))"`).
Never commit `.env`.

**2. Databases**

Create two empty databases, one for development and one for the test suite:

```bash
psql -U postgres -c "CREATE DATABASE medicue;"
psql -U postgres -c "CREATE DATABASE medicue_test;"
```

**3. Schema**

On an empty `medicue` database, let Alembic build everything (revision `0001` loads `db/mydb.sql`):

```bash
alembic upgrade head
```

If you already restored `db/mydb.sql` into `medicue` with psql 18, mark the baseline as applied instead of
running it again, then apply the later migrations:

```bash
alembic stamp 0001
alembic upgrade head
```

You do not need to migrate `medicue_test` by hand: the test session runs `alembic upgrade head` on
`TEST_DATABASE_URL` itself.

**After every `git pull`, run `alembic upgrade head` again.** New migrations add columns the code
expects; skipping this gives 500 errors such as `column devices.pairing_failed_attempts does not exist`
even though the tests pass (they build a fresh test database).

## Run the API

```bash
uvicorn app.main:app --reload
```

- Swagger UI: <http://127.0.0.1:8000/docs>
- Health check: `GET /api/v1/health` (also answered at `/health`, hidden from the docs)
- All app routes live under the `/api/v1` prefix, e.g. `/api/v1/auth/login`; the bottle uses `/device-api`.

Background jobs (missed-dose detection, dose generation, device-offline alerts) run in a separate worker
process; see [Background worker](#background-worker).

## Password reset email (Brevo)

"Forgot password" emails a 6-digit code through [Brevo](https://www.brevo.com) (free plan: 300 emails/day).

| Endpoint | Body | Answer |
|---|---|---|
| `POST /api/v1/auth/forgot-password` | `{"email"}` | always `202 {"message"}`, whether or not the email has an account |
| `POST /api/v1/auth/reset-password` | `{"email", "code", "new_password"}` | `204`; any wrong, expired, used or burnt code gives `400 INVALID_RESET_CODE` |

- The code expires after `PASSWORD_RESET_CODE_MINUTES` (15) and works once; asking again invalidates the
  earlier code. After `PASSWORD_RESET_MAX_ATTEMPTS` (5) wrong guesses the code is burnt.
- At most 3 codes per account per hour (extra requests still answer 202 but send nothing); per IP,
  5 forgot-password and 10 reset-password requests per minute (`429 RATE_LIMITED`).
- A successful reset revokes every refresh token of the account (logged out on every device).
- Only a SHA-256 hash of the code is stored (`password_reset_codes`, migration 0005).

**Without `BREVO_API_KEY` (local development) nothing is sent**: the API logs the email, code included,
at INFO (`... BREVO_API_KEY is not set, so this email was NOT sent ...`). To send real emails:

1. Create a free Brevo account.
2. Verify the sender: *Senders, Domains & Dedicated IPs* > add and confirm the sender email (or
   authenticate your domain).
3. Create an API key: *SMTP & API* > *API Keys* > *Generate a new API key*.
4. Put them in `.env` (never commit the key):

   ```dotenv
   BREVO_API_KEY=xkeysib-...
   EMAIL_FROM=the-verified-sender@example.com
   EMAIL_FROM_NAME=MediCue
   ```

If Brevo refuses an email (bad key, unverified sender) the API logs the error and still answers 202.

## Background worker

Scheduled jobs live in `app/jobs.py` (the `JOBS` registry) and run in their own process:

```bash
python -m app.worker        # uses DATABASE_URL from .env; Ctrl+C (or SIGTERM) stops it gracefully
```

| Job | When | What |
|---|---|---|
| `generate_pending_doses` | at start, then every 60 min | pending doses for today and tomorrow in each patient's timezone |
| `mark_missed_doses` | every 60 s | `pending` doses past their window → `missed` |
| `notify_devices_offline` | every 10 min | `device_offline` for bottles unseen for 30+ min |
| `classify_snapshots` | every 10 s | read queued drawer photos, count pills per slot, apply the camera rules |
| `drawer_fallback` | every 60 s | `CAMERA_MODE=on`: drawer openings with no camera result in 2 min → drawer rule |
| `purge_snapshots` | at start, then hourly | delete photos older than `SNAPSHOT_RETENTION_DAYS` (Law 151/2020) |

Run **one** worker per database. Each run takes a PostgreSQL advisory lock named after the job
(`pg_try_advisory_xact_lock`), so if a second worker is started by mistake it logs
"skipped, another worker holds the lock" instead of doing the work twice. A failing run is rolled back and
logged; the scheduler keeps going. In Docker Compose the `worker` service does this for you.

## Bottle simulator

`scripts/bottle_sim.py` talks to the device API exactly like the ESP32 firmware, so you can test the
bottle flow without hardware. Start the API, run `python -m scripts.seed` once and copy a bottle's
serial (`MC-0001` .. `MC-0003`) and device secret from its output (`--reset-secret MC-0001` prints a new
one). Pair the bottle and add a schedule in the app (or Swagger) so it has doses.

```bash
export BOTTLE_SECRET=<device secret>      # or pass --secret on every call
python -m scripts.bottle_sim --serial MC-0001 schedule                      # settings + doses of the next 24 h
python -m scripts.bottle_sim --serial MC-0001 heartbeat                     # marks the bottle online
python -m scripts.bottle_sim --serial MC-0001 take --slot 1                 # open + close slot 1 now
python -m scripts.bottle_sim --serial MC-0001 take --slot 1 --at 2026-11-26T06:10:00Z
python -m scripts.bottle_sim --serial MC-0001 offline --slot 1 --minutes-ago 30   # late batch upload
python -m scripts.bottle_sim --serial MC-0001 resend --slot 1               # same events twice -> duplicates
python -m scripts.bottle_sim --serial MC-0001 run --every 30 --auto-take    # demo loop, Ctrl+C to stop
```

`--base-url` defaults to `http://127.0.0.1:8000`. `run --auto-take` takes each due dose a random 0–20 min
after its time (by the server's clock); add `--max-loops N` to stop after N polls and `--seed N` for
repeatable delays. The command exits with code 1 and a message on a wrong serial/secret (401), any other
HTTP error, or when the API cannot be reached.

The camera bottle (one drawer, 4 slots, camera on top) is simulated with `drawer`: it sends
`drawer_opened` / `drawer_closed` and uploads one photo. `--strips` draws a synthetic photo (per slot
`pockets/full`, `0` for empty, `:back` for a strip lying foil up); `--image` uploads a real JPEG.
The synthetic photos are drawings, not photos: read them with `VISION_COUNTER=opencv`. The trained
model (`VISION_COUNTER=onnx`) is for real drawer photos and doesn't recognise drawn pills.

```bash
python -m scripts.bottle_sim --serial MC-0001 drawer --strips 10/10,8/8,0,0     # baseline photo
python -m scripts.bottle_sim --serial MC-0001 drawer --strips 10/9,8/8,0,0      # one pill gone from slot 1
python -m scripts.bottle_sim --serial MC-0001 drawer --image drawer.jpg
```

## Bottle camera (computer vision)

The plan is in [docs/CAMERA_VISION_PLAN.md](docs/CAMERA_VISION_PLAN.md); the vision code and how to train and
deploy a model are in [computer_vision/README.md](computer_vision/README.md). In short:

1. `POST /api/v1/device-api/snapshots` stores the photo (local `var/snapshots`, or a private Supabase Storage
   bucket with `STORAGE_BACKEND=supabase`) and queues it. The bottle only sends photos while
   `GET /device-api/schedule` says `camera_active` (camera mode not off, camera on, patient's photo consent).
2. The worker (`classify_snapshots`) aligns the photo with the drawer's ArUco marks, counts full / used blister
   pockets per slot (either side of the strip) and applies the rules: taken and verified by camera, needs
   confirming, wrong slot, strip unreadable, refill, possible double dose, or the drawer rule as fallback.
3. The app reads `verified_by`, `confidence`, `needs_confirmation` on doses, confirms with
   `POST /doses/{id}/confirm`, and shows photos with `GET /doses/{id}/photos` (patient only, 5-minute links).

Settings (see `.env.example`): `CAMERA_MODE` (`off` / `shadow` / `on`), `VISION_COUNTER` (`opencv` baseline or
`onnx` with `VISION_MODEL_PATH`), `CAMERA_CONFIDENCE_MIN`, `SNAPSHOT_RETENTION_DAYS`, `STORAGE_BACKEND` and the
Supabase Storage keys. Start with `shadow` to compare the camera with the drawer rule before switching `on`.
Install the vision packages with `pip install -r requirements-vision.txt` (already included in
`requirements-dev.txt`).

## Tests and coverage

`TEST_DATABASE_URL` must point to the `medicue_test` database.

```bash
pytest                                            # all tests
pytest --cov=app --cov-report=term-missing        # with a coverage report
pytest --cov=app --cov-report=html                # browsable report in htmlcov/
```

Coverage settings (branch coverage, omitted files) are in `pyproject.toml`. The target is ≥ 95 %; CI reports
coverage now and the gate is switched on from Phase 3.

## Lint and format

```bash
ruff check .            # lint
ruff check . --fix      # lint and apply safe fixes
ruff format .           # format
pre-commit install      # once per clone: run Ruff and basic file checks on every commit
pre-commit run --all-files
```

CI runs `ruff check .` and `ruff format --check .`, so run both before pushing.

## Docker Compose

`docker-compose.yml` defines `db` (postgres:18), `api` and `worker`. With a filled-in `.env`:

```bash
docker compose up --build        # start the stack
docker compose up -d db          # only PostgreSQL, if you run the API from your venv
docker compose down              # stop (add -v to also delete the database volume)
```

Check `docker-compose.yml` for the published ports and the database URL the containers use.

## Database on Supabase

The team database is hosted on Supabase (project `jxsxacnphmofawbvgdpt`, region eu-west-1). Supabase is plain
PostgreSQL, so the backend only needs `DATABASE_URL`:

- Use the **Transaction pooler** string from Supabase > Connect (`aws-1-eu-west-1.pooler.supabase.com:6543`,
  user `postgres.jxsxacnphmofawbvgdpt`) for the API and the worker. The Session pooler (port 5432) gives every
  open connection its own database slot, and on the free plan only about 15 fit: the API and worker pools
  alone can fill them, and then requests hang. The backend turns off psycopg's prepared statements when the
  port is 6543, which the transaction pooler needs. Pool sizes are set with `DB_POOL_SIZE` and
  `DB_MAX_OVERFLOW` (see `.env.example`).
- The direct `db.jxsxacnphmofawbvgdpt.supabase.co` host is IPv6-only and most home networks and hosting
  providers can't reach it.
- Use the `postgresql+psycopg://` prefix and add `?sslmode=require`. Percent-encode special characters in the
  password (`@` → `%40`).
- Run migrations (`alembic upgrade head`) through the Session pooler (port 5432): set `DATABASE_URL` with port
  5432 for that one command. Migrations are long transactions with DDL, which Supabase recommends keeping off
  the transaction pooler.
- Migration `0004` turns on row-level security for every table. Supabase exposes the `public` schema through
  its Data API with a public key, so without RLS anyone could read `users`. The backend connects as the table
  owner, which RLS doesn't restrict. Every new table must enable RLS in its own migration; a test checks this.
- Keep `TEST_DATABASE_URL` on a local database: the test suite drops and rebuilds its schema on every run.

## Flutter app (`frontend/`)

On the `integration-v1` branch, `frontend/` holds the Flutter app from
[Medicue_flutter](https://github.com/mohamedneyazy/Medicue_flutter) branch `integrated-v1`, already connected
to this API. It was imported with `git subtree`, so its history is kept. How the app talks to the API is in
[frontend/INTEGRATION.md](frontend/INTEGRATION.md).

```bash
# 1. backend: listen on all interfaces so an emulator or phone can reach it
uvicorn app.main:app --host 0.0.0.0 --port 8000
python -m app.worker

# 2. app
cd frontend
flutter pub get
flutter run                                                        # Android emulator uses 10.0.2.2
flutter run --dart-define=API_BASE_URL=http://<laptop-ip>:8000/api/v1   # real phone on the same Wi-Fi
```

The Flutter repo is where the app is developed. **Make app changes there, not in `frontend/`**, then
bring them into this branch (changes made only in `frontend/` drift away from the app the team installs;
that happened once with the camera screens). To bring the Flutter repo's newer commits in:

```bash
git subtree pull --prefix=frontend https://github.com/mohamedneyazy/Medicue_flutter.git integrated-v1
```

After the pull, `git rev-parse HEAD:frontend` should equal the Flutter repo's `git rev-parse integrated-v1^{tree}`.
The Firebase file `android/app/google-services.json` is not in git: copy it in by hand (see `frontend/docs/PUSH_SETUP.md`).

## Team workflow

- Never push straight to `main`. Create a feature branch per task (e.g. `feat/auth-refresh`, `fix/dose-window`).
- Open a pull request; it needs **one approving review** and a **green CI run** (lint, format, tests) before merge.
- If a change touches a contract in `docs/BACKEND_PLAN.md` (API, database, domain rules), update the plan in the
  same PR. Schema changes go in a new Alembic migration; never edit `db/mydb.sql` or an applied migration.
- Keep secrets out of git: only `.env.example` is committed.
