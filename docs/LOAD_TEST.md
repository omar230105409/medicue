# Load test (plan T2-5)

**Target:** 50 bottles checking in every 10 s plus 200 app users, with p95 under 300 ms and no errors.
**Result:** met. p95 was **65 ms** with **0 errors** (2026-12-09).

Script: `scripts/load_test.py`. Bottles stand in for the planned wearables: they call the same kind of device API, at the same rate.

## Setup

- The API ran on this PC (Windows 10, 36 logical CPUs) as **one uvicorn process**, which is what a free host runs. Database: PostgreSQL 16 installed on the same PC, port 5433. DB pool: 5 + 5 overflow (the defaults).
- The data was a separate database, `medicue_loadtest`, built by `load_test setup`. The script refuses any database that isn't local or whose name doesn't contain `loadtest`.
  - 200 users, each with a bottle and 3 medicines on 3 daily schedules (600 schedules).
  - 30 days of dose history (about 18,000 doses) behind the reports and streaks.
  - Today's and tomorrow's pending doses.
- Rate limits were off for the run, because all the traffic comes from one IP.
- **Each bottle**, every 10 s: `POST /device-api/heartbeat` and `GET /device-api/schedule`.
- **Each app user**, about every 10 s on average (random gaps):

  | Share | Request |
  |---|---|
  | 30 % | `GET /doses/today`; in 1 of 10 of these, a take or a snooze follows on a pending dose |
  | 20 % | `GET /sync?since=` (the next sync uses the returned `next_since`) |
  | 15 % | `GET /medicines` |
  | 15 % | `GET /notifications/unread-count` |
  | 10 % | `GET /reports/weekly` |
  | 10 % | `GET /doses/streak` |

- The 409 answers in the tables are expected. The takes and snoozes landed on doses whose window hadn't opened yet (`DOSE_NOT_DUE`), so they exercise the refusal path. They are not counted as errors.

## Result at the target load (120 s, one process)

```
endpoint           requests  errors   p50 ms   p95 ms   p99 ms   max ms
doses today             708       0       25       48       62      320
bottle heartbeat        600       0       20       45       86      152
bottle schedule         600       0       45       78      106      134
sync                    516       0       47       81      127      236
unread count            358       0       18       44       84      182
medicines               356       0       17       41       66      224
weekly report           245       0       25       56       85      129
streak                  244       0       20       47       70      269
dose take                31       0       24       43       85       85
dose snooze              26       0       26       47       82       82
ALL                    3684       0       27       65       99      320

Throughput: 30.7 requests/s. Status codes: {200: 3027, 204: 600, 409: 57}
```

## How much headroom

A single Python load generator tops out at about 40 requests/s on this PC, so the heavier runs split the users across 3 generators running in parallel (`--slice 1/3`, `2/3`, `3/3`).

| API processes | Load (users' average gap) | Served | p95 | Errors |
|---|---|---|---|---|
| 1 | target (10 s) | 31 req/s | 65 ms | 0 |
| 1 | 2.5× users (4 s) | 61 req/s | 57–59 ms | 0 |
| 1 | 5× users (2 s) | **collapsed**: under 3 req/s answered | 30 s (client timeout) | 500s: `QueuePool limit … timed out` |
| 4 (`--workers 4`) | 5× users (2 s) | 112 req/s | 49–50 ms | 0 |

**What this means:**

- One process copes with 2.5 times the target load.
- Past its limit, one process doesn't slow down gradually; it collapses. Requests queue faster than they finish, wait more than 10 s for a database connection (`DB_POOL_TIMEOUT`) and fail with 500. Meanwhile it keeps working on requests whose clients have already given up.
- More worker processes fix this. With 4, the same load was served at a 50 ms p95.

## Advice for hosting

- **Use more than one worker** wherever the host gives more than a fraction of a CPU, e.g. `uvicorn app.main:app --workers 2` (or `WEB_CONCURRENCY=2` with gunicorn).
  - Each worker opens up to 10 database connections. On Supabase, use the transaction pooler (port 6543): it shares a few real connections among many clients, so extra workers don't use up the free plan's connection slots.
- **Free tiers with a fraction of a CPU** (e.g. 0.1 CPU) will reach the collapse point at a much lower rate than this PC. For the demo (a few phones and bottles) that is far below the limit. Run this test against the hosted API before showing it to many users at once.
- **Rate limits stay on in production.** They were off here only because every request came from one IP.

## Running it again

```powershell
# 1. seed the separate local database (wiped and rebuilt every time)
python -m scripts.load_test setup --database-url postgresql+psycopg://USER:PASS@localhost:5433/medicue_loadtest --state G:\medicue-cv\load_test_state.json
# 2. in another terminal, start the API on that database, without rate limits
$env:DATABASE_URL = "<the same URL>"; $env:RATE_LIMIT_ENABLED = "false"; uvicorn app.main:app --port 8010
# 3. run the load (exit code 0 when the target is met)
python -m scripts.load_test run --base-url http://127.0.0.1:8010 --state G:\medicue-cv\load_test_state.json --seconds 120
```

Keep the state file outside the repository: it holds access tokens for the test accounts. They are valid for 30 minutes, so run `setup` again before a later run.
