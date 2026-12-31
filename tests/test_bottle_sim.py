"""scripts/bottle_sim.py against an in-memory fake device API (httpx.MockTransport, no server)."""

import json
import random
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from scripts import bottle_sim
from scripts.bottle_sim import (
    SimError,
    fetch_schedule,
    format_result,
    format_schedule,
    heartbeat,
    iso,
    iso_datetime,
    offline_batch,
    resend,
    run_loop,
    send_events,
    take_dose,
    take_events,
)

BASE = "http://bottle.test"
SERIAL = "MC-0001"
SECRET = "s3cret"
NOW = datetime(2026, 11, 26, 10, 0, tzinfo=UTC)
DOSE_ID = "6f1c2b9e-0000-4000-8000-000000000001"

SCHEDULE = {
    "server_time": "2026-11-26T10:00:00Z",
    "settings": {
        "buzzer": True,
        "led_color": "blue",
        "snooze_min": 10,
        "max_snoozes": 3,
        "quiet_hours_start": "22:00:00",
        "quiet_hours_end": "07:00:00",
    },
    "doses": [
        {
            "dose_id": DOSE_ID,
            "slot_number": 2,
            "scheduled_at": "2026-11-26T09:30:00Z",
            "window_end": "2026-11-26T10:30:00Z",
            "pills": 1,
        }
    ],
}


class FakeDeviceApi:
    """Records every request and answers like the real device API (events dedupe on their content)."""

    def __init__(self, schedule: dict[str, Any] | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.schedule = schedule or SCHEDULE
        self.seen: set[str] = set()
        self.override: Callable[[httpx.Request], httpx.Response] | None = None
        self.server_times: Iterator[str] | None = None  # successive server_time values, if set

    def bodies(self, path: str) -> list[Any]:
        return [json.loads(r.content) for r in self.requests if r.url.path == path]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.override is not None:
            return self.override(request)
        if request.headers.get("X-Device-Secret") != SECRET:
            return httpx.Response(401, json={"detail": "invalid device credentials"})
        path = request.url.path
        if path == "/api/v1/device-api/schedule" and request.method == "GET":
            if self.server_times is None:
                return httpx.Response(200, json=self.schedule)
            return httpx.Response(200, json={**self.schedule, "server_time": next(self.server_times)})
        if path == "/api/v1/device-api/heartbeat" and request.method == "POST":
            return httpx.Response(204)
        if path == "/api/v1/device-api/events" and request.method == "POST":
            events = json.loads(request.content)["events"]
            keys = [json.dumps(e, sort_keys=True) for e in events]
            duplicates = sum(k in self.seen for k in keys)
            self.seen.update(keys)
            matched = [DOSE_ID] if any(e["type"] == "slot_opened" for e in events) and not duplicates else []
            return httpx.Response(
                200,
                json={
                    "saved": len(events) - duplicates,
                    "duplicates": duplicates,
                    "rejected": [],
                    "matched_dose_ids": matched,
                },
            )
        if path == "/api/v1/device-api/snapshots" and request.method == "POST":
            assert request.headers["content-type"].startswith("multipart/form-data")
            snapshot = {"snapshot_id": "11111111-2222-4333-8444-555555555555", "status": "queued"}
            return httpx.Response(202, json=snapshot)
        return httpx.Response(404, json={"detail": "Not Found"})


@pytest.fixture
def api() -> FakeDeviceApi:
    return FakeDeviceApi()


@pytest.fixture
def client(api: FakeDeviceApi) -> httpx.Client:
    with httpx.Client(base_url=BASE, transport=httpx.MockTransport(api)) as c:
        yield c


def cli(
    api: FakeDeviceApi, *args: str, secret: str = SECRET, sleep: Callable[[float], None] = lambda s: None
) -> int:
    factory = lambda base: httpx.Client(base_url=base, transport=httpx.MockTransport(api))  # noqa: E731
    return bottle_sim.main(
        ["--base-url", BASE, "--serial", SERIAL, "--secret", secret, *args],
        client_factory=factory,
        sleep=sleep,
    )


def raising(exc: Exception) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc

    return handler


# ---------------------------------------------------------------- helpers


def test_iso_and_parse_round_trip() -> None:
    assert iso(NOW + timedelta(seconds=1)) == "2026-11-26T10:00:01Z"
    assert iso_datetime("2026-11-26T10:00:00Z") == NOW
    assert iso_datetime("2026-11-26T12:00:00+02:00") == NOW
    assert iso_datetime("2026-11-26T10:00:00") == NOW  # naive -> UTC


def test_utcnow_is_aware() -> None:
    assert bottle_sim.utcnow().tzinfo is not None


def test_take_events_defaults_to_closing_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bottle_sim, "utcnow", lambda: NOW)
    assert take_events(3) == [
        {"slot_number": 3, "type": "slot_opened", "occurred_at": "2026-11-26T09:59:45Z"},
        {"slot_number": 3, "type": "slot_closed", "occurred_at": "2026-11-26T10:00:00Z"},
    ]
    assert take_events(1, NOW)[1]["occurred_at"] == "2026-11-26T10:00:15Z"


# ---------------------------------------------------------------- API calls


def test_fetch_schedule_sends_auth_headers(client: httpx.Client, api: FakeDeviceApi) -> None:
    assert fetch_schedule(client, SERIAL, SECRET) == SCHEDULE
    request = api.requests[0]
    assert request.method == "GET"
    assert str(request.url) == f"{BASE}/api/v1/device-api/schedule"
    assert request.headers["X-Device-Serial"] == SERIAL
    assert request.headers["X-Device-Secret"] == SECRET


def test_heartbeat_posts_firmware(client: httpx.Client, api: FakeDeviceApi) -> None:
    assert heartbeat(client, SERIAL, SECRET, "2.0.0") is None
    assert api.requests[0].method == "POST"
    assert api.bodies("/api/v1/device-api/heartbeat") == [{"firmware_version": "2.0.0"}]
    assert api.requests[0].headers["X-Device-Serial"] == SERIAL


def test_send_events_returns_result(client: httpx.Client, api: FakeDeviceApi) -> None:
    events = [bottle_sim.event("sensor_error", NOW, None)]
    result = send_events(client, SERIAL, SECRET, events)
    assert result == {"saved": 1, "duplicates": 0, "rejected": [], "matched_dose_ids": []}
    assert api.bodies("/api/v1/device-api/events") == [
        {"events": [{"slot_number": None, "type": "sensor_error", "occurred_at": "2026-11-26T10:00:00Z"}]}
    ]


def test_send_events_limits(client: httpx.Client, api: FakeDeviceApi) -> None:
    with pytest.raises(SimError, match="no events"):
        send_events(client, SERIAL, SECRET, [])
    too_many = [bottle_sim.event("reminder_started", NOW, 1)] * 101
    with pytest.raises(SimError, match="at most 100"):
        send_events(client, SERIAL, SECRET, too_many)
    assert api.requests == []
    assert send_events(client, SERIAL, SECRET, too_many[:100])["saved"] == 100  # exactly 100 is allowed


def test_take_dose_sends_open_then_close(client: httpx.Client, api: FakeDeviceApi) -> None:
    result = take_dose(client, SERIAL, SECRET, 2, at=NOW)
    assert result["matched_dose_ids"] == [DOSE_ID]
    [body] = api.bodies("/api/v1/device-api/events")
    assert body["events"] == [
        {"slot_number": 2, "type": "slot_opened", "occurred_at": "2026-11-26T10:00:00Z"},
        {"slot_number": 2, "type": "slot_closed", "occurred_at": "2026-11-26T10:00:15Z"},
    ]


def test_offline_batch_sends_past_events_in_one_request(client: httpx.Client, api: FakeDeviceApi) -> None:
    result = offline_batch(client, SERIAL, SECRET, 1, 30, now=NOW)
    assert result["saved"] == 3
    [body] = api.bodies("/api/v1/device-api/events")
    assert [(e["type"], e["occurred_at"]) for e in body["events"]] == [
        ("reminder_started", "2026-11-26T09:28:00Z"),
        ("slot_opened", "2026-11-26T09:30:00Z"),
        ("slot_closed", "2026-11-26T09:30:15Z"),
    ]


def test_offline_batch_defaults_to_now(client: httpx.Client, api: FakeDeviceApi, monkeypatch) -> None:
    monkeypatch.setattr(bottle_sim, "utcnow", lambda: NOW)
    offline_batch(client, SERIAL, SECRET, 1, 5)
    assert api.bodies("/api/v1/device-api/events")[0]["events"][1]["occurred_at"] == "2026-11-26T09:55:00Z"


def test_offline_batch_rejects_non_past(client: httpx.Client, api: FakeDeviceApi) -> None:
    with pytest.raises(SimError, match="at least 1"):
        offline_batch(client, SERIAL, SECRET, 1, 0)
    assert api.requests == []


def test_resend_sends_identical_batches(client: httpx.Client, api: FakeDeviceApi) -> None:
    first, second = resend(client, SERIAL, SECRET, 1, at=NOW)
    assert (first["saved"], first["duplicates"]) == (2, 0)
    assert (second["saved"], second["duplicates"]) == (0, 2)
    one, two = api.bodies("/api/v1/device-api/events")
    assert one == two


# ---------------------------------------------------------------- errors


def test_401_explains_credentials(client: httpx.Client) -> None:
    with pytest.raises(SimError, match="401 Unauthorized .* invalid device credentials"):
        fetch_schedule(client, SERIAL, "wrong")


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (
            httpx.Response(422, json={"detail": [{"msg": "bad"}]}),
            "422 from POST /api/v1/device-api/heartbeat: .*bad",
        ),
        (httpx.Response(409, json={"message": "conflict here"}), "409 .*conflict here"),
        (httpx.Response(400, json={"code": "X"}), "400 .*'code': 'X'"),
        (httpx.Response(400, json=["a", "b"]), r"400 .*\['a', 'b'\]"),
        (httpx.Response(500, text="Internal Server Error"), "500 .*Internal Server Error"),
        (httpx.Response(503), "503 .*Service Unavailable"),
    ],
)
def test_http_errors_carry_detail(client: httpx.Client, api: FakeDeviceApi, response, expected) -> None:
    api.override = lambda request: response
    with pytest.raises(SimError, match=expected):
        heartbeat(client, SERIAL, SECRET)


def test_connection_error(client: httpx.Client, api: FakeDeviceApi) -> None:
    api.override = raising(httpx.ConnectError("connection refused"))
    with pytest.raises(SimError, match=f"cannot reach {BASE}.*connection refused"):
        fetch_schedule(client, SERIAL, SECRET)


def test_non_json_success_body(client: httpx.Client, api: FakeDeviceApi) -> None:
    api.override = lambda request: httpx.Response(200, text="<html>proxy</html>")
    with pytest.raises(SimError, match="non-JSON body"):
        fetch_schedule(client, SERIAL, SECRET)


# ---------------------------------------------------------------- output


def test_format_schedule() -> None:
    text = format_schedule(SCHEDULE)
    assert "server time: 2026-11-26T10:00:00Z" in text
    assert "buzzer on, LED blue, snooze 10 min x3, quiet hours 22:00:00-07:00:00" in text
    assert "doses:       1" in text
    assert f"slot 2  2026-11-26T09:30:00Z  until 2026-11-26T10:30:00Z  1 pill(s)  dose {DOSE_ID}" in text


def test_format_schedule_empty() -> None:
    data = {"server_time": "t", "settings": {"buzzer": False, "quiet_hours_start": None}, "doses": []}
    text = format_schedule(data)
    assert "buzzer off" in text
    assert "quiet hours off" in text
    assert "none in the next 24 h" in text
    assert "none in the next 24 h" in format_schedule({})


def test_format_result_with_rejections() -> None:
    text = format_result(
        {
            "saved": 1,
            "duplicates": 0,
            "rejected": [{"index": 1, "reason": "occurred_at in the future"}],
            "matched_dose_ids": [],
        }
    )
    assert text.splitlines() == [
        "saved 1, duplicates 0, matched dose(s): none",
        "  rejected event #1: occurred_at in the future",
    ]
    assert format_result({"matched_dose_ids": ["a", "b"]}) == "saved 0, duplicates 0, matched dose(s): a, b"


# ---------------------------------------------------------------- run loop


def test_run_loop_heartbeats_and_polls(client: httpx.Client, api: FakeDeviceApi) -> None:
    sleeps: list[float] = []
    output: list[str] = []
    taken = run_loop(
        client, SERIAL, SECRET, every=5, auto_take=False, max_loops=3, sleep=sleeps.append, out=output.append
    )
    assert taken == 0
    assert sleeps == [5, 5]  # no sleep after the last poll
    assert [r.url.path.rsplit("/", 1)[1] for r in api.requests] == ["heartbeat", "schedule"] * 3
    assert len(output) == 3
    assert api.bodies("/api/v1/device-api/events") == []


def test_run_loop_auto_take_waits_for_planned_time(client: httpx.Client, api: FakeDeviceApi) -> None:
    # Dose at 09:30, taken 10 min late. Poll 1 at 09:31 is too early, poll 2 takes it, poll 3 doesn't again.
    api.server_times = iter(["2026-11-26T09:31:00Z", "2026-11-26T10:00:00Z", "2026-11-26T10:00:30Z"])
    rng = random.Random()
    rng.uniform = lambda a, b: 10.0  # take at 09:40
    output: list[str] = []
    taken = run_loop(
        client,
        SERIAL,
        SECRET,
        every=1,
        auto_take=True,
        max_loops=3,
        sleep=lambda s: None,
        rng=rng,
        out=output.append,
    )
    assert taken == 1
    [body] = api.bodies("/api/v1/device-api/events")  # taken once, not again on poll 3
    assert body["events"][0] == {
        "slot_number": 2,
        "type": "slot_opened",
        "occurred_at": "2026-11-26T09:40:00Z",
    }
    assert any(line.startswith(f"took slot 2 (dose {DOSE_ID})") for line in output)


def test_run_loop_never_sends_future_events(client: httpx.Client, api: FakeDeviceApi) -> None:
    api.schedule = {**SCHEDULE, "server_time": "2026-11-26T09:30:05Z"}
    rng = random.Random()
    rng.uniform = lambda a, b: 0.0  # planned exactly at 09:30:00, server says 09:30:05
    run_loop(client, SERIAL, SECRET, every=1, auto_take=True, max_loops=1, rng=rng, out=lambda s: None)
    [body] = api.bodies("/api/v1/device-api/events")
    assert body["events"][0]["occurred_at"] == "2026-11-26T09:29:50Z"  # closes at server time, not after
    assert body["events"][1]["occurred_at"] == "2026-11-26T09:30:05Z"


def test_run_loop_default_rng_and_no_doses(client: httpx.Client, api: FakeDeviceApi) -> None:
    api.schedule = {**SCHEDULE, "doses": []}
    assert run_loop(client, SERIAL, SECRET, every=1, auto_take=True, max_loops=1, out=lambda s: None) == 0


def test_run_loop_unbounded_until_interrupted(client: httpx.Client, api: FakeDeviceApi) -> None:
    calls = 0

    def sleep(seconds: float) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_loop(client, SERIAL, SECRET, every=1, auto_take=False, sleep=sleep, out=lambda s: None)
    assert calls == 2


# ---------------------------------------------------------------- CLI


def test_cli_schedule(api: FakeDeviceApi, capsys) -> None:
    assert cli(api, "schedule") == 0
    assert "LED blue" in capsys.readouterr().out
    assert api.requests[0].headers["X-Device-Serial"] == SERIAL


def test_cli_heartbeat(api: FakeDeviceApi, capsys) -> None:
    assert cli(api, "--firmware", "9.9.9", "heartbeat") == 0
    assert "heartbeat ok (serial MC-0001, firmware 9.9.9)" in capsys.readouterr().out
    assert api.bodies("/api/v1/device-api/heartbeat") == [{"firmware_version": "9.9.9"}]


def test_cli_take_at(api: FakeDeviceApi, capsys) -> None:
    assert cli(api, "take", "--slot", "2", "--at", "2026-11-26T09:35:00Z") == 0
    out = capsys.readouterr().out
    assert "slot_opened      slot 2  2026-11-26T09:35:00Z" in out
    assert "slot_closed      slot 2  2026-11-26T09:35:15Z" in out
    assert f"matched dose(s): {DOSE_ID}" in out


def test_cli_take_now(api: FakeDeviceApi, capsys, monkeypatch) -> None:
    monkeypatch.setattr(bottle_sim, "utcnow", lambda: NOW)
    assert cli(api, "take", "--slot", "1") == 0
    assert api.bodies("/api/v1/device-api/events")[0]["events"][1]["occurred_at"] == "2026-11-26T10:00:00Z"


def test_cli_take_rejects_bad_timestamp(api: FakeDeviceApi, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli(api, "take", "--slot", "1", "--at", "yesterday")
    assert exc.value.code == 2
    assert "invalid iso_datetime value" in capsys.readouterr().err


def test_cli_offline(api: FakeDeviceApi, capsys) -> None:
    assert cli(api, "offline", "--slot", "1", "--minutes-ago", "45") == 0
    assert "uploaded 3 offline events from 45 min ago" in capsys.readouterr().out
    assert len(api.bodies("/api/v1/device-api/events")[0]["events"]) == 3


def test_cli_offline_invalid_minutes(api: FakeDeviceApi, capsys) -> None:
    assert cli(api, "offline", "--slot", "1", "--minutes-ago", "0") == 1
    assert "error: --minutes-ago must be at least 1" in capsys.readouterr().err


def test_cli_resend(api: FakeDeviceApi, capsys) -> None:
    assert cli(api, "resend", "--slot", "1") == 0
    out = capsys.readouterr().out
    assert "first send:  saved 2, duplicates 0" in out
    assert "second send: saved 0, duplicates 2" in out


def test_cli_run(api: FakeDeviceApi, capsys) -> None:
    sleeps: list[float] = []
    assert (
        cli(api, "run", "--every", "2", "--auto-take", "--max-loops", "2", "--seed", "1", sleep=sleeps.append)
        == 0
    )
    out = capsys.readouterr().out
    assert sleeps == [2.0]
    assert "took slot 2" in out  # server time 10:00 is past 09:30 + at most 20 min
    assert "stopped after 2 poll(s); took 1 dose(s)" in out


def test_cli_run_interrupted(api: FakeDeviceApi, capsys) -> None:
    def sleep(seconds: float) -> None:
        raise KeyboardInterrupt

    assert cli(api, "run", sleep=sleep) == 130
    assert "interrupted" in capsys.readouterr().err


def test_cli_wrong_secret_exits_1(api: FakeDeviceApi, capsys) -> None:
    assert cli(api, "schedule", secret="nope") == 1
    err = capsys.readouterr().err
    assert err.startswith("error: 401 Unauthorized")
    assert "MC-0001" in err


def test_cli_4xx_exits_1(api: FakeDeviceApi, capsys) -> None:
    api.override = lambda request: httpx.Response(404, json={"detail": "Not Found"})
    assert cli(api, "heartbeat") == 1
    assert "error: 404 from POST /api/v1/device-api/heartbeat: Not Found" in capsys.readouterr().err


def test_cli_connection_error_exits_1(api: FakeDeviceApi, capsys) -> None:
    api.override = raising(httpx.ConnectError("refused"))
    assert cli(api, "schedule") == 1
    assert "error: cannot reach" in capsys.readouterr().err


def test_cli_secret_from_environment(api: FakeDeviceApi, monkeypatch, capsys) -> None:
    monkeypatch.setenv("BOTTLE_SECRET", SECRET)
    factory = lambda base: httpx.Client(base_url=base, transport=httpx.MockTransport(api))  # noqa: E731
    assert bottle_sim.main(["--serial", SERIAL, "heartbeat"], client_factory=factory) == 0
    assert api.requests[0].headers["X-Device-Secret"] == SECRET
    assert str(api.requests[0].url).startswith("http://127.0.0.1:8000/")  # default --base-url


def test_cli_missing_secret(monkeypatch, capsys) -> None:
    monkeypatch.delenv("BOTTLE_SECRET", raising=False)
    with pytest.raises(SystemExit) as exc:
        bottle_sim.main(["--serial", SERIAL, "schedule"])
    assert exc.value.code == 2
    assert "--secret is required" in capsys.readouterr().err


def test_make_client() -> None:
    with bottle_sim.make_client("http://example.test:8000") as c:
        assert str(c.base_url) == "http://example.test:8000"
        assert c.timeout.read == 10.0


# ---------------------------------------------------------------- camera bottle (drawer + photo)


def test_drawer_events_have_no_slot_number() -> None:
    events = bottle_sim.drawer_events(NOW)
    assert [e["type"] for e in events] == ["drawer_opened", "drawer_closed"]
    assert all(e["slot_number"] is None for e in events)
    assert events[1]["occurred_at"] == iso(NOW + bottle_sim.CLOSE_AFTER)


def test_parse_strips() -> None:
    assert bottle_sim.parse_strips("10/9, 0,8:back,6/0:front") == [
        (10, 9, "front"),
        (0, 0, "front"),
        (8, 8, "back"),
        (6, 0, "front"),
    ]
    for bad in ("10/11", "x/1", "10/9:sideways"):
        with pytest.raises(Exception, match="slot|side"):
            bottle_sim.parse_strips(bad)


def test_upload_snapshot_sends_one_multipart_photo(api: FakeDeviceApi, client: httpx.Client) -> None:
    result = bottle_sim.upload_snapshot(
        client, SERIAL, SECRET, b"\xff\xd8\xffjpeg", NOW, capture_id="cap-0001"
    )
    assert result["status"] == "queued"
    body = api.requests[-1].content
    for part in (
        b'name="capture_id"',
        b"cap-0001",
        b'name="captured_at"',
        b"2026-11-26T10:00:00Z",
        b'name="trigger"',
        b"drawer_closed",
        b'name="image"; filename="drawer.jpg"',
        b"\xff\xd8\xffjpeg",
    ):
        assert part in body


def test_cli_drawer_with_an_image_file(api: FakeDeviceApi, tmp_path, capsys) -> None:
    photo = tmp_path / "drawer.jpg"
    photo.write_bytes(b"\xff\xd8\xff" + b"0" * 100)
    assert cli(api, "drawer", "--image", str(photo), "--at", "2026-11-26T09:59:00Z") == 0
    events = api.bodies("/api/v1/device-api/events")[0]["events"]
    assert [e["type"] for e in events] == ["drawer_opened", "drawer_closed"]
    upload = [r for r in api.requests if r.url.path.endswith("/snapshots")][0]
    assert b"2026-11-26T09:59:16Z" in upload.content  # 1 s after the drawer closed
    assert "photo uploaded (103 bytes)" in capsys.readouterr().out


def test_cli_drawer_with_a_missing_file(api: FakeDeviceApi, tmp_path, capsys) -> None:
    assert cli(api, "drawer", "--image", str(tmp_path / "nope.jpg")) == 1
    assert "cannot read" in capsys.readouterr().err
    assert api.requests == []


def test_cli_drawer_draws_a_synthetic_photo(api: FakeDeviceApi) -> None:
    assert cli(api, "drawer", "--strips", "10/9,10/10,0,10/10:back", "--layout", "drawer-v1") == 0
    upload = [r for r in api.requests if r.url.path.endswith("/snapshots")][0]
    assert b"\xff\xd8\xff" in upload.content


def test_cli_drawer_sends_a_camera_test_photo_without_events(api: FakeDeviceApi, capsys) -> None:
    assert cli(api, "drawer", "--strips", "4/3,3/3,0,8/8", "--test") == 0
    assert [r.url.path.rsplit("/", 1)[-1] for r in api.requests] == ["snapshots"]
    assert b"data_collection" in api.requests[0].content
    assert "test photo uploaded" in capsys.readouterr().out


def test_the_drawn_camera_of_the_printed_drawer_never_moves() -> None:
    """The slot positions are marked once, so every drawn photo must have the slots in the same place."""
    from computer_vision.tools.synthetic import SlotSpec, make_drawer_photo

    still = {"max_rotation_deg": 0.0, "max_shift_px": 0.0, "max_tilt_px": 0.0}
    specs = [SlotSpec(pockets=4, full=4, columns=1)] * 4
    drawn = [make_drawer_photo(specs, seed=s, hardware_version="drawer-v2", **still) for s in (1, 2)]
    assert drawn[0].slot_edges == drawn[1].slot_edges
    assert bottle_sim.synthetic_photo([(4, 4, "front")] * 4, seed=1) == drawn[0].jpeg
