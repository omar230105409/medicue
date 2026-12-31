# MediCue

MediCue is a smart medicine bottle with a phone app. The bottle reminds the patient, a camera looks at its
drawer to see whether a pill is gone, and the app keeps the record and tells a caregiver when a dose is
missed. It is a graduation project (CET491, Elsewedy University of Technology, 2026/2027).

**MediCue gives information only. It does not diagnose, it does not change a dose, and it does not replace a
doctor or pharmacist.**

## How the parts fit

```
 Bottle (ESP32 + camera) ── events, one photo ──►  Server (FastAPI)  ◄── HTTPS ──  App (Flutter)
                                                    │        │                     patient or caregiver
                                         PostgreSQL ┘        └ Worker: creates doses, marks missed ones,
                                                               counts pills in photos, sends alerts
```

| Folder | What it is |
|---|---|
| `firmware/` | Code of the two boards in the bottle: lights, buzzer, buttons, camera |
| `app/` | The server and the worker (Python 3.12, FastAPI, SQLAlchemy, PostgreSQL) |
| `computer_vision/` | The pill counter: YOLO11n model run with ONNX Runtime on the server |
| `frontend/` | The Flutter app, in Arabic and English. A copy of the team's Flutter repository |
| `chatbot/` | Answers general medicine questions from official US drug labels. Being connected to the app |
| `alembic/`, `db/` | Database changes and the sample medicine catalog |
| `scripts/` | Test bottles, demo data, a bottle simulator, a load test |
| `tests/` | Tests of the server and the pill counter |

## What works, and what is not proven yet

- The server, the worker and the app work together, with reminders, reports, caregivers and offline use.
- **The camera only watches (`CAMERA_MODE=shadow`).** It counts pills, but it does not decide a dose. A dose
  is recorded when the patient presses CONFIRM on the bottle or taps "taken" in the app. The bottle has no
  sensor on the drawer. On public photos it had never seen, with the pills facing up, the count was exact for 75 % of strips
  and within one pill for 91 %. With the foil facing up it was exact for only 13 %
  ([model card](computer_vision/models/pockets-yolo11n-mixed-2026-12-05.md)).
- **It has not been tested on real photos of the printed drawer.** About 100 photos are needed first.
- The printed drawer has no corner markers. The owner marks the four slots once, on a test photo, in the app.
  Strips must be cut to fit a slot of 53.5 × 21.9 mm.

## Run it

You need Python 3.12 or newer, PostgreSQL 18, and Flutter for the app. In PowerShell:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
Copy-Item .env.example .env      # then set DATABASE_URL, TEST_DATABASE_URL and JWT_SECRET in it
psql -U postgres -c "CREATE DATABASE medicue;"
psql -U postgres -c "CREATE DATABASE medicue_test;"
alembic upgrade head             # again after every git pull
python -m scripts.seed           # medicines and test bottles; prints each secret and pairing code once
python -m scripts.demo_data --yes   # optional: an invented patient and caregiver with two weeks of doses
```

Then use three windows:

```powershell
uvicorn app.main:app --host 0.0.0.0 --port 8000     # 1. the server; its API page is http://127.0.0.1:8000/docs
python -m app.worker                                # 2. the worker; run exactly one
cd frontend; flutter pub get; flutter run --dart-define=API_BASE_URL=http://<laptop-ip>:8000/api/v1   # 3. the app
```

Without `--dart-define` the app looks for the server on the same computer, which is right for the Android
emulator. No bottle at hand? `python -m scripts.bottle_sim --help` acts like one. To connect the real
bottle, follow [firmware/START_HERE.md](firmware/START_HERE.md).

Never commit `.env`, `settings.h` or any key.

## Test it

```powershell
pytest                                   # server and pill counter; needs the medicue_test database
ruff check . ; ruff format --check .     # code style
cd frontend; flutter test                # app
```

GitHub runs the server tests on every push and fails below 95 % coverage. On 28 December 2026 the main branch
passed 1,169 tests with 99.7 % coverage. The chatbot has its own tests: see [chatbot/README.md](chatbot/README.md).

## Documents

| Document | What is in it |
|---|---|
| [docs/BACKEND_GUIDE.md](docs/BACKEND_GUIDE.md) | Setup in detail: email, worker, simulator, Docker, Supabase, team workflow |
| [docs/BACKEND_PLAN.md](docs/BACKEND_PLAN.md), [docs/openapi.json](docs/openapi.json) | Server design and API |
| [docs/CAMERA_VISION_PLAN.md](docs/CAMERA_VISION_PLAN.md), [computer_vision/README.md](computer_vision/README.md) | Camera rules and the pill counter |
| [frontend/INTEGRATION.md](frontend/INTEGRATION.md), [docs/OFFLINE_SYNC.md](docs/OFFLINE_SYNC.md), [docs/PUSH.md](docs/PUSH.md) | How the app talks to the server, works offline and gets alerts |
| [docs/CAREGIVER_CONSENT.md](docs/CAREGIVER_CONSENT.md) | How a caregiver is invited and accepts |
| [docs/LOAD_TEST.md](docs/LOAD_TEST.md) | 50 bottles and 200 users on a PC: 95 % of answers within 65 ms, no errors |
| [docs/DEPLOY.md](docs/DEPLOY.md) | How to put the server online, and the laptop as a backup |
| [docs/DEMO.md](docs/DEMO.md) | A demo with the simulator |

## Licence

GNU Affero General Public License v3.0: see [LICENSE](LICENSE). The pill counter was trained with Ultralytics
YOLO11, which uses the same licence. Datasets, models, libraries and the font are credited in
[CREDITS.md](CREDITS.md).
