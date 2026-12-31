"""POST /chat: the chatbot's answer, or the patient's own record from the database."""

import logging
from datetime import timedelta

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
    assert both in (
        "Your next dose is Glucophage 500 mg + Concor 5 mg, today at 20:00.",
        "Your next dose is Concor 5 mg + Glucophage 500 mg, today at 20:00.",
    )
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
    assert says("my_medicines") == "Your medicines:\n• Concor 5 mg\n• Glucophage 500 mg"


def test_own_record_in_arabic(frozen_now, ask, chatbot, record):
    chatbot.own("next_dose", language="ar")
    body = ask("متى جرعتي القادمة؟").json()
    assert body["language"] == "ar" and "اليوم الساعة 20:00" in body["answer"]
    chatbot.own("pills_left", language="ar")
    assert "الخانة 1" in ask().json()["answer"]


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
    monkeypatch.delitem(chat_service.sys.modules, "medicue_entry")


def test_login_length_and_limit(client, auth_headers, ask, chatbot):
    assert client.post(URL, json={"message": "hi"}).status_code == 401
    assert ask("   ").status_code == ask("x" * 501).status_code == 422
    limiter.enabled = True
    codes = [ask().status_code for _ in range(21)]
    assert codes == [200] * 20 + [429]
