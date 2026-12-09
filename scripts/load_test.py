"""Load test (plan T2-5): 50 bottles checking in every 10 s plus 200 app users, target p95 < 300 ms.

Runs only against a LOCAL database whose name contains "loadtest" (it is wiped and rebuilt):

    # 1. build the database and the test accounts (writes tokens to --state)
    python -m scripts.load_test setup --database-url postgresql+psycopg://USER:PASS@localhost:5433/medicue_loadtest
    # 2. start the API on that database, without rate limits (all traffic comes from one IP):
    #    DATABASE_URL=<same url> RATE_LIMIT_ENABLED=false uvicorn app.main:app --port 8010
    # 3. run the load
    python -m scripts.load_test run --base-url http://127.0.0.1:8010 --seconds 120
    # heavier load: one Python load generator tops out near 40 requests/s, so split it, e.g. 5x users:
    #   for i in 1 2 3: python -m scripts.load_test run --user-every 2 --slice $i/3   (in parallel)

Bottle loop (each of 50, every 10 s): heartbeat + GET schedule. App user loop (each of 200, every
~10 s on average): mostly reads (today's doses, medicines, unread count, sync), sometimes a weekly
report, a streak, a snooze or a take. Results: per-endpoint count, error count, p50/p95/p99.
"""

import argparse
import asyncio
import json
import random
import statistics
import sys
import time
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx

BOTTLES = 50
USERS = 200
BOTTLE_EVERY = 10.0
USER_EVERY = 10.0  # average seconds between one user's requests (run --user-every)
HISTORY_DAYS = 30
TIMES = ["08:00", "14:00", "20:00"]
API = "/api/v1"


# ---------------------------------------------------------------- setup


def _check_url(url: str) -> None:
    from sqlalchemy.engine import make_url

    parsed = make_url(url)
    if parsed.host not in ("localhost", "127.0.0.1") or "loadtest" not in (parsed.database or ""):
        sys.exit("Refusing: the load test needs a local database whose name contains 'loadtest'.")


def setup(database_url: str, state: Path) -> None:  # pragma: no cover - creates a real database
    _check_url(database_url)
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import Session

    url = make_url(database_url)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    admin.dispose()
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    command.upgrade(cfg, "head")

    engine = create_engine(database_url)
    with Session(engine) as db:
        data = seed(db, USERS, BOTTLES)
    engine.dispose()
    state.write_text(json.dumps(data))
    print(f"Seeded {USERS} users ({USERS * 3} schedules, {HISTORY_DAYS} days of history), {BOTTLES} bottles.")


def seed(db, users: int, bottles: int, today: date | None = None) -> dict:
    """`users` accounts, each with a bottle, 3 daily schedules and HISTORY_DAYS of dose history, plus
    today's pending doses. The first `bottles` bottles are the ones that check in. Returns the state."""
    from app.core.security import create_access_token, hash_password, hash_token
    from app.models import Device, DoseLog, Medicine, Schedule, Slot, User, UserSettings
    from app.services import dose_generation

    password_hash = hash_password("load-test-password")  # one hash for everyone: setup speed only
    rng = random.Random(7)
    today = today or datetime.now(UTC).date()
    state: dict = {"users": [], "bottles": []}
    for n in range(users):
        user = User(
            email=f"load{n:03d}@example.com",
            password_hash=password_hash,
            full_name=f"Load User {n}",
            role=1,
            timezone="Africa/Cairo",
        )
        user.settings = UserSettings()
        db.add(user)
        serial, secret = f"MC-LOAD-{n:04d}", f"load-secret-{n:04d}"
        device = Device(serial_number=serial, owner=user, device_secret_hash=hash_token(secret))
        device.slots = [Slot(slot_number=s) for s in range(1, 5)]
        db.add(device)
        db.flush()
        for number, slot in enumerate(device.slots[:3], start=1):
            medicine = Medicine(user_id=user.id, name=f"Medicine {number}", pills_amount_taken=1)
            db.add(medicine)
            db.flush()
            slot.medicine_id, slot.pills_remaining = medicine.id, 60
            schedule = Schedule(
                medicine_id=medicine.id,
                slot_id=slot.id,
                times=[TIMES[number - 1]],
                days_of_week=[1, 2, 3, 4, 5, 6, 7],
                start_date=today - timedelta(days=HISTORY_DAYS),
            )
            db.add(schedule)
            db.flush()
            hour, minute = map(int, TIMES[number - 1].split(":"))
            for back in range(HISTORY_DAYS, 0, -1):  # a month of history for reports and streaks
                day = today - timedelta(days=back)
                at = datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC) - timedelta(hours=2)
                status = rng.choices(["taken", "late", "missed", "skipped"], [80, 10, 7, 3])[0]
                taken = at + timedelta(minutes=rng.randint(0, 50)) if status in ("taken", "late") else None
                db.add(DoseLog(schedule_id=schedule.id, scheduled_at=at, status=status, taken_at=taken))
        state["users"].append({"token": create_access_token(user.id, 1), "id": str(user.id)})
        if n < bottles:
            state["bottles"].append({"serial": serial, "secret": secret})
    db.commit()
    dose_generation.generate_pending_doses(db, days_ahead=1)
    db.commit()
    return state


# ---------------------------------------------------------------- run


class Stats:
    def __init__(self) -> None:
        self.times: dict[str, list[float]] = defaultdict(list)
        self.errors: dict[str, int] = defaultdict(int)
        self.statuses: dict[int, int] = defaultdict(int)

    async def call(
        self, client: httpx.AsyncClient, name: str, method: str, url: str, **kwargs
    ) -> httpx.Response | None:
        start = time.perf_counter()
        try:
            response = await client.request(method, url, **kwargs)
        except httpx.HTTPError:
            self.errors[name] += 1
            return None
        self.times[name].append((time.perf_counter() - start) * 1000)
        self.statuses[response.status_code] += 1
        if response.status_code >= 500 or response.status_code in (401, 403, 404, 422, 429):
            self.errors[name] += 1
        return response


HEADS = ("p50 ms", "p95 ms", "p99 ms", "max ms")


def row(name: str, values: list[float], errors: int) -> str:
    numbers = (statistics.median(values), pct(values, 95), pct(values, 99), max(values))
    return f"{name:<18}{len(values):>9}{errors:>8}" + "".join(f"{n:>9.0f}" for n in numbers)


def pct(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(p / 100 * (len(ordered) - 1))))]


async def bottle_loop(client, stats: Stats, bottle: dict, until: float) -> None:
    headers = {"X-Device-Serial": bottle["serial"], "X-Device-Secret": bottle["secret"]}
    await asyncio.sleep(random.uniform(0, BOTTLE_EVERY))
    while time.monotonic() < until:
        started = time.monotonic()
        await stats.call(
            client,
            "bottle heartbeat",
            "POST",
            f"{API}/device-api/heartbeat",
            headers=headers,
            json={"firmware_version": "1.0.3"},
        )
        await stats.call(client, "bottle schedule", "GET", f"{API}/device-api/schedule", headers=headers)
        await asyncio.sleep(max(0.0, BOTTLE_EVERY - (time.monotonic() - started)))


async def user_loop(client, stats: Stats, account: dict, until: float, server_start: str) -> None:
    headers = {"Authorization": f"Bearer {account['token']}"}
    since = server_start
    monday = date.today() - timedelta(days=date.today().weekday())
    week = f"{monday.isocalendar().year}-W{monday.isocalendar().week:02d}"
    await asyncio.sleep(random.uniform(0, USER_EVERY))
    while time.monotonic() < until:
        roll = random.random()
        if roll < 0.30:
            response = await stats.call(client, "doses today", "GET", f"{API}/doses/today", headers=headers)
            if response is not None and response.status_code == 200 and random.random() < 0.1:
                due = [d for d in response.json() if d["status"] == "pending"]
                if due:
                    action = random.choice(["take", "snooze"])
                    await stats.call(
                        client,
                        f"dose {action}",
                        "POST",
                        f"{API}/doses/{due[0]['id']}/{action}",
                        headers=headers,
                    )
        elif roll < 0.50:
            response = await stats.call(
                client, "sync", "GET", f"{API}/sync", headers=headers, params={"since": since}
            )
            if response is not None and response.status_code == 200:
                since = response.json()["next_since"]
        elif roll < 0.65:
            await stats.call(client, "medicines", "GET", f"{API}/medicines", headers=headers)
        elif roll < 0.80:
            await stats.call(
                client, "unread count", "GET", f"{API}/notifications/unread-count", headers=headers
            )
        elif roll < 0.90:
            await stats.call(
                client,
                "weekly report",
                "GET",
                f"{API}/reports/weekly",
                headers=headers,
                params={"week": week},
            )
        else:
            await stats.call(client, "streak", "GET", f"{API}/doses/streak", headers=headers)
        await asyncio.sleep(random.expovariate(1 / USER_EVERY))


async def run(base_url: str, state: Path, seconds: int, part: int = 1, parts: int = 1, transport=None) -> int:
    data = json.loads(state.read_text())
    for key in ("users", "bottles"):  # --slice: one load generator of several, each with its own share
        data[key] = data[key][part - 1 :: parts]
    stats = Stats()
    limits = httpx.Limits(max_connections=300, max_keepalive_connections=300)
    async with httpx.AsyncClient(base_url=base_url, timeout=30, limits=limits, transport=transport) as client:
        health = await client.get("/health")
        health.raise_for_status()
        since = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
        until = time.monotonic() + seconds
        await asyncio.gather(
            *(bottle_loop(client, stats, b, until) for b in data["bottles"]),
            *(user_loop(client, stats, u, until, since) for u in data["users"]),
        )

    all_times = [t for values in stats.times.values() for t in values]
    bottles, users = len(data["bottles"]), len(data["users"])
    head = f"{bottles} bottles (every {BOTTLE_EVERY:.0f} s), {users} users (~{USER_EVERY:g} s), {seconds} s"
    print(f"\n{head}\n")
    print(f"{'endpoint':<18}{'requests':>9}{'errors':>8}" + "".join(f"{h:>9}" for h in HEADS))
    for name in sorted(stats.times, key=lambda n: -len(stats.times[n])):
        print(row(name, stats.times[name], stats.errors[name]))
    total_errors = sum(stats.errors.values())
    print(row("ALL", all_times, total_errors))
    p95 = pct(all_times, 95)
    codes = dict(sorted(stats.statuses.items()))
    print(f"\nThroughput: {len(all_times) / seconds:.1f} requests/s. Status codes: {codes}")
    ok = p95 < 300 and total_errors == 0
    verdict = "MET" if ok else "NOT MET"
    print(f"Target p95 < 300 ms with no errors: {verdict} (p95 = {p95:.0f} ms, errors = {total_errors})")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.load_test", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("setup", help="wipe and seed the local load-test database")
    s.add_argument("--database-url", required=True)
    s.add_argument("--state", type=Path, default=Path("load_test_state.json"))
    r = sub.add_parser("run", help="run the load against a running API")
    r.add_argument("--base-url", default="http://127.0.0.1:8010")
    r.add_argument("--state", type=Path, default=Path("load_test_state.json"))
    r.add_argument("--seconds", type=int, default=120)
    r.add_argument("--slice", default="1/1", help="i/n: run share i of n (several generators in parallel)")
    r.add_argument("--user-every", type=float, default=USER_EVERY, help="seconds between a user's requests")
    args = parser.parse_args(argv)
    if args.command == "setup":
        setup(args.database_url, args.state)
        return 0
    globals()["USER_EVERY"] = args.user_every
    part, parts = map(int, args.slice.split("/"))
    return asyncio.run(run(args.base_url, args.state, args.seconds, part, parts))


if __name__ == "__main__":
    sys.exit(main())
