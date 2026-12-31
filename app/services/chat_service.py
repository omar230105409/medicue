"""Answers for the app's "Ask MediCue" chat.

The chatbot in chatbot/ decides what a question is about and answers from medicine labels. It gets the
question and the names of the patient's medicines, nothing else: no name, no account, no doses. Questions
about the patient's own record ("when is my next dose?") are answered here, from the database, never by a
model.

With CHAT_ENABLED=false, or if the chatbot can't be loaded, the answer is 503 CHAT_UNAVAILABLE and everything
else keeps working. Questions are never written to the log.
"""

import logging
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.core import timeutil
from app.exceptions import AppError
from app.models import Device, DoseLog, Medicine, Schedule, Slot, User
from app.schemas.chat import ChatAnswer, ChatSource
from app.services import dose_generation, dose_service, medicine_service

logger = logging.getLogger(__name__)

CHATBOT_DIR = Path(__file__).resolve().parent.parent.parent / "chatbot"
EMERGENCY_NUMBER = "123"  # ambulance in Egypt
NEXT_DOSE_DAYS = 7
MISSED_DAYS = 7
MAX_LINES = 10


class ChatUnavailable(AppError):
    status_code = 503
    code = "CHAT_UNAVAILABLE"


def _reply(question: str, medicines: list[str]) -> dict:
    """chatbot/medicue_entry.reply, imported on first use: a server without it still starts."""
    if str(CHATBOT_DIR) not in sys.path:
        sys.path.append(str(CHATBOT_DIR))  # last, so its flat module names can't hide the backend's
    from medicue_entry import reply

    return reply(question, medicines=medicines)


def answer(db: Session, user: User, question: str) -> ChatAnswer:
    if not settings.chat_enabled:
        raise ChatUnavailable("The chat isn't available right now. Try again later.")
    medicines = [medicine.name for medicine in medicine_service.list_medicines(db, user)]
    db.commit()  # gives the connection back: looking up a label can take seconds
    try:
        found = _reply(question, medicines)
    except Exception as exc:
        # The type only: the message of an error could quote the question.
        logger.error("chat failed: %s", type(exc).__name__)
        raise ChatUnavailable("The chat isn't available right now. Try again later.") from None

    language = "ar" if found["language"] == "ar" else "en"
    if found["kind"] == "own_data":
        text = _own_data(db, user, found["intent"], found.get("medicine"), language)
        return ChatAnswer(kind="own_data", language=language, answer=text)
    return ChatAnswer(
        kind=found["kind"],
        language=language,
        answer=found["answer"],
        sources=[ChatSource(title=s["title"], url=s.get("url")) for s in found.get("sources") or []],
        emergency_number=EMERGENCY_NUMBER if found["kind"] == "emergency" else None,
    )


# ---------------------------------------------------------------- the patient's own record

TEXTS = {
    "en": {
        "next": "Your next dose is {medicine}, {when}.",
        "due": "{medicine} was due {when} and is not confirmed yet.",
        "no_next": "You have no dose planned in the next 7 days.",
        "taken": "Today you took:",
        "none_taken": "No dose is marked as taken today.",
        "unsure": 'Not sure if you took these. Answer "Did you take it?" in the app:',
        "waiting": "Still to come or not confirmed today: {count}.",
        "missed": "Missed in the last 7 days:",
        "none_missed": "No dose is marked as missed in the last 7 days.",
        "missed_advice": "Don't take extra pills to catch up. Ask your doctor or pharmacist what to do.",
        "pills": "Pills left in your bottle:",
        "no_pills": "No medicine is in your bottle yet.",
        "medicines": "Your medicines:",
        "no_medicines": "You have no medicines in MediCue yet. Add one on the Medicines page.",
        "unknown_medicine": "{medicine} isn't in your bottle.",
        "today": "today at {time}",
        "tomorrow": "tomorrow at {time}",
        "day": "on {date} at {time}",
        "slot": "slot {number}",
        "some_days": "not every day",
    },
    "ar": {
        "next": "جرعتك القادمة هي {medicine}، {when}.",
        "due": "كان موعد {medicine} {when} ولم يتم تأكيد الجرعة بعد.",
        "no_next": "لا توجد جرعات في مواعيدك خلال ٧ أيام القادمة.",
        "taken": "أخذت اليوم:",
        "none_taken": "لا توجد جرعة مسجلة اليوم على أنها أُخذت.",
        "unsure": "غير متأكد أنك أخذت هذه الجرعات. أجب عن سؤال «هل أخذتها؟» في التطبيق:",
        "waiting": "جرعات اليوم التي لم يحن وقتها أو لم تتأكد: {count}.",
        "missed": "الجرعات الفائتة في آخر ٧ أيام:",
        "none_missed": "لا توجد جرعة فائتة في آخر ٧ أيام.",
        "missed_advice": "لا تأخذ حبوبًا إضافية لتعويض الجرعة. اسأل طبيبك أو الصيدلي ماذا تفعل.",
        "pills": "الحبوب الباقية في زجاجتك:",
        "no_pills": "لا يوجد دواء في زجاجتك بعد.",
        "medicines": "أدويتك:",
        "no_medicines": "لا توجد أدوية في MediCue بعد. أضف دواء من صفحة الأدوية.",
        "unknown_medicine": "{medicine} غير موجود في زجاجتك.",
        "today": "اليوم الساعة {time}",
        "tomorrow": "غدًا الساعة {time}",
        "day": "يوم {date} الساعة {time}",
        "slot": "الخانة {number}",
        "some_days": "ليس كل يوم",
    },
}


def _own_data(db: Session, user: User, intent: str, medicine: str | None, language: str) -> str:
    texts = TEXTS[language]
    if intent == "next_dose":
        return _next_dose(db, user, medicine, texts)
    if intent == "taken_today":
        return _taken_today(db, user, medicine, texts)
    if intent == "missed":
        return _missed(db, user, medicine, texts)
    if intent == "pills_left":
        return _pills_left(db, user, medicine, texts)
    today = timeutil.local_today(user.timezone)
    items = [_with_times(m, today, texts) for m in medicine_service.list_medicines(db, user)]
    return _lines(texts["medicines"], items) if items else texts["no_medicines"]


def _with_times(medicine: Medicine, today: date, texts: dict[str, str]) -> str:
    """ "Concor 5 mg: 09:00", from the schedules that still run; only the name without one."""
    running = [s for s in medicine.schedules if s.is_active and (s.end_date is None or s.end_date >= today)]
    if not running:
        return medicine.name
    times = ", ".join(sorted({time for schedule in running for time in schedule.times}))
    daily = all(len(set(s.days_of_week)) == 7 and s.every_n_days == 1 for s in running)
    return f"{medicine.name}: {times}" + ("" if daily else f" ({texts['some_days']})")


def _is(name: str, medicine: str | None) -> bool:
    """Does the question's medicine mean this one? "Glucophage" is "Glucophage 500 mg"."""
    return (
        medicine is None or medicine.casefold() in name.casefold() or name.casefold() in medicine.casefold()
    )


def _lines(title: str, items: list[str]) -> str:
    more = ["…"] if len(items) > MAX_LINES else []
    return "\n".join([title, *(f"• {item}" for item in items[:MAX_LINES] + more)])


def _when(at: datetime, user: User, texts: dict[str, str]) -> str:
    local = at.astimezone(ZoneInfo(user.timezone))
    days = (local.date() - timeutil.local_today(user.timezone)).days
    key = {0: "today", 1: "tomorrow"}.get(days, "day")
    return texts[key].format(date=f"{local:%d/%m/%Y}", time=f"{local:%H:%M}")


def _of(doses: list[DoseLog], medicine: str | None) -> list[DoseLog]:
    return [dose for dose in doses if _is(dose.schedule.medicine.name, medicine)]


def _next_dose(db: Session, user: User, medicine: str | None, texts: dict[str, str]) -> str:
    """The next dose, and before it any dose whose time has passed but that can still be taken."""
    now = timeutil.utcnow()
    doses = dose_service.list_doses(
        db,
        user.id,
        start=now - dose_service.REMOVAL_LOOKAROUND,
        end=now + timedelta(days=NEXT_DOSE_DAYS),
        status="pending",
    )
    doses = _of(doses, medicine)
    past = [dose for dose in doses if dose.scheduled_at < now]
    windows = dose_service.windows_for(db, past)
    lines = [
        texts["due"].format(medicine=d.schedule.medicine.name, when=_when(d.scheduled_at, user, texts))
        for d in past
        if windows[d.id].end >= now
    ]
    coming = [(d.scheduled_at, d.schedule.medicine.name) for d in doses if d.scheduled_at >= now]
    coming = coming or _planned(db, user, medicine)
    if coming:
        first = min(at for at, _ in coming)
        names = " + ".join(sorted({name for at, name in coming if at == first}))
        lines.append(texts["next"].format(medicine=names, when=_when(first, user, texts)))
    return "\n".join(lines) or texts["no_next"]


def _planned(db: Session, user: User, medicine: str | None) -> list[tuple[datetime, str]]:
    """Dose times from the schedules, for the days that have no dose rows yet: those are only made for today
    and tomorrow, so a weekly medicine is missing from them."""
    schedules = db.scalars(
        select(Schedule)
        .join(Schedule.medicine)
        .where(Medicine.user_id == user.id, Medicine.is_active, Schedule.is_active)
    )
    today = timeutil.local_today(user.timezone)
    return [
        (at, schedule.medicine.name)
        for schedule in schedules
        if _is(schedule.medicine.name, medicine)
        for days in range(2, NEXT_DOSE_DAYS + 1)
        for at in dose_generation.dose_times_for_date(schedule, today + timedelta(days=days), user.timezone)
    ]


def _taken_today(db: Session, user: User, medicine: str | None, texts: dict[str, str]) -> str:
    """Doses planned for today, and any other dose taken today: 23:30's pill is often taken after midnight."""
    start, end = timeutil.local_day_bounds_utc(timeutil.local_today(user.timezone), user.timezone)
    around = dose_service.REMOVAL_LOOKAROUND
    rows = _of(dose_service.list_doses(db, user.id, start=start - around, end=end + around), medicine)
    taken, unsure, waiting = [], [], 0
    for dose in rows:
        planned_today = start <= dose.scheduled_at < end
        if dose.status in ("taken", "late"):
            if planned_today or (dose.taken_at and start <= dose.taken_at < end):
                at = _when(dose.taken_at or dose.scheduled_at, user, texts)
                (unsure if dose.needs_confirmation else taken).append(f"{dose.schedule.medicine.name}, {at}")
        elif dose.status == "pending" and planned_today:
            waiting += 1
    lines = [_lines(texts["taken"], taken)] if taken else []
    if unsure:
        lines.append(_lines(texts["unsure"], unsure))
    if waiting:
        lines.append(texts["waiting"].format(count=waiting))
    return "\n".join(lines if taken or unsure else [texts["none_taken"], *lines])


def _missed(db: Session, user: User, medicine: str | None, texts: dict[str, str]) -> str:
    now = timeutil.utcnow()
    start = now - timedelta(days=MISSED_DAYS)
    doses = _of(dose_service.list_doses(db, user.id, start=start, end=now, status="missed"), medicine)
    if not doses:
        return texts["none_missed"]
    newest = [f"{d.schedule.medicine.name}, {_when(d.scheduled_at, user, texts)}" for d in reversed(doses)]
    return f"{_lines(texts['missed'], newest)}\n{texts['missed_advice']}"


def _pills_left(db: Session, user: User, medicine: str | None, texts: dict[str, str]) -> str:
    slots = (
        db.query(Slot)
        .join(Slot.device)
        .where(Device.owner_id == user.id, Slot.medicine_id.is_not(None))
        .order_by(Device.name, Slot.slot_number)
        .all()
    )
    if not slots:
        return texts["no_pills"]
    asked = [slot for slot in slots if _is(slot.medicine.name, medicine)]
    if not asked:
        return texts["unknown_medicine"].format(medicine=medicine)
    items = [
        f"{slot.medicine.name}: {slot.pills_remaining} ({texts['slot'].format(number=slot.slot_number)})"
        for slot in asked
    ]
    return _lines(texts["pills"], items)
