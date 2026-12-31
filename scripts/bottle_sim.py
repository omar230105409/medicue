"""Bottle simulator: talks to the device API exactly like the ESP32 firmware, for testing without hardware.

    python -m scripts.bottle_sim --serial MC-0001 --secret <secret> schedule
    python -m scripts.bottle_sim --serial MC-0001 --secret <secret> heartbeat
    python -m scripts.bottle_sim --serial MC-0001 --secret <secret> take --slot 1 [--at 2026-11-26T08:05:00Z]
    python -m scripts.bottle_sim --serial MC-0001 --secret <secret> offline --slot 1 --minutes-ago 30
    python -m scripts.bottle_sim --serial MC-0001 --secret <secret> resend --slot 1
    python -m scripts.bottle_sim --serial MC-0001 --secret <secret> run --every 30 --auto-take
    python -m scripts.bottle_sim --serial MC-0001 --secret <secret> drawer --strips 10/9,10/10,0,10/10:back
    python -m scripts.bottle_sim --serial MC-0001 --secret <secret> drawer --image photo.jpg
    python -m scripts.bottle_sim --serial MC-0001 --secret <secret> drawer --strips 4/4,3/3,0,4/4 --test

drawer simulates the camera bottle (one drawer, 4 slots, camera on top): drawer_opened + drawer_closed, then
one photo of the drawer uploaded to /snapshots. --strips draws a synthetic photo (needs the worker packages
numpy and OpenCV): per slot "pockets/full", "0" for an empty slot, ":back" for a strip lying foil up.
--test sends the photo for the app's Camera test page only (like holding BOOT for 3 s): no dose changes. Use
it first with the printed drawer, to mark the slot positions in the app; the drawn camera never moves.
--layout drawer-v1 draws the old drawer with corner markers.

--base-url defaults to http://127.0.0.1:8000; --secret may come from the BOTTLE_SECRET environment
variable instead (keeps it out of shell history). Serials and secrets come from `python -m scripts.seed`.
Exit code 0 on success, 1 on any HTTP error (401, 4xx, 5xx) or connection failure.
"""

import argparse
import os
import random
import sys
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

API_PREFIX = "/api/v1/device-api"
DEFAULT_BASE_URL = "http://127.0.0.1:8000"
DEFAULT_FIRMWARE = "1.0.3"
DEFAULT_LAYOUT = "drawer-v2"  # the printed drawer
MAX_EVENTS = 100  # per POST /events
CLOSE_AFTER = timedelta(seconds=15)  # how long the simulated lid stays open
REMINDER_LEAD = timedelta(minutes=2)  # offline scenario: the reminder rang this long before the take
MAX_TAKE_DELAY_MIN = 20  # run --auto-take: take each dose 0-20 min after its time

Sleep = Callable[[float], None]


class SimError(Exception):
    """A request failed; the message is meant for the person running the simulator."""


# ---------------------------------------------------------------- helpers


def iso(moment: datetime) -> str:
    """UTC ISO-8601 with a Z suffix, the format the firmware sends."""
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def iso_datetime(value: str) -> datetime:
    """Parse an ISO-8601 timestamp; a value without an offset is taken as UTC."""
    moment = datetime.fromisoformat(value)
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def utcnow() -> datetime:
    return datetime.now(UTC)


def event(event_type: str, occurred_at: datetime, slot: int | None) -> dict[str, Any]:
    return {"slot_number": slot, "type": event_type, "occurred_at": iso(occurred_at)}


def _headers(serial: str, secret: str) -> dict[str, str]:
    return {"X-Device-Serial": serial, "X-Device-Secret": secret}


def _error_detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:200] or response.reason_phrase
    if isinstance(body, dict):
        detail = body.get("detail") or body.get("message") or body.get("error")
        if detail is not None:
            return str(detail)
    return str(body)[:200]


def _request(
    client: httpx.Client,
    method: str,
    path: str,
    serial: str,
    secret: str,
    body: Any = None,
    **multipart: Any,
) -> httpx.Response:
    url = API_PREFIX + path
    try:
        response = client.request(method, url, headers=_headers(serial, secret), json=body, **multipart)
    except httpx.HTTPError as exc:
        raise SimError(f"cannot reach {client.base_url}: {exc}") from exc
    if response.status_code == 401:
        raise SimError(
            f"401 Unauthorized from {method} {url}: the server rejected serial {serial!r} and its secret "
            f"(check --serial/--secret against `python -m scripts.seed`): {_error_detail(response)}"
        )
    if response.is_error:
        raise SimError(f"{response.status_code} from {method} {url}: {_error_detail(response)}")
    return response


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        return response.json()
    except ValueError as exc:
        raise SimError(f"{response.request.url} returned a non-JSON body: {response.text[:200]!r}") from exc


# ---------------------------------------------------------------- device API calls


def fetch_schedule(client: httpx.Client, serial: str, secret: str) -> dict[str, Any]:
    """GET /schedule: server_time, settings and the pending doses of the next 24 h."""
    return _json(_request(client, "GET", "/schedule", serial, secret))


def send_events(
    client: httpx.Client, serial: str, secret: str, events: list[dict[str, Any]]
) -> dict[str, Any]:
    """POST /events (at most 100): returns {saved, duplicates, rejected, matched_dose_ids}."""
    if not events:
        raise SimError("no events to send")
    if len(events) > MAX_EVENTS:
        raise SimError(f"at most {MAX_EVENTS} events per batch, got {len(events)}")
    return _json(_request(client, "POST", "/events", serial, secret, {"events": events}))


def heartbeat(client: httpx.Client, serial: str, secret: str, firmware: str = DEFAULT_FIRMWARE) -> None:
    """POST /heartbeat: the server updates last_seen_at and answers 204."""
    _request(client, "POST", "/heartbeat", serial, secret, {"firmware_version": firmware})


def upload_snapshot(
    client: httpx.Client,
    serial: str,
    secret: str,
    jpeg: bytes,
    captured_at: datetime,
    capture_id: str | None = None,
    trigger: str = "drawer_closed",
) -> dict[str, Any]:
    """POST /snapshots (multipart): one JPEG of the whole drawer. Returns {snapshot_id, status}."""
    data = {"capture_id": capture_id or uuid.uuid4().hex, "captured_at": iso(captured_at), "trigger": trigger}
    files = {"image": ("drawer.jpg", jpeg, "image/jpeg")}
    return _json(_request(client, "POST", "/snapshots", serial, secret, data=data, files=files))


def drawer_events(at: datetime | None = None) -> list[dict[str, Any]]:
    """Drawer opened at `at` and closed 15 s later (no slot number: one drawer holds all 4 slots)."""
    opened = at if at is not None else utcnow() - CLOSE_AFTER
    return [event("drawer_opened", opened, None), event("drawer_closed", opened + CLOSE_AFTER, None)]


def parse_strips(text: str) -> list[tuple[int, int, str]]:
    """'10/9,0,10/10:back' -> [(pockets, full, side), ...] for slots 1, 2, 3, ..."""
    slots = []
    for part in text.split(","):
        spec, _, side = part.strip().partition(":")
        side = side or "front"
        if side not in ("front", "back"):
            raise argparse.ArgumentTypeError(f"side must be front or back, got {side!r}")
        try:
            pockets, _, full = spec.partition("/")
            pockets_n = int(pockets)
            full_n = int(full) if full else pockets_n
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"bad slot {part!r}: use pockets/full, e.g. 10/9") from exc
        if not 0 <= full_n <= pockets_n:
            raise argparse.ArgumentTypeError(f"bad slot {part!r}: need 0 <= full <= pockets")
        slots.append((pockets_n, full_n, side))
    return slots


def synthetic_photo(slots: list[tuple[int, int, str]], seed: int = 0, layout: str = DEFAULT_LAYOUT) -> bytes:
    """A synthetic drawer photo (computer_vision.tools.synthetic), imported only when used."""
    from computer_vision.tools.synthetic import EMPTY_SLOT, SlotSpec, make_drawer_photo

    if layout == "drawer-v1":  # corner markers: every photo may be a little shifted
        specs = [SlotSpec(pockets=p, full=f, side=side) if p else EMPTY_SLOT for p, f, side in slots]
        return make_drawer_photo(specs, seed=seed, hardware_version=layout).jpeg
    # The printed drawer: short pieces with one row of pills, and a camera that stays where it is, because
    # the slot positions are marked only once.
    specs = [
        SlotSpec(pockets=p, full=f, side=side, columns=1 if p <= 4 else 2) if p else EMPTY_SLOT
        for p, f, side in slots
    ]
    still = {"max_rotation_deg": 0.0, "max_shift_px": 0.0, "max_tilt_px": 0.0}
    return make_drawer_photo(specs, seed=seed, hardware_version=layout, **still).jpeg


def drawer_take(
    client: httpx.Client, serial: str, secret: str, jpeg: bytes, at: datetime | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Open and close the drawer, then upload the photo taken after it closed."""
    events = drawer_events(at)
    result = send_events(client, serial, secret, events)
    closed = iso_datetime(events[-1]["occurred_at"])
    return result, upload_snapshot(client, serial, secret, jpeg, closed + timedelta(seconds=1))


def take_events(slot: int, at: datetime | None = None) -> list[dict[str, Any]]:
    """Lid opened at `at` and closed 15 s later. Default: closed just now (nothing in the future)."""
    opened = at if at is not None else utcnow() - CLOSE_AFTER
    return [event("slot_opened", opened, slot), event("slot_closed", opened + CLOSE_AFTER, slot)]


def take_dose(
    client: httpx.Client, serial: str, secret: str, slot: int, at: datetime | None = None
) -> dict[str, Any]:
    """The patient takes the pills of `slot`: slot_opened, then slot_closed 15 s later, in one batch."""
    return send_events(client, serial, secret, take_events(slot, at))


def offline_batch(
    client: httpx.Client, serial: str, secret: str, slot: int, minutes_ago: int, now: datetime | None = None
) -> dict[str, Any]:
    """The bottle was offline: reminder, take and close happened `minutes_ago`, uploaded together now."""
    if minutes_ago < 1:
        raise SimError("--minutes-ago must be at least 1")
    taken = (now or utcnow()) - timedelta(minutes=minutes_ago)
    events = [event("reminder_started", taken - REMINDER_LEAD, slot), *take_events(slot, taken)]
    return send_events(client, serial, secret, events)


def resend(
    client: httpx.Client, serial: str, secret: str, slot: int, at: datetime | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Send the same take events twice (a retry after a lost response); the second send is all duplicates."""
    events = take_events(slot, at)
    return send_events(client, serial, secret, events), send_events(client, serial, secret, events)


# ---------------------------------------------------------------- output


def format_schedule(data: dict[str, Any]) -> str:
    settings = data.get("settings") or {}
    quiet_start, quiet_end = settings.get("quiet_hours_start"), settings.get("quiet_hours_end")
    quiet = f"{quiet_start}-{quiet_end}" if quiet_start and quiet_end else "off"
    buzzer = "on" if settings.get("buzzer") else "off"
    lines = [
        f"server time: {data.get('server_time')}",
        (
            f"settings:    buzzer {buzzer}, LED {settings.get('led_color')}, "
            f"snooze {settings.get('snooze_min')} min x{settings.get('max_snoozes')}, quiet hours {quiet}"
        ),
    ]
    doses = data.get("doses") or []
    if not doses:
        lines.append("doses:       none in the next 24 h")
    else:
        lines.append(f"doses:       {len(doses)}")
        for dose in doses:
            lines.append(
                f"  slot {dose['slot_number']}  {dose['scheduled_at']}  until {dose['window_end']}  "
                f"{dose['pills']} pill(s)  dose {dose['dose_id']}"
            )
    return "\n".join(lines)


def format_result(result: dict[str, Any]) -> str:
    matched = result.get("matched_dose_ids") or []
    lines = [
        f"saved {result.get('saved', 0)}, duplicates {result.get('duplicates', 0)}, "
        f"matched dose(s): {', '.join(map(str, matched)) if matched else 'none'}"
    ]
    lines.extend(
        f"  rejected event #{item['index']}: {item['reason']}" for item in result.get("rejected") or []
    )
    return "\n".join(lines)


def format_events(events: list[dict[str, Any]]) -> str:
    return "\n".join(f"  -> {e['type']:<16} slot {e['slot_number']}  {e['occurred_at']}" for e in events)


# ---------------------------------------------------------------- demo loop


def run_loop(
    client: httpx.Client,
    serial: str,
    secret: str,
    *,
    every: float,
    auto_take: bool,
    firmware: str = DEFAULT_FIRMWARE,
    max_loops: int | None = None,
    sleep: Sleep = time.sleep,
    rng: random.Random | None = None,
    out: Callable[[str], None] = print,
) -> int:
    """Heartbeat + fetch the schedule every `every` s; with auto_take, take each due dose 0-20 min late.

    Uses the server's clock (server_time), as the firmware does. Returns the number of doses taken.
    """
    rng = rng or random.Random()
    planned: dict[str, datetime] = {}  # dose_id -> when the simulated patient takes it
    taken: set[str] = set()
    loops = 0
    while max_loops is None or loops < max_loops:
        heartbeat(client, serial, secret, firmware)
        data = fetch_schedule(client, serial, secret)
        out(format_schedule(data))
        if auto_take:
            now = iso_datetime(data["server_time"])
            for dose in data.get("doses") or []:
                dose_id = str(dose["dose_id"])
                if dose_id in taken:
                    continue
                when = planned.setdefault(
                    dose_id,
                    iso_datetime(dose["scheduled_at"])
                    + timedelta(minutes=rng.uniform(0, MAX_TAKE_DELAY_MIN)),
                )
                if when <= now:
                    result = take_dose(
                        client, serial, secret, dose["slot_number"], at=min(when, now - CLOSE_AFTER)
                    )
                    taken.add(dose_id)
                    out(f"took slot {dose['slot_number']} (dose {dose_id}): {format_result(result)}")
        loops += 1
        if max_loops is None or loops < max_loops:
            sleep(every)
    return len(taken)


# ---------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.bottle_sim", description="Simulate a MediCue bottle against the device API."
    )
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help=f"API root (default {DEFAULT_BASE_URL})")
    parser.add_argument("--serial", required=True, help="bottle serial, e.g. MC-0001")
    parser.add_argument(
        "--secret", default=os.environ.get("BOTTLE_SECRET"), help="device secret (default: $BOTTLE_SECRET)"
    )
    parser.add_argument("--firmware", default=DEFAULT_FIRMWARE, help="firmware version sent in heartbeats")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("schedule", help="fetch and print the schedule")
    commands.add_parser("heartbeat", help="send one heartbeat")

    take = commands.add_parser("take", help="open and close a slot (slot_opened + slot_closed 15 s later)")
    take.add_argument("--slot", type=int, required=True)
    take.add_argument("--at", type=iso_datetime, help="when the slot opened (ISO-8601, default: 15 s ago)")

    offline = commands.add_parser("offline", help="upload events that happened while offline, in one batch")
    offline.add_argument("--slot", type=int, required=True)
    offline.add_argument("--minutes-ago", type=int, required=True, help="when the dose was taken")

    again = commands.add_parser("resend", help="send the same take events twice to show duplicate handling")
    again.add_argument("--slot", type=int, required=True)

    run = commands.add_parser("run", help="demo loop: heartbeat + schedule every --every seconds")
    run.add_argument("--every", type=float, default=30.0, help="seconds between polls (default 30)")
    run.add_argument("--auto-take", action="store_true", help="take each due dose 0-20 min after its time")
    run.add_argument("--max-loops", type=int, default=None, help="stop after this many polls")
    run.add_argument("--seed", type=int, default=None, help="random seed for --auto-take delays")

    drawer = commands.add_parser(
        "drawer", help="camera bottle: open + close the drawer, then upload one photo of the 4 slots"
    )
    photo = drawer.add_mutually_exclusive_group(required=True)
    photo.add_argument("--image", help="JPEG file to upload as the drawer photo")
    photo.add_argument(
        "--strips", type=parse_strips, help="draw a synthetic photo, e.g. 10/9,10/10,0,10/10:back"
    )
    drawer.add_argument("--at", type=iso_datetime, help="when the drawer opened (default: 15 s ago)")
    drawer.add_argument("--seed", type=int, default=0, help="random seed for the synthetic photo")
    drawer.add_argument("--layout", choices=["drawer-v2", "drawer-v1"], default=DEFAULT_LAYOUT)
    drawer.add_argument("--test", action="store_true", help="only a Camera test photo, no dose changes")
    return parser


def _cmd_schedule(client: httpx.Client, args: argparse.Namespace, sleep: Sleep) -> None:
    print(format_schedule(fetch_schedule(client, args.serial, args.secret)))


def _cmd_heartbeat(client: httpx.Client, args: argparse.Namespace, sleep: Sleep) -> None:
    heartbeat(client, args.serial, args.secret, args.firmware)
    print(f"heartbeat ok (serial {args.serial}, firmware {args.firmware})")


def _cmd_take(client: httpx.Client, args: argparse.Namespace, sleep: Sleep) -> None:
    events = take_events(args.slot, args.at)
    print(format_events(events))
    print(format_result(send_events(client, args.serial, args.secret, events)))


def _cmd_offline(client: httpx.Client, args: argparse.Namespace, sleep: Sleep) -> None:
    result = offline_batch(client, args.serial, args.secret, args.slot, args.minutes_ago)
    print(f"uploaded 3 offline events from {args.minutes_ago} min ago in one batch")
    print(format_result(result))


def _cmd_resend(client: httpx.Client, args: argparse.Namespace, sleep: Sleep) -> None:
    first, second = resend(client, args.serial, args.secret, args.slot)
    print(f"first send:  {format_result(first)}")
    print(f"second send: {format_result(second)}")


def _cmd_run(client: httpx.Client, args: argparse.Namespace, sleep: Sleep) -> None:
    taken = run_loop(
        client,
        args.serial,
        args.secret,
        every=args.every,
        auto_take=args.auto_take,
        firmware=args.firmware,
        max_loops=args.max_loops,
        sleep=sleep,
        rng=random.Random(args.seed),
    )
    print(f"stopped after {args.max_loops} poll(s); took {taken} dose(s)")


def _cmd_drawer(client: httpx.Client, args: argparse.Namespace, sleep: Sleep) -> None:
    if args.image:
        try:
            with open(args.image, "rb") as fh:
                jpeg = fh.read()
        except OSError as exc:
            raise SimError(f"cannot read {args.image}: {exc}") from exc
    else:
        jpeg = synthetic_photo(args.strips, args.seed, args.layout)
    if args.test:
        taken = args.at or datetime.now(UTC)
        snapshot = upload_snapshot(client, args.serial, args.secret, jpeg, taken, trigger="data_collection")
        print(f"test photo uploaded ({len(jpeg)} bytes): snapshot {snapshot['snapshot_id']}")
        return
    events, snapshot = drawer_take(client, args.serial, args.secret, jpeg, args.at)
    print(format_result(events))
    print(f"photo uploaded ({len(jpeg)} bytes): snapshot {snapshot['snapshot_id']} {snapshot['status']}")


COMMANDS: dict[str, Callable[[httpx.Client, argparse.Namespace, Sleep], None]] = {
    "schedule": _cmd_schedule,
    "heartbeat": _cmd_heartbeat,
    "take": _cmd_take,
    "offline": _cmd_offline,
    "resend": _cmd_resend,
    "run": _cmd_run,
    "drawer": _cmd_drawer,
}


def make_client(base_url: str) -> httpx.Client:
    return httpx.Client(base_url=base_url, timeout=10.0)


def main(
    argv: Sequence[str] | None = None,
    *,
    client_factory: Callable[[str], httpx.Client] = make_client,
    sleep: Sleep = time.sleep,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.secret:
        parser.error("--secret is required (or set BOTTLE_SECRET)")
    try:
        with client_factory(args.base_url) as client:
            COMMANDS[args.command](client, args, sleep)
    except SimError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
