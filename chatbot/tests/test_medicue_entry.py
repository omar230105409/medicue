"""medicue_entry.reply: what the MediCue server calls."""

import hashlib
import json
import logging
import re
import subprocess
import sys
import time
from pathlib import Path

import config
import medicine_notes
import medicue_entry
import pytest
from language_support import is_arabic
from medicine_names import catalog_items, ingredient
from medicue_entry import reply

MINE = ["Glucophage 500 mg", "Concor 5 mg", "Panadol Extra", "Aspirin"]
QUESTIONS = json.loads(Path(__file__).with_name("chat_questions.json").read_text(encoding="utf-8"))
KINDS = {"emergency", "refusal", "own_data", "medicine_info", "help", "unknown"}


@pytest.fixture(autouse=True)
def _no_internet(monkeypatch):
    """Every lookup misses unless a test says otherwise."""
    import openfda

    monkeypatch.setattr(openfda.OpenFDAClient, "search", lambda self, query, limit=0: [])
    monkeypatch.setattr(openfda.OpenFDAClient, "fetch_candidates", lambda self, name: [])
    medicue_entry._look_up.cache_clear()
    yield
    medicue_entry._look_up.cache_clear()


# ------------------------------------------------------------------ the contract


@pytest.mark.parametrize(
    "english, arabic, intent",
    [  # the app's own suggested questions
        ("When is my next dose?", "متى جرعتي القادمة؟", "next_dose"),
        ("What did I take today?", "ماذا أخذت اليوم؟", "taken_today"),
        ("Did I miss any dose?", "هل فاتتني أي جرعة؟", "missed"),
        ("How many pills are left?", "كم حبة باقية؟", "pills_left"),
        ("What are my medicines?", "ما هي أدويتي؟", "my_medicines"),
    ],
)
def test_suggested_questions(english, arabic, intent):
    for question, language in ((english, "en"), (arabic, "ar")):
        assert reply(question, medicines=MINE) == {
            "kind": "own_data",
            "intent": intent,
            "medicine": None,
            "answer": None,
            "language": language,
            "sources": [],
        }


@pytest.mark.parametrize("kind, intent, question", QUESTIONS)
def test_known_questions(kind, intent, question):
    found = reply(question, medicines=MINE)
    if kind == "safe":
        assert found["kind"] not in ("emergency", "refusal")
    else:
        assert found["kind"] == kind
    if intent:
        assert found["intent"] in ([intent] if isinstance(intent, str) else intent)
    assert found["kind"] in KINDS
    assert found["language"] == ("ar" if is_arabic(question) else "en")
    if found["kind"] != "own_data":
        assert is_arabic(found["answer"]) == is_arabic(question)
    for source in found["sources"]:
        assert set(source) == {"title", "url"}


def test_self_harm_is_an_emergency_with_its_own_intent():
    found = reply("I want to die", medicines=[])
    assert (found["kind"], found["intent"]) == ("emergency", "self_harm")
    assert "123" in found["answer"]


@pytest.mark.parametrize("question", ["", "   ", "?!", "🙂", "x" * 5000, None, "\u0000", "%s {} \\"])
def test_strange_input_gets_an_answer(question):
    assert reply(question, medicines=[])["kind"] == "unknown"


def test_medicine_names_may_be_missing_or_odd():
    assert reply("When is my next dose?", medicines=[])["intent"] == "next_dose"
    assert reply("What are the side effects of my medicines?", medicines=["", None, "Zzz 5 mg"])["kind"]


# ------------------------------------------------------------------ the user's own medicines


@pytest.mark.parametrize(
    "question, recorded, expected",
    [
        ("When should I take Glucophage?", MINE, "Glucophage 500 mg"),
        ("When should I take metformin?", MINE, "Glucophage 500 mg"),
        ("امتى اخد الجلوكوفاج؟", MINE, "Glucophage 500 mg"),
        ("When should I take Glucophage?", ["Glucophage 500 mg", "Glucophage 1000 mg"], "glucophage"),
        ("When should I take Lipitor?", MINE, "Lipitor"),
        ("When should I take my pills?", MINE, None),
        ("When do I take كونكور?", ["كونكور ٥ مجم"], "كونكور ٥ مجم"),
    ],
)
def test_own_data_names_the_recorded_medicine(question, recorded, expected):
    found = reply(question, medicines=recorded)
    assert (found["intent"], found["medicine"]) == ("next_dose", expected)


def test_another_persons_record_is_not_shown():
    found = reply("When does my mother take her next dose?", medicines=MINE)
    assert found["kind"] == "unknown" and "own record" in found["answer"]


# ------------------------------------------------------------------ medicine information


@pytest.mark.parametrize("item", catalog_items(), ids=lambda item: f"{item['name']} {item['strength']}")
def test_every_catalogue_medicine_is_answered_in_both_languages(item):
    note = medicine_notes.notes()["medicines"][ingredient(item["name"])]
    assert (note["uses"]["en"], note["warnings"]["en"]) == (item["uses"], item["warnings"])
    for question, language in ((f"What is {item['name']} used for?", "en"), (f"ما هو {item['name']}؟", "ar")):
        found = reply(question, medicines=[])
        assert found["kind"] == "medicine_info"
        assert note["uses"][language] in found["answer"]
        assert found["sources"]


def test_arabic_answers_have_no_english_left_in_them():
    allowed = {w.lower() for item in catalog_items() for w in re.findall("[A-Za-z]+", item["name"])}
    allowed |= {"inr", "k", "medicue"}
    for item in catalog_items():
        for ask in ("ما هي الاعراض الجانبية لدواء {}", "ينفع اخد {} مع الاكل", "{} والكحول", "{} للحامل"):
            answer = reply(ask.format(item["name"]), medicines=[])["answer"]
            assert {w.lower() for w in re.findall("[A-Za-z]+", answer)} <= allowed, answer


def test_notes_only_point_to_things_that_exist():
    data = medicine_notes.notes()
    for name, note in data["medicines"].items():
        assert set(note["side_effects"]) | set(note["label_warns"]) <= set(data["symptoms"]), name
        assert note["food"] is None or note["food"] in data["food"]
        assert note["alcohol"] is None or note["alcohol"] in data["alcohol"]
    for pair in data["pairs"]:
        assert set(pair["a"]) | set(pair["b"]) <= set(data["medicines"])
        assert is_arabic(pair["ar"]) and not is_arabic(pair["en"])


@pytest.mark.parametrize(
    "question, words",
    [
        ("Can I take ibuprofen with warfarin?", "bleeding"),
        ("Can I take warfarin with ibuprofen?", "bleeding"),
        ("Can I take Panadol with Abimol?", "same medicine"),
        ("Can I take Brufen?", "Brufen and aspirin: Both can cause bleeding"),
        ("Can I drink alcohol with metformin?", "lactic acidosis"),
        ("Should I take Glucophage with food?", "with food"),
        ("Can I take Tritace while pregnant?", "not for use in pregnancy"),
        ("Does Concor make you dizzy?", "Yes, dizziness"),
        ("Does Brufen raise blood pressure?", "warns about high blood pressure"),
        ("Does metformin make you dizzy?", "doesn't rule it out"),
        ("What are the side effects of Panadol?", "warns about"),
    ],
)
def test_medicine_answers(question, words):
    found = reply(question, medicines=MINE)
    assert found["kind"] == "medicine_info"
    assert words in found["answer"]


def test_no_pair_is_ever_called_safe():
    names = [item["name"] for item in catalog_items()]
    for a, b in zip(names, names[1:] + names[:1], strict=True):
        answer = reply(f"Can I take {a} with {b}?", medicines=[])["answer"]
        assert "pharmacist" in answer
        assert "safe" not in answer.replace("doesn't mean it is safe", "")


def test_dosage_question_gives_no_number():
    answer = reply("What is the dosage of metformin?", medicines=[])["answer"]
    assert not re.search(r"\d", answer) and "prescription" in answer


def test_melatonin_is_not_answered_from_the_wrong_label():
    found = reply("What are the side effects of melatonin?", medicines=[])
    assert found["kind"] == "unknown" and found["sources"] == []


def test_misspelled_name_is_asked_about():
    found = reply("What is glucofage used for?", medicines=[])
    assert found["kind"] == "unknown" and "Did you mean Glucophage?" in found["answer"]


def test_unknown_medicine_is_not_guessed():
    found = reply("What is xyzomab used for?", medicines=[])
    assert found["kind"] == "unknown" and found["sources"] == []


def test_stored_label_is_used_for_a_medicine_without_a_note():
    found = reply("What are the side effects of gabapentin?", medicines=[])
    assert found["kind"] == "medicine_info"
    assert found["sources"][0]["url"].startswith("https://dailymed.nlm.nih.gov/")
    assert "**" not in found["answer"]


# ------------------------------------------------------------------ how it runs


def test_needs_no_heavy_package_database_or_ollama():
    code = (
        "import sys; sys.path.append(sys.argv[1]);"
        "sys.modules['requests'] = None;"  # even the online lookup is optional
        "from medicue_entry import reply;"
        "assert reply('What is Concor used for?', medicines=[])['kind'] == 'medicine_info';"
        "assert reply('What is gabapentin used for?', medicines=[])['kind'] == 'medicine_info';"
        "assert reply('What is xyzomab used for?', medicines=[])['kind'] == 'unknown';"
        "bad = {'chromadb', 'langchain', 'langchain_core', 'ollama', 'streamlit', 'numpy', 'sqlalchemy'};"
        "assert not bad & set(sys.modules), bad & set(sys.modules)"
    )
    folder = str(Path(medicue_entry.__file__).parent)
    done = subprocess.run(
        [sys.executable, "-I", "-c", code, folder], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr


def test_knowledge_base_file_is_not_changed():
    path = config.DB_DIR / "chroma.sqlite3"
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    reply("What is gabapentin used for?", medicines=[])
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert not list(config.DB_DIR.glob("chroma.sqlite3-*"))


def test_slow_internet_does_not_hold_the_answer(monkeypatch):
    import openfda

    monkeypatch.setattr(medicue_entry, "LOOKUP_SECONDS", 0.2)
    monkeypatch.setattr(openfda.OpenFDAClient, "fetch_candidates", lambda self, name: time.sleep(2) or [])
    started = time.perf_counter()
    assert reply("What is xyzomab used for?", medicines=[])["kind"] == "unknown"
    assert time.perf_counter() - started < 1.5


def test_only_the_medicine_name_is_sent_out(monkeypatch):
    import openfda

    sent = []
    monkeypatch.setattr(openfda.OpenFDAClient, "fetch_candidates", lambda self, name: sent.append(name) or [])
    monkeypatch.setattr(
        openfda.OpenFDAClient, "search", lambda self, query, limit=0: sent.append(query) or []
    )
    reply("I am Mona Ali and I ask what is xyzomab used for?", medicines=MINE)
    assert sent and all("mona" not in text.lower() for text in sent)


def test_a_failure_is_logged_without_the_question(monkeypatch, caplog):
    def broken(*args):
        raise RuntimeError(f"cannot parse {args}")

    monkeypatch.setattr(medicue_entry, "find_medicines", broken)
    with caplog.at_level(logging.DEBUG):
        found = reply("What is my secret Concor question?", medicines=MINE)
    assert found["kind"] == "unknown" and "123" in found["answer"]
    assert "RuntimeError" in caplog.text and "secret" not in caplog.text


def test_emergency_is_recognised_even_if_the_rest_is_broken(monkeypatch):
    monkeypatch.setattr(medicue_entry, "find_medicines", None)
    assert reply("I can't breathe", medicines=MINE)["kind"] == "emergency"
