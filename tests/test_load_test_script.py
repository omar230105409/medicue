"""scripts/load_test.py: the seed data works with the real API, and the load loop counts and reports."""

import asyncio
import json
import random
from datetime import UTC, datetime

import httpx
import pytest

from scripts import load_test


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+psycopg://u:p@db.example.com:5432/medicue_loadtest",  # not local
        "postgresql+psycopg://u:p@localhost:5433/medicue",  # not a load-test database
    ],
)
def test_setup_refuses_other_databases(url):
    with pytest.raises(SystemExit):
        load_test._check_url(url)


def test_a_local_loadtest_database_is_accepted():
    load_test._check_url("postgresql+psycopg://u:p@localhost:5433/medicue_loadtest")


def test_seeded_accounts_and_bottles_work_with_the_api(db, client):
    state = load_test.seed(db, users=2, bottles=1)

    assert len(state["users"]) == 2 and len(state["bottles"]) == 1
    user = {"Authorization": f"Bearer {state['users'][0]['token']}"}
    assert len(client.get("/api/v1/medicines", headers=user).json()) == 3
    streak = client.get("/api/v1/doses/streak", headers=user)
    assert streak.status_code == 200, streak.text
    bottle = state["bottles"][0]
    headers = {"X-Device-Serial": bottle["serial"], "X-Device-Secret": bottle["secret"]}
    assert client.get("/api/v1/device-api/schedule", headers=headers).status_code == 200
    assert (
        client.post(
            "/api/v1/device-api/heartbeat", headers=headers, json={"firmware_version": "1.0.3"}
        ).status_code
        == 204
    )


def fake_api(fail_path: str | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if fail_path and path.endswith(fail_path):
            return httpx.Response(500)
        if path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if path.endswith("/heartbeat"):
            return httpx.Response(204)
        if path.endswith("/doses/today"):
            return httpx.Response(200, json=[{"id": "d1", "status": "pending"}])
        if path.endswith("/sync"):
            return httpx.Response(200, json={"next_since": datetime.now(UTC).isoformat()})
        if path.endswith(("/take", "/snooze")):
            return httpx.Response(409, json={"code": "DOSE_NOT_DUE"})
        return httpx.Response(200, json=[])

    return httpx.MockTransport(handler)


@pytest.fixture
def quick(monkeypatch, tmp_path):
    monkeypatch.setattr(load_test, "BOTTLE_EVERY", 0.05)
    monkeypatch.setattr(load_test, "USER_EVERY", 0.01)
    random.seed(3)
    state = tmp_path / "state.json"
    users = [{"token": f"t{n}", "id": str(n)} for n in range(4)]
    state.write_text(json.dumps({"users": users, "bottles": [{"serial": "MC-1", "secret": "s"}]}))
    return state


def test_the_target_is_met_when_every_answer_is_fast(quick, capsys):
    assert asyncio.run(load_test.run("http://api", quick, seconds=1, transport=fake_api())) == 0

    report = capsys.readouterr().out
    assert "Target p95 < 300 ms with no errors: MET" in report
    for name in ("doses today", "sync", "bottle heartbeat", "bottle schedule", "weekly report", "streak"):
        assert name in report


def test_server_errors_fail_the_run(quick, capsys):
    result = asyncio.run(load_test.run("http://api", quick, seconds=1, transport=fake_api("/medicines")))

    assert result == 1
    assert "NOT MET" in capsys.readouterr().out


def test_slices_split_users_and_bottles(quick, capsys):
    asyncio.run(load_test.run("http://api", quick, seconds=1, part=2, parts=2, transport=fake_api()))
    assert "0 bottles (every 0 s), 2 users" in capsys.readouterr().out


def test_connection_failures_count_as_errors():
    stats = load_test.Stats()

    def refuse(request):
        raise httpx.ConnectError("refused")

    async def call():
        async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as client:
            return await stats.call(client, "x", "GET", "http://api/x")

    assert asyncio.run(call()) is None
    assert stats.errors["x"] == 1


def test_percentiles():
    values = [float(n) for n in range(1, 101)]
    assert (load_test.pct(values, 50), load_test.pct(values, 95), load_test.pct(values, 100)) == (
        51.0,
        95.0,
        100.0,
    )


def test_main_passes_the_options(monkeypatch, tmp_path):
    seen = {}

    async def fake_run(base_url, state, seconds, part, parts):
        seen.update(base_url=base_url, seconds=seconds, part=part, parts=parts, every=load_test.USER_EVERY)
        return 0

    monkeypatch.setattr(load_test, "run", fake_run)
    monkeypatch.setattr(load_test, "USER_EVERY", load_test.USER_EVERY)
    args = ["run", "--base-url", "http://x", "--seconds", "5", "--slice", "2/3", "--user-every", "4"]
    assert load_test.main(args) == 0
    assert seen == {"base_url": "http://x", "seconds": 5, "part": 2, "parts": 3, "every": 4.0}
