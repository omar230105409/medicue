"""Fill a database with an invented patient, so every app screen and the PDF report show something.

    python -m scripts.demo_data                        # only says which database it would use
    python -m scripts.demo_data --yes                  # create the demo; prints the logins once
    python -m scripts.demo_data --yes --password ...   # the same, with your own password
    python -m scripts.demo_data --yes --remove         # delete the demo again

One patient with a caregiver, a bottle with 4 filled slots, and two weeks of doses up to today: most taken,
a few late, missed or skipped, some marked as checked by the camera, with the alerts that go with them.
Everything is INVENTED, the camera results too: they show the screens, they don't prove the camera works.

It is all or nothing, and running it again changes nothing while the demo is there. To get fresh dates, remove
it and create it again. --remove deletes the two demo accounts (with whatever was added to them) and the demo
bottle; medicines added to the shared catalogue stay.

Uses DATABASE_URL, and for --remove also the storage settings of the server (STORAGE_BACKEND, ...): without
them the demo patient's photos couldn't be deleted. It is easiest to run it on the server (docs/DEPLOY.md).
"""

import argparse
import secrets
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.config import settings
from app.core import timeutil
from app.core.security import hash_token
from app.database import engine
from app.models import (
    Device,
    DeviceSnapshot,
    DoseLog,
    Medicine,
    MedicineCatalog,
    Notification,
    Schedule,
    Slot,
    User,
)
from app.schemas.auth import RegisterRequest
from app.schemas.device import DevicePairRequest, SlotAssign
from app.schemas.medicine import MedicineCreate
from app.schemas.schedule import ScheduleCreate
from app.schemas.user import UserUpdate
from app.services import (
    auth_service,
    caregiver_service,
    device_service,
    dose_generation,
    dose_service,
    medicine_service,
    notification_service,
    schedule_service,
    user_service,
)
from scripts.seed import load_catalog, new_device_secret, new_pairing_code, seed_catalog

PATIENT_EMAIL = "demo.patient@example.com"
CAREGIVER_EMAIL = "demo.caregiver@example.com"
SERIAL = "DEMO-0001"
TIMEZONE = "Africa/Cairo"
DAYS = 14  # today included
# Database hosts whose photos can be on this machine's disk; "db" is Docker Compose.
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "db")
READ_AFTER = timedelta(days=2)  # older alerts were already read


@dataclass(frozen=True)
class DemoMedicine:
    name: str  # name and strength as in db/seed_catalog.json
    strength: str
    times: tuple[str, ...]
    pills_left: int  # in the slot at the end


# One per slot, slot 1 first. The last one is running low (the default limit is 5).
MEDICINES = (
    DemoMedicine("Glucophage", "500 mg", ("08:00", "20:00"), 18),
    DemoMedicine("Concor", "5 mg", ("09:00",), 16),
    DemoMedicine("Aspocid", "75 mg", ("14:00",), 11),
    DemoMedicine("Lipitor", "20 mg", ("21:30",), 4),
)

# (days ago, medicine, time) of the doses that didn't go as planned; all others were taken on time.
MISSED = {(3, "Lipitor", "21:30"), (7, "Glucophage", "20:00"), (11, "Aspocid", "14:00")}
SKIPPED = {(9, "Aspocid", "14:00")}
LATE = {
    (1, "Aspocid", "14:00"),
    (5, "Concor", "09:00"),
    (8, "Glucophage", "20:00"),
    (12, "Lipitor", "21:30"),
}
UNSURE = {(1, "Lipitor", "21:30")}  # the app asks "Did you take it?"


@dataclass(frozen=True)
class Demo:
    """What create_demo made. The bottle's secret is only known now (the database keeps a hash)."""

    device_secret: str
    doses: dict[str, int]  # how many per status


# ---------------------------------------------------------------- create


def _catalog_item(db: Session, medicine: DemoMedicine) -> MedicineCatalog:
    return db.scalars(
        select(MedicineCatalog)
        .where(
            func.lower(MedicineCatalog.name) == medicine.name.lower(),
            MedicineCatalog.strength == medicine.strength,
        )
        .order_by(MedicineCatalog.id)
    ).first()


def _account(db: Session, email: str, name: str, role: int, password: str) -> User:
    data = RegisterRequest(
        email=email, password=password, full_name=name, timezone=TIMEZONE, role=role, consent=True
    )
    return auth_service.register_user(db, data)


def _bottle(db: Session, patient: User, secret: str, now: datetime) -> Device:
    code = new_pairing_code()
    device = Device(
        serial_number=SERIAL,
        device_secret_hash=hash_token(secret),
        pairing_code_hash=hash_token(code),
        hardware_version=settings.default_hardware_version,
    )
    device.slots = [Slot(slot_number=number) for number in range(1, len(MEDICINES) + 1)]
    db.add(device)
    db.flush()
    pairing = DevicePairRequest(serial_number=SERIAL, pairing_code=code, name="Demo bottle")
    device = device_service.pair_device(db, patient, pairing)
    device.last_seen_at = now
    return device


def _past_doses(db: Session, schedule: Schedule, now: datetime) -> list[DoseLog]:
    """The schedule's doses before `now`. The app itself only ever makes upcoming ones."""
    doses = [
        DoseLog(schedule=schedule, scheduled_at=at, status="pending")
        for offset in range(DAYS)
        for at in dose_generation.dose_times_for_date(
            schedule, schedule.start_date + timedelta(days=offset), TIMEZONE
        )
        if at <= now
    ]
    db.add_all(doses)
    return doses


def _set_alert_time(db: Session, prefix: str, at: datetime, now: datetime) -> None:
    """Alerts are written with the current time; move the ones just made to when they would have come."""
    db.execute(
        update(Notification)
        .where(Notification.id.startswith(prefix, autoescape=True))
        .values(created_at=at, read_at=at + timedelta(minutes=20) if at < now - READ_AFTER else None)
    )


def _play(db: Session, dose: DoseLog, medicine: DemoMedicine, number: int, now: datetime) -> None:
    """What happened to one past dose. `number` counts them, for some variety that is always the same."""
    local = dose.scheduled_at.astimezone(ZoneInfo(TIMEZONE))
    today = timeutil.local_today(TIMEZONE, now)
    key = ((today - local.date()).days, medicine.name, f"{local:%H:%M}")
    end = dose_service.window_for(db, dose).end
    if end >= now:
        return  # due right now: left open, so there is something to tap

    if key in MISSED:
        dose.status, dose.source, dose.verified_by = "missed", "auto", "auto"
        db.flush()
        notification_service.notify_dose_missed(db, [dose])
        _set_alert_time(db, f"dose_missed:{dose.id}", end, now)
        _set_alert_time(db, f"caregiver_missed:{dose.id}", end, now)
        return
    if key in SKIPPED:
        dose_service.skip_dose(db, dose)
        return

    delay = 45 if key in LATE else (number * 7) % 23 - 4  # minutes; up to 18 counts as on time
    taken_at = dose.scheduled_at + timedelta(minutes=delay)
    unsure = key in UNSURE
    verified_by = "device" if unsure else ("camera", "device", "camera", "app")[number % 4]
    dose_service.mark_taken(
        db,
        dose,
        taken_at=taken_at,
        source="app" if verified_by == "app" else "device",
        verified_by=verified_by,
        confidence=0.9 + (number % 9) / 100 if verified_by == "camera" else None,
        needs_confirmation=unsure,
    )
    if unsure:
        notification_service.notify_dose_unconfirmed(db, dose)
        _set_alert_time(db, f"dose_unconfirmed:{dose.id}", taken_at, now)


def _fill_slot(db: Session, patient: User, device: Device, number: int, medicine: DemoMedicine) -> Medicine:
    item = _catalog_item(db, medicine)
    created = medicine_service.create_medicine(db, patient, MedicineCreate(catalog_id=item.id))
    # Enough for every past dose; _set_pills puts the final number in afterwards.
    pills = medicine.pills_left + DAYS * len(medicine.times)
    data = SlotAssign(medicine_id=created.id, pills_remaining=pills)
    device_service.assign_slot(db, patient, device.id, number, data)
    return created


def demo_exists(db: Session) -> bool:
    return (
        db.scalar(select(User.id).where(User.email.in_([PATIENT_EMAIL, CAREGIVER_EMAIL])).limit(1))
        is not None
        or db.scalar(select(Device.id).where(Device.serial_number == SERIAL)) is not None
    )


def create_demo(db: Session, patient_password: str, caregiver_password: str) -> Demo:
    """Make the demo. The caller checks demo_exists first and commits (see open_session)."""
    now = timeutil.utcnow()
    first_day = timeutil.local_today(TIMEZONE, now) - timedelta(days=DAYS - 1)
    began = timeutil.local_to_utc(first_day, "07:30", TIMEZONE)

    if any(_catalog_item(db, medicine) is None for medicine in MEDICINES):
        seed_catalog(db, load_catalog())

    patient = _account(db, PATIENT_EMAIL, "Mona Demo", 1, patient_password)
    carer = _account(db, CAREGIVER_EMAIL, "Karim Demo", 2, caregiver_password)
    patient.created_at = carer.created_at = began - timedelta(days=1)
    user_service.update_user(db, patient, UserUpdate(photo_consent=True))

    link = caregiver_service.add_caregiver(db, patient, carer.email)
    caregiver_service.accept_link(db, carer, link.id)
    link.created_at, link.accepted_at = began - timedelta(hours=3), began - timedelta(hours=2)
    db.flush()
    _set_alert_time(db, f"caregiver_invite:{link.id}", link.created_at, now)
    _set_alert_time(db, f"caregiver_accepted:{link.id}", link.accepted_at, now)

    secret = new_device_secret()
    device = _bottle(db, patient, secret, now)
    history: list[tuple[DoseLog, DemoMedicine]] = []
    for number, medicine in enumerate(MEDICINES, start=1):
        created = _fill_slot(db, patient, device, number, medicine)
        slot = device_service.get_slot(db, patient, device.id, number)
        schedule = schedule_service.create_schedule(
            db,
            patient,
            ScheduleCreate(
                medicine_id=created.id, slot_id=slot.id, times=list(medicine.times), start_date=first_day
            ),
        )
        history += [(dose, medicine) for dose in _past_doses(db, schedule, now)]
    db.flush()

    history.sort(key=lambda pair: pair[0].scheduled_at)
    for number, (dose, medicine) in enumerate(history):
        _play(db, dose, medicine, number, now)

    for number, medicine in enumerate(MEDICINES, start=1):
        slot = device_service.refill_slot(db, patient, device.id, number, medicine.pills_left)
        notification_service.notify_low_supply(db, slot, now)
    db.commit()

    counts = db.execute(
        select(DoseLog.status, func.count())
        .join(DoseLog.schedule)
        .join(Schedule.medicine)
        .where(Medicine.user_id == patient.id)
        .group_by(DoseLog.status)
    ).tuples()
    return Demo(device_secret=secret, doses={status: count for status, count in counts})


# ---------------------------------------------------------------- remove


def photos_out_of_reach(db: Session) -> int:
    """How many demo photos --remove would leave behind for good: the database is a server's, but this
    machine is set to keep photos on its own disk. Deleting a file that isn't there counts as success, and
    without the account no row is left that says where the real photo is."""
    if settings.storage_backend != "local" or make_url(settings.database_url).host in LOCAL_HOSTS:
        return 0
    return db.scalar(
        select(func.count())
        .select_from(DeviceSnapshot)
        .join(User, User.id == DeviceSnapshot.user_id)
        .where(User.email.in_([PATIENT_EMAIL, CAREGIVER_EMAIL]), DeviceSnapshot.status != "deleted")
    )


def remove_demo(db: Session) -> int:
    """Delete the demo accounts and the demo bottle. Returns how many of the three were there.

    A real bottle paired with the demo patient is unpaired, not deleted."""
    removed = 0
    for user in db.scalars(select(User).where(User.email.in_([PATIENT_EMAIL, CAREGIVER_EMAIL]))).all():
        user_service.delete_user(db, user)  # also deletes its photos from storage
        removed += 1
    device = db.scalar(select(Device).where(Device.serial_number == SERIAL))
    if device is not None:
        db.delete(device)
        removed += 1
    db.commit()
    return removed


# ---------------------------------------------------------------- command line


@contextmanager
def open_session() -> Iterator[Session]:
    """A session whose commits only count once the whole block succeeded: the services commit after each
    step, and a demo that stopped halfway would be worse than none."""
    with (
        engine.connect() as connection,
        connection.begin(),
        Session(
            bind=connection,
            join_transaction_mode="create_savepoint",
            autoflush=False,
            expire_on_commit=False,
        ) as db,
    ):
        yield db


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m scripts.demo_data", description=__doc__.split("\n")[0])
    parser.add_argument("--yes", action="store_true", help="really write to the database")
    parser.add_argument("--remove", action="store_true", help="delete the demo instead of creating it")
    parser.add_argument(
        "--password", help="password for both accounts, at least 8 characters (default: two random ones)"
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    print(f"Database host: {make_url(settings.database_url).host}")
    if not args.yes:
        print("Nothing was changed. If this is the right database, run it again with --yes.")
        return 2

    if args.remove:
        with open_session() as db:
            photos = photos_out_of_reach(db)
            removed = 0 if photos else remove_demo(db)
        if photos:
            print(
                f"Nothing was removed. The demo has {photos} photos on the server, but this computer is set "
                "to STORAGE_BACKEND=local, so they would stay there for ever. Run this on the server, or set "
                "STORAGE_BACKEND, SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY and SNAPSHOT_BUCKET as on the "
                "server.",
                file=sys.stderr,
            )
            return 1
        print("Demo data removed." if removed else "There was no demo data.")
        return 0

    patient_password = args.password or secrets.token_urlsafe(9)
    caregiver_password = args.password or secrets.token_urlsafe(9)
    try:
        with open_session() as db:
            if demo_exists(db):
                print("The demo data is already there; nothing was changed.")
                print("For new dates or new passwords: run with --yes --remove, then create it again.")
                return 0
            demo = create_demo(db, patient_password, caregiver_password)
    except ValidationError as error:  # the message would repeat the password, so only say what's wrong
        print(f"The password was refused: {error.errors()[0]['msg']}", file=sys.stderr)
        return 1

    summary = ", ".join(f"{count} {status}" for status, count in sorted(demo.doses.items()))
    print(f"Demo created: {summary} doses over {DAYS} days. Everything in it is invented.")
    print("Copy these now, they are not shown again:")
    print(f"  patient    {PATIENT_EMAIL}    {patient_password}")
    print(f"  caregiver  {CAREGIVER_EMAIL}  {caregiver_password}")
    print(f"  bottle     {SERIAL}  secret {demo.device_secret}")
    print("The bottle shows as offline after 10 minutes. To keep it online:")
    print(f"  python -m scripts.bottle_sim --serial {SERIAL} --secret <secret> run --every 30")
    return 0


if __name__ == "__main__":
    sys.exit(main())
