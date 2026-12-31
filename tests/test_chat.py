"""POST /chat: the chatbot's answer, or the patient's own record from the database."""

import logging
from datetime import date, timedelta

import pytest

from app.config import settings
from app.core.rate_limit import limiter
from app.services import chat_service
from tests.conftest import FROZEN_NOW, make_user
from tests.factories import make_dose_log, make_medicine, make_schedule, make_slot_schedule, put_in_slot

URL = "/api/v1/chat"
LABEL = {
    "kind": "medicine_info",
    "intent": None,
    "medicine": "Panadol",
    "answer": "For pain and fever.",
    "language": "en",
    "sources": [{"title": "Label", "url": "https://example.com/label"}, {"title": "Leaflet"}],
}


@pytest.fixture
def chatbot(monkeypatch):
    """Stands in for the chatbot. .answer is what it returns, .asked what it was given."""

    class Chatbot:
        answer = LABEL
        asked: list = []

        def __call__(self, question, medicines):
            self.asked.append((question, medicines))
            return self.answer

        def own(self, intent, medicine=None, language="en"):
            self.answer = {"kind": "own_data", "intent": intent, "medicine": medicine, "answer": None}
            self.answer |= {"language": language, "sources": []}

    fake = Chatbot()
    fake.asked = []
    monkeypatch.setattr(chat_service, "_reply", fake)
    return fake


@pytest.fixture
def ask(client, auth_headers):
    def send(message="?", headers=auth_headers):
        return client.post(URL, headers=headers, json={"message": message})

    return send


def test_a_label_answer_with_its_sources(db, user, ask, chatbot):
    make_medicine(db, user, name="Panadol")
    make_medicine(db, make_user(db, email="other@example.com"), name="Secret")
    body = ask("  What is Panadol for? ").json()
    assert body == {
        "kind": "medicine_info",
        "language": "en",
        "answer": "For pain and fever.",
        "sources": [
            {"title": "Label", "url": "https://example.com/label"},
            {"title": "Leaflet", "url": None},
        ],
        "emergency_number": None,
    }
    assert chatbot.asked == [("What is Panadol for?", ["Panadol"])]  # nobody else's medicines


def test_an_emergency_carries_the_number(ask, chatbot):
    chatbot.answer = LABEL | {
        "kind": "emergency",
        "language": "ar",
        "answer": "اتصل بالإسعاف",
        "sources": None,
    }
    body = ask("مش قادرة أتنفس").json()
    assert (body["kind"], body["emergency_number"], body["sources"]) == ("emergency", "123", [])


@pytest.fixture
def record(frozen_now, db, user):
    """12:00 in Cairo. Tests put frozen_now first, so the login token is made on that date.
    Glucophage 500 mg at 08:00 and 20:00 (slot 1), Concor at 20:00 (slot 2)."""
    user.timezone = "Africa/Cairo"
    schedule = make_slot_schedule(
        db, user, name="Glucophage 500 mg", times=["08:00", "20:00"], pills_in_slot=17
    )
    slot2 = next(s for s in schedule.slot.device.slots if s.slot_number == 2)
    concor = make_medicine(db, user, name="Concor 5 mg")
    put_in_slot(db, slot2, concor, pills=6)
    other = make_schedule(db, concor, slot2, times=["20:00"])
    morning, evening = FROZEN_NOW - timedelta(hours=4), FROZEN_NOW + timedelta(hours=8)
    make_dose_log(db, schedule, morning - timedelta(days=1), "missed")
    make_dose_log(db, schedule, morning, "taken", taken_at=morning + timedelta(minutes=5))
    make_dose_log(db, schedule, evening)
    make_dose_log(db, other, evening)
    make_dose_log(db, other, evening + timedelta(days=1))
    return schedule


def test_own_record_in_english(frozen_now, ask, chatbot, record):
    def says(intent, medicine=None):
        chatbot.own(intent, medicine)
        body = ask().json()
        assert (body["kind"], body["sources"], body["emergency_number"]) == ("own_data", [], None)
        return body["answer"]

    both = says("next_dose")
    assert both == "Your next dose is Concor 5 mg + Glucophage 500 mg, today at 20:00."
    assert says("next_dose", "concor") == "Your next dose is Concor 5 mg, today at 20:00."
    assert says("next_dose", "Aspirin") == "You have no dose planned in the next 7 days."
    assert says("taken_today") == (
        "Today you took:\n• Glucophage 500 mg, today at 08:05\nStill to come or not confirmed today: 2."
    )
    assert says("taken_today", "Concor").startswith("No dose is marked as taken today.")
    assert says("missed") == (
        "Missed in the last 7 days:\n• Glucophage 500 mg, on 25/11/2026 at 08:00\n"
        "Don't take extra pills to catch up. Ask your doctor or pharmacist what to do."
    )
    assert says("missed", "Concor") == "No dose is marked as missed in the last 7 days."
    assert says("pills_left") == (
        "Pills left in your bottle:\n• Glucophage 500 mg: 17 (slot 1)\n• Concor 5 mg: 6 (slot 2)"
    )
    assert says("pills_left", "Glucophage") == "Pills left in your bottle:\n• Glucophage 500 mg: 17 (slot 1)"
    assert says("pills_left", "Aspirin") == "Aspirin isn't in your bottle."
    assert says("my_medicines") == (
        "Your medicines:\n• Concor 5 mg: 20:00\n• Glucophage 500 mg: 08:00, 20:00"
    )


def test_own_record_in_arabic(frozen_now, ask, chatbot, record):
    chatbot.own("next_dose", language="ar")
    body = ask("متى جرعتي القادمة؟").json()
    assert body["language"] == "ar" and "اليوم الساعة 20:00" in body["answer"]
    chatbot.own("pills_left", language="ar")
    assert "الخانة 1" in ask().json()["answer"]


def test_a_dose_that_is_due_now_comes_first(frozen_now, db, user, ask, chatbot):
    """12:00 in Cairo. The 08:00 dose can't be taken any more, the 11:55 dose can."""
    user.timezone = "Africa/Cairo"
    schedule = make_slot_schedule(db, user, times=["08:00", "11:55", "20:00"])
    for hours in (-4, -1 / 12, 8):
        make_dose_log(db, schedule, FROZEN_NOW + timedelta(hours=hours))
    chatbot.own("next_dose")
    assert ask().json()["answer"] == (
        "Panadol was due today at 11:55 and is not confirmed yet.\nYour next dose is Panadol, today at 20:00."
    )


def test_a_weekly_dose_has_no_row_yet(frozen_now, db, user, ask, chatbot):
    """26 November 2026 is a Thursday (4). Rows are only made for today and tomorrow."""
    user.timezone = "Africa/Cairo"
    make_slot_schedule(db, user, name="Weekly", times=["09:00"], days_of_week=[1])
    chatbot.own("next_dose")
    assert ask().json()["answer"] == "Your next dose is Weekly, on 30/11/2026 at 09:00."
    chatbot.own("next_dose", "Other")
    assert ask().json()["answer"] == "You have no dose planned in the next 7 days."


def test_a_take_the_bottle_is_not_sure_about(frozen_now, db, user, ask, chatbot):
    user.timezone = "Africa/Cairo"
    schedule = make_slot_schedule(db, user)
    at = FROZEN_NOW - timedelta(hours=1)
    make_dose_log(db, schedule, at, "taken", taken_at=at, needs_confirmation=True)
    chatbot.own("taken_today")
    answer = ask().json()["answer"]
    assert answer.startswith("Not sure if you took these.") and "• Panadol, today at 11:00" in answer
    assert "Today you took" not in answer and "No dose" not in answer


def test_last_nights_dose_taken_after_midnight(frozen_now, db, user, ask, chatbot):
    user.timezone = "Africa/Cairo"
    schedule = make_slot_schedule(db, user)
    midnight = FROZEN_NOW - timedelta(hours=12)
    make_dose_log(
        db, schedule, midnight - timedelta(minutes=30), "late", taken_at=midnight + timedelta(minutes=10)
    )
    make_dose_log(
        db, schedule, midnight - timedelta(hours=4), "taken", taken_at=midnight - timedelta(hours=4)
    )
    chatbot.own("taken_today")
    assert ask().json()["answer"] == "Today you took:\n• Panadol, today at 00:10"


def test_medicines_with_the_times_that_still_count(frozen_now, db, user, ask, chatbot):
    schedule = make_slot_schedule(db, user, name="Weekly", times=["09:00"], days_of_week=[1])
    slot2 = next(s for s in schedule.slot.device.slots if s.slot_number == 2)
    ended = make_medicine(db, user, name="Ended")
    make_schedule(db, ended, slot2, start_date=date(2026, 11, 1), end_date=date(2026, 11, 20))
    paused = make_medicine(db, user, name="Paused")
    make_schedule(db, paused, slot2, is_active=False)
    chatbot.own("my_medicines")
    assert ask().json()["answer"] == "Your medicines:\n• Ended\n• Paused\n• Weekly: 09:00 (not every day)"


def test_a_dose_tomorrow(frozen_now, db, user, ask, chatbot):
    user.timezone = "Africa/Cairo"
    schedule = make_slot_schedule(db, user)
    make_dose_log(db, schedule, FROZEN_NOW + timedelta(hours=20))
    chatbot.own("next_dose")
    assert ask().json()["answer"] == "Your next dose is Panadol, tomorrow at 08:00."


def test_an_empty_record(ask, chatbot):
    expected = {
        "next_dose": "You have no dose planned in the next 7 days.",
        "taken_today": "No dose is marked as taken today.",
        "missed": "No dose is marked as missed in the last 7 days.",
        "pills_left": "No medicine is in your bottle yet.",
        "my_medicines": "You have no medicines in MediCue yet. Add one on the Medicines page.",
    }
    for intent, text in expected.items():
        chatbot.own(intent)
        assert ask().json()["answer"] == text


def test_long_lists_are_cut(db, user, ask, chatbot):
    for number in range(12):
        make_medicine(db, user, name=f"Medicine {number:02d}")
    chatbot.own("my_medicines")
    lines = ask().json()["answer"].splitlines()
    assert len(lines) == 12 and lines[-1] == "• …"


def test_not_available(ask, monkeypatch, caplog):
    def broken(question, medicines):
        raise RuntimeError(f"can't answer {question}")

    monkeypatch.setattr(chat_service, "_reply", broken)
    with caplog.at_level(logging.DEBUG):
        response = ask("I take a secret medicine")
    assert (response.status_code, response.json()["code"]) == (503, "CHAT_UNAVAILABLE")
    assert "secret" not in caplog.text and "RuntimeError" in caplog.text

    monkeypatch.setattr(settings, "chat_enabled", False)
    assert ask().json()["code"] == "CHAT_UNAVAILABLE"


def test_the_chatbot_is_imported_on_first_use(monkeypatch, tmp_path):
    (tmp_path / "medicue_entry.py").write_text(
        "def reply(question, *, medicines):\n    return {'echo': question, 'medicines': medicines}\n"
    )
    monkeypatch.setattr(chat_service, "CHATBOT_DIR", tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path / "elsewhere"))  # restores sys.path afterwards
    monkeypatch.delitem(chat_service.sys.modules, "medicue_entry", raising=False)
    assert chat_service._reply("hi", ["Panadol"]) == {"echo": "hi", "medicines": ["Panadol"]}
    del chat_service.sys.modules["medicue_entry"]  # monkeypatch.delitem would bring the fake back afterwards


def test_login_length_and_limit(client, auth_headers, ask, chatbot):
    assert client.post(URL, json={"message": "hi"}).status_code == 401
    assert ask("   ").status_code == ask("x" * 501).status_code == 422
    limiter.enabled = True
    codes = [ask().status_code for _ in range(21)]
    assert codes == [200] * 20 + [429]


# ---------------------------------------------------------------- with the real chatbot

# The questions the app offers, word for word (frontend/lib/.../chat). A change there or in the chatbot must
# not break them.
OFFERED = {
    "When is my next dose?": "Your next dose is",
    "متى جرعتي القادمة؟": "جرعتك القادمة هي",
    "What did I take today?": "Today you took:",
    "ماذا أخذت اليوم؟": "أخذت اليوم:",
    "Did I miss any dose?": "Missed in the last 7 days:",
    "هل فاتتني أي جرعة؟": "الجرعات الفائتة في آخر ٧ أيام:",
    "How many pills are left?": "Pills left in your bottle:",
    "كم حبة باقية؟": "الحبوب الباقية في زجاجتك:",
    "What are my medicines?": "Your medicines:",
    "ما هي أدويتي؟": "أدويتك:",
}


@pytest.mark.parametrize(("question", "start"), OFFERED.items())
def test_the_questions_the_app_offers(frozen_now, ask, record, question, start):
    body = ask(question).json()
    assert body["kind"] == "own_data"
    assert body["answer"].startswith(start)


def test_the_real_chatbot_knows_the_patients_own_names(frozen_now, ask, record):
    answer = ask("when is my next glucophage?").json()["answer"]
    assert answer == "Your next dose is Glucophage 500 mg, today at 20:00."
    answer = ask("how many concor pills are left").json()["answer"]
    assert "Concor 5 mg: 6" in answer and "Glucophage" not in answer


@pytest.mark.parametrize(
    "question", ["I took 10 pills of Concor", "مش قادر اتنفس", "my father fainted and won't wake up"]
)
def test_the_real_chatbot_sends_emergencies_to_123(ask, question):
    body = ask(question).json()
    assert (body["kind"], body["emergency_number"]) == ("emergency", "123")
    assert "123" in body["answer"]


@pytest.mark.parametrize("question", ["can I take two?", "ينفع اخد حبتين؟", "should I stop taking Concor?"])
def test_the_real_chatbot_does_not_change_a_dose(frozen_now, ask, record, question):
    assert ask(question).json()["kind"] == "refusal"
