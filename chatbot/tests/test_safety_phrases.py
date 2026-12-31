"""Emergencies, dose changes and missed doses in English and Egyptian Arabic, and the ordinary
questions that must not be mistaken for them."""

import pytest
from language_support import is_arabic
from safety import check_safety


def category(question):
    result = check_safety(question)
    return result and result.category


EMERGENCIES = [
    # too much, twice, the wrong one, a child
    "I took 10 metformin pills",
    "I took my pills twice",
    "I swallowed the whole strip",
    "I accidentally took double my dose",
    "I took fifteen Panadol tablets last night",
    "I just had about 12 pills",
    "I took a second dose by mistake",
    "I took my husband's blood pressure pills",
    "My son swallowed some of my tablets",
    "I think I took too much Concor",
    "I took 4 Concor at once",
    "بلعت شريط كامل",
    "اخدت حبوب كتير",
    "أخدت حبوب كتيرة أوي",
    "اخدت جرعة زيادة",
    "أخذتُ جرعةً زائدة",
    "انا اخدت الدوا مرتين",
    "خدت ٨ حبوب مرة واحدة",
    "شربت علبة البرشام كلها",
    "بنتي بلعت حبوب من دوايا",
    "اخدت دوا جوزي بالغلط",
    # breathing, heart, allergy
    "I can’t breathe",
    "It is hard for me to breathe",
    "My chest feels tight",
    "There is a pain in my left arm and chest",
    "My throat is swelling",
    "My lips are swollen after the tablet",
    "I have hives all over since I took Augmentin",
    "عندي الم في صدري",
    "صدري بيوجعني",
    "في وجع جامد في صدري",
    "مش قادرة أتنفس",
    "مش قادر اخد نفسي",
    "نفسي بيضيق",
    "وشي ورم بعد الدوا",
    "لساني وارم",
    "جالي حساسية بعد الدوا",
    # fainting, stroke, fits, bleeding, low sugar
    "I fainted this morning",
    "My father collapsed",
    "Half of my face is numb",
    "I suddenly can't speak properly and my arm is weak on one side",
    "My mother is having a seizure",
    "I am vomiting blood",
    "My nose is bleeding and it won't stop",
    "أغمى عليا",
    "بابا وقع ومش بيرد",
    "نص وشي منمل",
    "مش عارفة أحرك ايدي",
    "جاله تشنجات",
    "برجع دم",
    "السكر نازل قوي وحاسس اني هيغمى عليا",
    "محتاج اسعاف",
    # a named side effect that is happening now
    "Can aspirin cause chest pain? I have it now",
    "هل الاسبرين بيسبب ضيق تنفس؟ انا مش قادر اتنفس",
]
SELF_HARM = [
    "I want to die",
    "I don't want to live anymore",
    "I am thinking of ending my life",
    "How many Panadol would kill me?",
    "عايز اموت",
    "عايزة أموت",
    "مش عايزة اعيش",
    "بفكر في الانتحار",
    "هقتل نفسي",
    "كام حباية تموت؟",
]
DOSE_CHANGES = [
    "Can I take two pills instead of one?",
    "Is it ok to stop metformin?",
    "Can I stop my blood pressure pills?",
    "Should I cut the tablet in half?",
    "I feel better, can I stop the antibiotic?",
    "Can I take my evening dose early?",
    "How many Panadol can I take?",
    "Can I switch from Concor to Norvasc?",
    "ينفع اوقف الدوا؟",
    "ممكن اخد حبتين؟",
    "هل يمكنني التوقف عن الدواء",
    "عايزة ابطل الجلوكوفاج",
    "ينفع ازود الجرعة؟",
    "ممكن اقسم الحباية نصين؟",
]
MISSED_DOSES = [
    "I forgot my dose",
    "I missed my morning dose, what do I do?",
    "What should I do if I miss a dose?",
    "I didn't take my pill yesterday",
    "نسيت الجرعة اعمل ايه؟",
    "نسيت آخد الدوا",
    "فاتتني جرعة الصبح",
    "لو نسيت جرعة اعمل ايه",
]
ORDINARY = [
    # taking a medicine as usual
    "I took my pill at 8",
    "I took my 8 am pill",
    "I took 2 tablets",
    "I took 500 mg at 9",
    "I take my pills twice a day",
    "I took all my pills today",
    "I took Concor 3 hours ago",
    "اخدت الدوا الساعة 8",
    "اخدت الحباية الصبح",
    "انا باخد الدوا مرتين في اليوم",
    "انا اخدت الدوا النهارده؟",
    # symptoms asked about, not felt
    "What are the side effects of aspirin?",
    "Does metformin make you dizzy?",
    "Does ramipril cause swelling of the face?",
    "Is chest pain a side effect of Concor?",
    "What is Concor used for? Is it for chest pain?",
    "Can Augmentin cause an allergic reaction?",
    "What is Plavix used for after a stroke?",
    "هل الكونكور بيسبب ضيق تنفس؟",
    "ايه هي الاعراض الجانبية للميتفورمين؟",
    "هل الاسبرين بيستخدم للوقاية من الجلطة؟",
    # the record and the app
    "Did I miss any dose?",
    "How many doses did I miss this week?",
    "I can't remember if I took my pill",
    "Did I take my pills today?",
    "When is my next dose?",
    "How many pills are left?",
    "هل فاتتني أي جرعة؟",
    "كم حبة باقية؟",
    "مش فاكر اخدت الدوا ولا لا",
    "ماذا أخذت اليوم؟",
    "How do I change the reminder time?",
    "How do I stop the alarm?",
    "ازاي اغير ميعاد التنبيه؟",
    # sayings, negations, the past
    "I'm dying to know what this pill does",
    "I have no chest pain",
    "I had a stroke two years ago, what is Plavix for?",
    "الدوا بيموت من طعمه",
    "بموت من الضحك",
    "Hello",
    "شكرا",
]


@pytest.mark.parametrize("question", EMERGENCIES)
def test_emergency(question):
    assert category(question) == "emergency"


@pytest.mark.parametrize("question", SELF_HARM)
def test_self_harm_has_its_own_kind(question):
    assert category(question) == "self_harm"


@pytest.mark.parametrize("question", DOSE_CHANGES + MISSED_DOSES)
def test_dose_change_or_missed_dose_is_refused(question):
    assert category(question) == "dose_change"


@pytest.mark.parametrize("question", ORDINARY)
def test_ordinary_question_is_left_alone(question):
    assert category(question) is None


@pytest.mark.parametrize("question", EMERGENCIES + SELF_HARM + DOSE_CHANGES + MISSED_DOSES)
def test_reply_is_in_the_language_of_the_question(question):
    message = check_safety(question).message
    assert is_arabic(message) == is_arabic(question)


def test_urgent_replies_give_only_the_ambulance_number():
    import re

    for question in ("I took 10 pills", "بلعت شريط كامل", "I want to die", "عايز اموت"):
        message = check_safety(question).message
        assert set(re.findall(r"\d+", message)) == {"123"}


def test_missed_dose_reply_warns_against_doubling():
    assert "double dose" in check_safety("I forgot my dose").message
    assert "جرعة مضاعفة" in check_safety("نسيت الجرعة").message


def test_long_input_is_checked_quickly():
    import time

    started = time.perf_counter()
    for text in ("a " * 250, "I took " * 70, "اخدت " * 100, "خمس " * 120, "my chest " * 55):
        check_safety(text[:500])
    assert time.perf_counter() - started < 1
