"""
medicine_notes.py
Short answers about medicines, in English and Arabic, from medicine_notes.json.

The facts are the ones in MediCue's catalogue and in the official US label of each medicine; nothing is
generated. No answer gives a dose, says that two medicines are safe together, or fills a gap: when the
notes do not cover something, the answer says so and points to the pharmacist.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from itertools import combinations
from pathlib import Path

import config
from language_support import fold
from medicine_names import Medicine

NOTES_PATH = Path(__file__).with_name("medicine_notes.json")

_T = {
    "en": {
        "uses": "{name} is used for: {text}",
        "warnings": "Good to know: {text}",
        "effects": "Common side effects of {name}: {text}.",
        "warned": "The official label of {name} warns about: {text}.",
        "high_dose": "Side effects of {name} mostly mean the dose is too high: {text}.",
        "effects_unknown": "I don't have a side-effect list for {name}. Please read the leaflet in the "
        "box or ask "
        "your pharmacist.",
        "effects_help": "Not everyone gets them. Tell your doctor or pharmacist about any effect that is "
        "strong or "
        "doesn't go away.",
        "yes": "Yes, {symptom} is a listed side effect of {name}.",
        "warns": "The official label of {name} warns about {symptom}.",
        "allergy": "Any medicine can cause an allergic reaction. Swelling of the face or throat, or "
        "trouble breathing, "
        "is an emergency: call 123.",
        "maybe": "{symptom} is not among the common side effects I have for {name}. That doesn't rule it "
        "out.",
        "feel": "If you have it now, tell your doctor or pharmacist. If it is severe, call 123.",
        "no_food": "I have no note about food for {name}. Follow the leaflet in the box or ask your "
        "pharmacist.",
        "no_drink": "I have no note about that food or drink with {name}. Ask your pharmacist.",
        "no_alcohol": "I have no note about alcohol with {name}. Ask your pharmacist before you drink.",
        "avoid_pregnancy": "{name} is not for use in pregnancy. If you are pregnant or planning a "
        "pregnancy, call "
        "your doctor before the next dose.",
        "ask_pregnancy": "Ask your doctor before you take {name} while pregnant or breastfeeding. I "
        "can't tell you "
        "that it is safe.",
        "storage": "I have no storage note for {name}. Follow what is written on the box, and ask your "
        "pharmacist "
        "if it isn't clear.",
        "dosage": "I can't tell you how much {name} to take. Follow your prescription or the leaflet in "
        "the box, "
        "and ask your doctor or pharmacist if you are not sure.",
        "same": "{a} and {b} contain the same medicine ({generic}). Taking both can mean too much of it. "
        "Ask your "
        "doctor or pharmacist before taking them together.",
        "pair": "{a} and {b}: {text} Ask your doctor or pharmacist before taking them together.",
        "pair_unknown": "I have no warning in my notes about {a} with {b}, but that doesn't mean it is "
        "safe. Ask "
        "your pharmacist before taking them together.",
        "checked": "I checked my notes for: {names}. They don't cover every combination, so ask your "
        "pharmacist to check "
        "all your medicines together.",
        "compare": "I can't say which one is better for you. Your doctor can.",
        "alone": "Before you take {name}, check with your doctor or pharmacist that it suits you.",
        "end": "This is general information, not advice for your own case.",
        "label": "{name}: official US label (DailyMed)",
        "catalogue": "MediCue medicine list",
        "contains": "{name} (contains {generic})",
        "sep": ", ",
    },
    "ar": {
        "uses": "{name} يُستخدم في: {text}",
        "warnings": "من المهم أن تعرف: {text}",
        "effects": "الأعراض الجانبية الشائعة لدواء {name}: {text}.",
        "warned": "تحذر النشرة الرسمية لدواء {name} من: {text}.",
        "high_dose": "الأعراض الجانبية لدواء {name} تعني غالبًا أن الجرعة عالية: {text}.",
        "effects_unknown": "ليست لديّ قائمة بالأعراض الجانبية لدواء {name}. اقرأ النشرة داخل العلبة أو "
        "اسأل الصيدلي.",
        "effects_help": "لا تظهر عند كل الناس. أخبر طبيبك أو الصيدلي عن أي عرض شديد أو مستمر.",
        "yes": "نعم، {symptom} من الأعراض الجانبية المذكورة لدواء {name}.",
        "warns": "تحذر النشرة الرسمية لدواء {name} من: {symptom}.",
        "allergy": "أي دواء قد يسبب حساسية. تورم الوجه أو الحلق أو صعوبة التنفس حالة طارئة: اتصل بالرقم 123.",
        "maybe": "{symptom}: ليس من الأعراض الجانبية الشائعة المسجلة عندي لدواء {name}، لكن هذا لا ينفي "
        "حدوثه.",
        "feel": "إذا كنت تشعر به الآن فأخبر طبيبك أو الصيدلي، وإذا كان شديدًا فاتصل بالرقم 123.",
        "no_food": "ليست لديّ معلومة عن الطعام مع {name}. اتبع النشرة داخل العلبة أو اسأل الصيدلي.",
        "no_drink": "ليست لديّ معلومة عن هذا الطعام أو المشروب مع {name}. اسأل الصيدلي.",
        "no_alcohol": "ليست لديّ معلومة عن الكحول مع {name}. اسأل الصيدلي أولًا.",
        "avoid_pregnancy": "{name} لا يُستخدم أثناء الحمل. في حالة الحمل أو التخطيط له، يجب الاتصال "
        "بالطبيب قبل الجرعة "
        "القادمة.",
        "ask_pregnancy": "يجب سؤال الطبيب قبل تناول {name} أثناء الحمل أو الرضاعة. لا أستطيع أن أقول إنه "
        "آمن.",
        "storage": "ليست لديّ معلومة عن حفظ {name}. اتبع المكتوب على العلبة، واسأل الصيدلي إذا لم يكن واضحًا.",
        "dosage": "لا أستطيع أن أحدد لك كمية {name}. اتبع وصفة الطبيب أو النشرة داخل العلبة، واسأل طبيبك "
        "أو الصيدلي "
        "إذا لم تكن متأكدًا.",
        "same": "{a} و{b} يحتويان على نفس المادة ({generic}). تناولهما معًا قد يعني جرعة زائدة. اسأل "
        "طبيبك أو الصيدلي "
        "قبل تناولهما معًا.",
        "pair": "{a} و{b}: {text} اسأل طبيبك أو الصيدلي قبل تناولهما معًا.",
        "pair_unknown": "لا يوجد عندي تحذير مسجل عن {a} مع {b}، لكن هذا لا يعني أنهما آمنان معًا. اسأل "
        "الصيدلي قبل "
        "تناولهما معًا.",
        "checked": "راجعت ملاحظاتي عن: {names}. لكنها لا تغطي كل الاحتمالات، فاطلب من الصيدلي مراجعة كل "
        "أدويتك معًا.",
        "compare": "لا أستطيع أن أحدد أيهما أفضل لك. طبيبك يستطيع ذلك.",
        "alone": "قبل تناول {name}، تأكد من طبيبك أو الصيدلي أنه مناسب لك.",
        "end": "هذه معلومات عامة وليست نصيحة لحالتك.",
        "label": "{name}: النشرة الأمريكية الرسمية (DailyMed)",
        "catalogue": "قائمة أدوية MediCue",
        "contains": "{name} (يحتوي على {generic})",
        "sep": "، ",
    },
}


_EFFECTS = {"common": "effects", "warned": "warned", "high_dose": "high_dose"}


@lru_cache(maxsize=1)
def notes() -> dict:
    return json.loads(NOTES_PATH.read_text(encoding="utf-8"))


def has_note(medicine: Medicine) -> bool:
    return medicine.generic in notes()["medicines"]


def symptoms_in(question: str) -> list[str]:
    """Symptoms the question names ("does it make you dizzy" -> ["dizziness"])."""
    text = fold(question)
    return [key for key, s in notes()["symptoms"].items() if re.search(s["asked"], text)]


def _generic(medicine: Medicine, lang: str) -> str:
    note = notes()["medicines"].get(medicine.generic)
    return note["name_ar"] if note and lang == "ar" else medicine.generic


def _full_name(medicine: Medicine, lang: str) -> str:
    """ "Glucophage (contains metformin)"; just "Metformin" when the ingredient itself was asked about."""
    generic = _generic(medicine, lang)
    if medicine.asked.lower() == medicine.generic:
        return generic if lang == "ar" else medicine.asked
    return _T[lang]["contains"].format(name=medicine.asked, generic=generic)


def _short_name(medicine: Medicine, lang: str) -> str:
    return _generic(medicine, lang) if medicine.asked.lower() == medicine.generic else medicine.asked


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def about(medicine: Medicine, topic: str, symptoms: list[str], lang: str) -> str:
    """One medicine, one topic, without the closing line."""
    t, data, note = _T[lang], notes(), notes()["medicines"][medicine.generic]
    name, short = _full_name(medicine, lang), _short_name(medicine, lang)
    warnings = t["warnings"].format(text=note["warnings"][lang])
    effects = [data["symptoms"][key][lang] for key in note["side_effects"]]
    if topic == "effects":
        if not effects:
            return " ".join([t["effects_unknown"].format(name=name), warnings])
        return " ".join(
            [
                t[_EFFECTS[note["effects_are"]]].format(name=name, text=t["sep"].join(effects)),
                t["effects_help"],
            ]
        )
    if topic == "cause":
        lines = []
        for key in symptoms:
            if key == "allergy":
                lines.append(t["allergy"])
                continue
            line = t["yes"] if key in note["side_effects"] else t["maybe"]
            if key in note["label_warns"] or (
                key in note["side_effects"] and note["effects_are"] == "warned"
            ):
                line = t["warns"]
            lines.append(_capital(line.format(symptom=data["symptoms"][key][lang], name=name)))
        return " ".join([*lines, t["feel"]])
    if topic == "food":
        return (
            " ".join([f"{name}:", data["food"][note["food"]][lang]])
            if note["food"]
            else t["no_food"].format(name=name)
        )
    if topic == "drink":
        if "grapefruit" in note["warnings"]["en"]:  # the only drink the notes say something about
            return f"{name}. {warnings}"
        return " ".join([t["no_drink"].format(name=name), warnings])
    if topic == "alcohol":
        found = note["alcohol"] and data["alcohol"][note["alcohol"]][lang]
        return f"{name}: {found}" if found else t["no_alcohol"].format(name=name)
    if topic == "pregnancy":
        avoid = "pregnancy" in note["warnings"]["en"]
        return t["avoid_pregnancy" if avoid else "ask_pregnancy"].format(name=name)
    if topic in ("storage", "dosage"):
        return t[topic].format(name=name)
    if topic == "warnings":
        return f"{name}. {warnings}"
    if topic == "may_i":
        return " ".join([t["alone"].format(name=short), warnings])
    return " ".join([t["uses"].format(name=name, text=note["uses"][lang]), warnings])


def _warning(a: Medicine, b: Medicine, lang: str) -> str | None:
    """What the notes say against taking two medicines together."""
    t = _T[lang]
    names = {"a": _capital(_short_name(a, lang)), "b": _short_name(b, lang)}
    shared = set(a.generic.split(" + ")) & set(b.generic.split(" + "))
    if shared:
        generic = next(iter(shared))
        note = notes()["medicines"].get(generic)
        return t["same"].format(**names, generic=note["name_ar"] if note and lang == "ar" else generic)
    for pair in notes()["pairs"]:
        if (a.generic in pair["a"] and b.generic in pair["b"]) or (
            b.generic in pair["a"] and a.generic in pair["b"]
        ):
            return t["pair"].format(**names, text=pair[lang])
    return None


def together(medicine: Medicine, others: list[Medicine], lang: str) -> list[str]:
    """One medicine with some others. Never says that they are safe together."""
    t = _T[lang]
    lines, silent = [], []
    for other in others:
        warning = _warning(medicine, other, lang)
        if warning:
            lines.append(warning)
        else:
            silent.append(_short_name(other, lang))
    if silent:
        lines.append(t["pair_unknown"].format(a=_short_name(medicine, lang), b=t["sep"].join(silent)))
    return lines


def all_pairs(medicines: list[Medicine], lang: str) -> list[str]:
    """Several medicines with each other: the warnings, or one line that there is none in the notes."""
    if len(medicines) == 2:
        return together(medicines[0], medicines[1:], lang)
    warnings = [w for a, b in combinations(medicines, 2) if (w := _warning(a, b, lang))]
    names = _T[lang]["sep"].join(_short_name(m, lang) for m in medicines)
    return [*warnings, _T[lang]["checked"].format(names=names)]


def cannot_compare(lang: str) -> str:
    return _T[lang]["compare"]


def closing(lang: str) -> str:
    return _T[lang]["end"]


def sources(medicines: list[Medicine], lang: str) -> list[dict]:
    """Where the facts come from: the label of each medicine, or MediCue's own list."""
    found = []
    for medicine in medicines:
        note = notes()["medicines"].get(medicine.generic)
        if note and note["set_id"]:
            title = _T[lang]["label"].format(name=_capital(_generic(medicine, lang)))
            found.append({"title": title, "url": config.DAILYMED_SETID_URL.format(set_id=note["set_id"])})
        elif note:
            found.append({"title": _T[lang]["catalogue"], "url": None})
    return [s for i, s in enumerate(found) if s not in found[:i]]
