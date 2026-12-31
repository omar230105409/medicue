"""Seed the medicine catalog and register test bottles. Safe to run again.

    python -m scripts.seed                      # catalog + bottles MC-0001..MC-0003, 4 slots each
    python -m scripts.seed --devices 5 --slots 6
    python -m scripts.seed --catalog-only       # same as --devices 0
    python -m scripts.seed --reset-pairing MC-0002   # new pairing code for an unpaired bottle
    python -m scripts.seed --reset-secret MC-0001    # new device secret (reflash the firmware)
    python -m scripts.seed --devices 0 --printed-drawer MC-0001   # this bottle has the printed drawer

Uses DATABASE_URL. Bottle secrets and pairing codes are stored only as hashes, so the plain
values are printed once, when they are created: the secret goes into the bottle firmware and
the pairing code goes to the person who pairs the bottle in the app.
"""

import argparse
import json
import secrets
import sys
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.security import hash_token
from app.database import SessionLocal
from app.exceptions import AppError, Conflict, NotFound
from app.models import Device, MedicineCatalog, Slot

CATALOG_FILE = Path(__file__).resolve().parent.parent / "db" / "seed_catalog.json"
CATALOG_FIELDS = ("name", "generic_name", "strength", "form", "uses", "warnings")
SERIAL_PREFIX = "MC-"


def load_catalog(path: Path = CATALOG_FILE) -> list[dict]:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)["items"]


def _catalog_key(name: str, strength: str | None) -> tuple[str, str]:
    return name.strip().lower(), strength or ""


def seed_catalog(db: Session, items: Sequence[dict]) -> int:
    """Insert items whose (lower(name), strength) is not in the catalog yet. Returns how many were added."""
    existing = {
        _catalog_key(name, strength)
        for name, strength in db.execute(select(MedicineCatalog.name, MedicineCatalog.strength))
    }
    added = 0
    for item in items:
        key = _catalog_key(item["name"], item.get("strength"))
        if key in existing:
            continue
        db.add(MedicineCatalog(**{field: item.get(field) for field in CATALOG_FIELDS}))
        existing.add(key)
        added += 1
    db.commit()
    return added


def new_device_secret() -> str:
    return secrets.token_urlsafe(32)


def new_pairing_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def serial_for(number: int) -> str:
    return f"{SERIAL_PREFIX}{number:04d}"


def seed_devices(db: Session, count: int, slots: int) -> list[tuple[str, str, str]]:
    """Create bottles MC-0001..MC-<count> that don't exist yet, each with `slots` empty slots.

    Returns (serial, plain secret, plain pairing code) for the NEW bottles only; existing
    bottles are left untouched.
    """
    serials = [serial_for(n) for n in range(1, count + 1)]
    existing = set(db.scalars(select(Device.serial_number).where(Device.serial_number.in_(serials))))
    created = []
    for serial in serials:
        if serial in existing:
            continue
        secret, code = new_device_secret(), new_pairing_code()
        device = Device(
            serial_number=serial,
            device_secret_hash=hash_token(secret),
            pairing_code_hash=hash_token(code),
            hardware_version=settings.default_hardware_version,
        )
        device.slots = [Slot(slot_number=n) for n in range(1, slots + 1)]
        db.add(device)
        created.append((serial, secret, code))
    db.commit()
    return created


def _get_device(db: Session, serial: str) -> Device:
    device = db.scalar(select(Device).where(Device.serial_number == serial))
    if device is None:
        raise NotFound(f"No bottle with serial {serial}.", code="DEVICE_NOT_FOUND")
    return device


def reset_pairing(db: Session, serial: str) -> str:
    """Give an unpaired bottle a new pairing code (e.g. after it was unpaired). Returns the plain code."""
    device = _get_device(db, serial)
    if device.owner_id is not None:
        raise Conflict(f"{serial} is paired with an account; unpair it first.", code="DEVICE_ALREADY_PAIRED")
    code = new_pairing_code()
    device.pairing_code_hash = hash_token(code)
    db.commit()
    return code


def reset_secret(db: Session, serial: str) -> str:
    """Replace a bottle's secret; the firmware must be reflashed. Returns the plain secret."""
    device = _get_device(db, serial)
    secret = new_device_secret()
    device.device_secret_hash = hash_token(secret)
    db.commit()
    return secret


def set_printed_drawer(db: Session, serial: str) -> None:
    """Switch a bottle to the printed drawer's layout. Its owner then marks the slots in the app."""
    device = _get_device(db, serial)
    device.hardware_version = settings.default_hardware_version
    device.slot_positions = None
    db.commit()


def _print_table(title: str, rows: list[tuple[str, str, str]]) -> None:
    headers = ("SERIAL", "PAIRING CODE (app)", "DEVICE SECRET (firmware)")
    widths = [max(len(h), *(len(row[i]) for row in rows)) for i, h in enumerate(headers)]
    line = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    print(title)
    print(line)
    print("| " + " | ".join(h.ljust(w) for h, w in zip(headers, widths, strict=True)) + " |")
    print(line)
    for row in rows:
        print("| " + " | ".join(v.ljust(w) for v, w in zip(row, widths, strict=True)) + " |")
    print(line)


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m scripts.seed", description=__doc__.split("\n")[0])
    parser.add_argument(
        "--devices", type=int, default=3, metavar="N", help="test bottles MC-0001.. (default 3)"
    )
    parser.add_argument("--slots", type=int, default=4, metavar="N", help="slots per new bottle (default 4)")
    parser.add_argument("--catalog-only", action="store_true", help="seed the catalog only (= --devices 0)")
    parser.add_argument("--catalog-file", type=Path, default=CATALOG_FILE, help="catalog JSON to load")
    parser.add_argument(
        "--reset-pairing",
        action="append",
        default=[],
        metavar="SERIAL",
        help="new pairing code for an UNPAIRED bottle (repeatable)",
    )
    parser.add_argument(
        "--reset-secret",
        action="append",
        default=[],
        metavar="SERIAL",
        help="new device secret for a bottle (repeatable)",
    )
    parser.add_argument(
        "--printed-drawer",
        action="append",
        default=[],
        metavar="SERIAL",
        help="the bottle has the 3D-printed drawer; mark its slots in the app afterwards (repeatable)",
    )
    args = parser.parse_args(argv)
    if args.devices < 0:
        parser.error("--devices must be 0 or more")
    if args.slots < 1:
        parser.error("--slots must be at least 1")
    if args.catalog_only:
        args.devices = 0
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    db = SessionLocal()
    try:
        items = load_catalog(args.catalog_file)
        added = seed_catalog(db, items)
        print(f"Catalog: added {added}, already present {len(items) - added}.")

        if args.devices:
            created = seed_devices(db, args.devices, args.slots)
            print(f"Bottles: created {len(created)}, already present {args.devices - len(created)}.")
            if created:
                rows = [(serial, code, secret) for serial, secret, code in created]
                _print_table("New bottles. Copy these now: they are stored only as hashes.", rows)

        failed = False
        resets = []
        for serial in args.reset_pairing:
            try:
                resets.append((serial, reset_pairing(db, serial), "(unchanged)"))
            except AppError as exc:
                print(f"Error: {exc.detail}", file=sys.stderr)
                failed = True
        for serial in args.reset_secret:
            try:
                resets.append((serial, "(unchanged)", reset_secret(db, serial)))
            except AppError as exc:
                print(f"Error: {exc.detail}", file=sys.stderr)
                failed = True
        for serial in args.printed_drawer:
            try:
                set_printed_drawer(db, serial)
                print(f"{serial}: drawer layout {settings.default_hardware_version}.")
            except AppError as exc:
                print(f"Error: {exc.detail}", file=sys.stderr)
                failed = True
        if resets:
            _print_table("Reset values. Copy these now: they are stored only as hashes.", resets)
        return 1 if failed else 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
