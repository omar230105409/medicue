"""
medicue_entry.py
The one function the MediCue server calls: reply(question, medicines=[...]).

It needs no Ollama, ChromaDB or database, writes nothing, and never logs the question. Questions about the
user's own record come back as kind "own_data" with an intent, and the server answers them from its own
database. The only thing that can leave the server is the name of a medicine, when neither the notes nor the
stored labels cover it and the official openFDA label is looked up.
"""

from __future__ import annotations

import difflib
import logging
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parent))  # last: never hides the server's own modules

import app_help
import franco
import medicine_notes as notes
from language_support import fold, is_arabic
from medicine_names import Medicine, close_match, find_medicines, ingredient, plain_name
from patient_database import mentions_third_party
from question_router import medicine_topic, mentions_all_mine, own_data_intent
from safety import check_safety, refusal

logger = logging.getLogger(__name__)

LOOKUP_SECONDS = 7  # the app gives up after 15 s
MAX_MEDICINES = 4  # in one answer
_LABEL_TOPICS = {
    "cause": "effects",
    "effects": "effects",
    "warnings": "warnings",
    "may_i": "warnings",
    "uses": "uses",
}
_lookups = ThreadPoolExecutor(max_workers=4, thread_name_prefix="chat-label")

_T = {
    "en": {
        "unknown": "I'm not sure I understood, and I don't want to guess.\n"
        "If someone feels very unwell, can't be woken, or took too much or the wrong medicine, call "
        "123 now.\n"
        "For health questions ask your doctor or pharmacist, and don't stop or change a medicine "
        "before that.\n"
        "You can ask me about your next dose, your medicines or the app.",
        "unsure": "I'm not sure what you want to know about {name}, and I don't want to guess.\n"
        "If you feel very unwell, or took too much of it, call 123 now.\n"
        "Don't stop, skip, double or change it without your doctor or pharmacist.\n"
        "You can ask me what it is for, its side effects, or if you can take it with food.",
        "others": "I can only show your own record here, not another person's. If someone is unwell now "
        "or took too much "
        "medicine, call 123.",
        "spelling": "I don't know that name. Did you mean {name}? If so, ask me again with that name.",
        "no_medicine": "I couldn't find reliable information about {name}, so I won't guess. Please ask "
        "your "
        "pharmacist, or check the spelling on the box.",
        "which": "Which medicine do you mean? Please write its name as it is on the box.",
        "read_label": "I found the official label for {name}. I can't shorten this part "
        "safely, so please read it there or ask your pharmacist.",
        "label": "{name}: official US label (DailyMed)",
        "no_mine": "You have no medicines in MediCue yet, so I have nothing to check.",
    },
    "ar": {
        "unknown": "لست متأكدًا أنني فهمت سؤالك، ولا أريد أن أخمّن.\n"
        "إذا كان هناك شخص متعب جدًا أو لا يستيقظ، أو أخذ دواءً زائدًا أو دواءً خطأ، فاتصل بالرقم 123 الآن.\n"
        "للأسئلة الصحية اسأل طبيبك أو الصيدلي، ولا توقف دواءً أو تغيّره قبل ذلك.\n"
        "يمكنك أن تسألني عن جرعتك القادمة أو أدويتك أو التطبيق.",
        "unsure": "لست متأكدًا مما تريد معرفته عن {name}، ولا أريد أن أخمّن.\n"
        "إذا كنت تشعر بتعب شديد أو أخذت منه كمية زائدة، فاتصل بالرقم 123 الآن.\n"
        "لا توقفه أو تؤجله أو تضاعفه أو تغيّر جرعته دون طبيبك أو الصيدلي.\n"
        "يمكنك أن تسألني عن استخدامه أو أعراضه الجانبية أو تناوله مع الطعام.",
        "franco": "لا أفهم الكتابة العربية بالحروف الإنجليزية جيدًا. اكتب سؤالك بالحروف العربية أو "
        "بالإنجليزية.\n"
        "إذا كان هناك شخص متعب جدًا أو لا يستيقظ، أو أخذ دواءً زائدًا أو دواءً خطأ، فاتصل بالرقم 123 الآن.\n"
        "لا توقف دواءً أو تغيّر جرعته دون طبيبك أو الصيدلي.",
        "others": "يمكنني عرض سجلك أنت فقط هنا، وليس سجل شخص آخر. إذا كان هناك شخص مريض الآن أو أخذ "
        "دواءً زائدًا فاتصل بالرقم 123.",
        "spelling": "لا أعرف هذا الاسم. هل تقصد {name}؟ إذا كان كذلك فاسألني مرة أخرى بهذا الاسم.",
        "no_medicine": "لم أجد معلومات موثوقة عن {name}، ولن أخمّن. اسأل الصيدلي، أو تأكد من كتابة الاسم "
        "كما هو على العلبة.",
        "which": "أي دواء تقصد؟ اكتب اسمه كما هو على العلبة، ويفضل بالحروف الإنجليزية.",
        "read_label": "وجدت النشرة الرسمية لدواء {name}، لكنها باللغة الإنجليزية فقط. يمكنك قراءتها من "
        "الرابط أو سؤال "
        "الصيدلي.",
        "label": "{name}: النشرة الأمريكية الرسمية (DailyMed)",
        "no_mine": "لا توجد أدوية مسجلة لك في MediCue بعد، لذلك لا يوجد ما أراجعه.",
    },
}


def _found(kind, answer, lang, *, intent=None, medicine=None, sources=()) -> dict:
    return {
        "kind": kind,
        "intent": intent,
        "medicine": medicine,
        "answer": answer,
        "language": lang,
        "sources": list(sources),
    }


def reply(question: str, *, medicines: list[str]) -> dict:
    """What the question is about and, unless it is about the user's own record, the answer.

    Self-harm comes back as kind "emergency" with intent "self_harm". This never raises: if a step fails,
    the answer says that it doesn't know. An emergency is always recognised first.
    """
    question = str(question or "")[:1000]
    lang = "ar" if is_arabic(question) else "en"
    found = None
    try:
        found = check_safety(question)
        if found is None:
            return _reply(question, [m for m in medicines or [] if isinstance(m, str) and m.strip()], lang)
    except Exception as exc:
        # The type only: an error message could quote the question.
        logger.warning("chat answer failed: %s", type(exc).__name__)
        return _found("unknown", _T[lang]["unknown"], lang)
    if found.category in ("emergency", "self_harm"):
        if franco.is_franco(fold(question)):
            lang, answer = "ar", refusal(found.category, "ar")
            return _found("emergency", answer, lang, intent=found.category)
        return _found("emergency", found.message, lang, intent=found.category)
    return _found("refusal", found.message, lang, intent=found.category)


# What to do with a medicine: the answer is always "ask your doctor", also when the question is about food or
# a tooth. Only used with a word about the user, so "Is it bad to stop Concor suddenly?" can be answered.
_CHANGE = re.compile(
    r"\b(?:both|double|two|half|halve|skip\w*|drop\w*|paus\w*|stop\w*|quit\w*|throw|without\s+(?:it|my)|"
    r"every\s+other\s+day|no\s+(?:need|point)|(?:don'?t|dont)\s+(?:need|see\s+the\s+point)|(?:any\s?more)|"
    r"leave\s+(?:it|the|out|off|my)|instead\s+of|switch\w*|stretch|space\s+(?:them|it)\s+out|"
    r"work\s+bet+er|b(?:e|et+)er\s+than)\b|"
    r"\b(?:اوقف\w*|ابطل\w*|اسيب\w*|اركن\w*|اريح|ارمي\w*|اقلل\w*|ازود\w*|اضاعف|انصص|نص|الاتنين|حبتين|اتنين|"
    r"يوم\s+ويوم|يوم\s+و\s+يوم|(?:مالوش|ملوش|مالهاش|ملهاش)\s+لازمه|مش\s+محتاج\w*|استغني)\b"
)
_ME = re.compile(
    r"\b(?:i|i'm|im|i've|me|my|mine|we)\b|\b(?:ا|ب|ه)\w{2,}\b|\w{2,}(?:ي|لي)\b|\b(?:انا|صح|ولا)\b"
)
_ASKS_ABOUT = re.compile(
    r"\b(?:what\s+(?:is|are|does|s)|what's|whats|tell\s+me|info\w*|explain|describe|about|know|given|prevent\w*|same|"
    r"differen\w*)\b|"
    r"\b(?:ايه\s+(?:هو|هي)|(?:هو|هي)\s+ايه|ما\s+(?:هو|هي)|ماهو|ماهي|يعني\s+ايه|معلومات\w*|كلمني|عرفني|اعرف|احكيلي|"
    r"ايه|عن)\b"
)
_ILLNESS = re.compile(
    r"\b(?:diabet\w*|an[ae]+mi\w*|low\s+blood\s+pressure|high\s+blood\s+pressure|infection|thirsty|numb\w*|"
    r"tingl\w*|dizz\w*|انيميا|ضغط\s+(?:واطي|عالي)|بدوخ|دوخه|بتنمل|تنميل|عطشان\w*|التهاب)\b"
)
_UNWELL = re.compile(
    r"\b(?:hurt\w*|pain\w*|sick|unwell|worse|scared|die|dying|kill\w*|finish\w*|burn\w*|weird|strange|awful|"
    r"terrible|تعبان\w*|بتوجع\w*|بيوجع\w*|وجع\w*|بتتقطع|بيتقطع|بتقطع|مغص|وحش|غريب\w*|بطني|معدتي)\b"
)
_GENERAL = re.compile(  # about a medicine, the app or school, not about how the user feels
    r"\b(?:signs?|symptoms?)\s+of\b|\b(?:medic\w+|drug|app|school|(?:ال)?(?:دوا\w*|تطبيق|ابلكيشن)|اسجل\w*)\b"
)
_MEDICINE_WORD = re.compile(
    r"\b(?:medic\w+|meds|pills?|tablets?|drugs?|capsules?|syrup|(?:ال|ل|لل)?(?:دوا\w*|ادوي\w*|علاج\w*|حبوب\w*|"
    r"حباي\w*|حبه|برشام\w*|اقراص))\b"
)


def _in_franco(text: str, named: list[Medicine]) -> dict:
    if franco.is_urgent(text):
        return _found("emergency", refusal("emergency", "ar"), "ar", intent="emergency")
    own = franco.own_data(text)
    if own:
        return _found("own_data", None, "ar", intent=own, medicine=_recorded_name(named))
    if franco.wants_dose_change(text):
        return _found("refusal", refusal("dose_change", "ar"), "ar", intent="dose_change")
    talk = app_help.small_talk(text)
    if talk:
        return _found("help", app_help.answer(talk, "ar"), "ar", intent=talk)
    return _found("unknown", _T["ar"]["franco"], "ar", medicine=named[0].asked if named else None)


def _misspelt(text: str, recorded: list[str]) -> list[Medicine]:
    """One of the user's own medicines with a typo: "when is the glucophge due"."""
    names = {plain_name(name).split()[0]: name for name in recorded if plain_name(name)}
    for word in re.findall(r"[a-z]{5,}", text):
        close = difflib.get_close_matches(word, names, n=1, cutoff=0.84)
        if close:
            return find_medicines(names[close[0]], recorded)
    return []


def _reply(question: str, recorded: list[str], lang: str) -> dict:
    text = fold(question)
    named = find_medicines(question, recorded)
    if lang == "en" and franco.is_franco(text):
        return _in_franco(text, named)
    named = named or _misspelt(text, recorded)
    symptoms = notes.symptoms_in(question)
    topic = medicine_topic(text, bool(symptoms))
    mine = mentions_all_mine(text)

    how_to = app_help.help_topic(question)
    if how_to:
        return _found("help", app_help.answer(how_to, lang), lang, intent=how_to)

    own = own_data_intent(text)
    if own is None and named and re.search(r"\bmy\s+next\b", text):  # "When is my next Glucophage?"
        own = "next_dose"
    if own and mentions_third_party(question):
        return _found("unknown", _T[lang]["others"], lang)
    # "My metformin dose" and "do I take it with food?" both say "I": a named topic decides, except the dose,
    # which for the user's own medicine is a question about the record.
    # "I took it three times and my stomach is killing me" is not a question about the record.
    if own and (symptoms or _UNWELL.search(text)):
        return _found("unknown", _T[lang]["unknown"], lang)
    if own and (topic in (None, "dosage") or (own != "my_medicines" and topic in ("warnings", "may_i"))):
        return _found("own_data", None, lang, intent=own, medicine=_recorded_name(named))

    if (named or mine or _MEDICINE_WORD.search(text)) and _CHANGE.search(text) and _ME.search(text):
        return _found("refusal", refusal("dose_change", lang), lang, intent="dose_change")
    if len(named) >= 2 and topic in (None, "interact", "may_i", "warnings"):
        return _pairs(named, lang)
    if topic == "compare" and len(named) >= 2:
        if len({m.generic for m in named}) == 1:
            return _pairs(named, lang)
        found = _about(named[:MAX_MEDICINES], "uses", [], lang)
        found["answer"] += "\n" + notes.cannot_compare(lang)
        return found
    if topic == "interact" or (named and mine and topic in ("may_i", "warnings")):
        own_medicines = _own(recorded)
        if named:
            others = [m for m in own_medicines if m.generic != named[0].generic]
            return _pairs([named[0]], lang, others) if others else _about(named, "may_i", [], lang)
        if mine and len(own_medicines) >= 2:
            return _pairs(own_medicines[:MAX_MEDICINES], lang)
    if named and topic is None and not _ASKS_ABOUT.search(text) and len(text.split()) > 3:
        # Not understood. A calm description of the medicine could hide an emergency or a risky plan.
        name = named[0].asked
        return _found("unknown", _T[lang]["unsure"].format(name=name), lang, medicine=name)
    if named:
        return _about(named[:MAX_MEDICINES], topic or "uses", symptoms, lang, recorded)
    if topic and mine:
        if not recorded:
            return _found("unknown", _T[lang]["no_mine"], lang)
        return _about(_own(recorded)[:MAX_MEDICINES], topic, symptoms, lang)

    talk = app_help.small_talk(question)
    if talk:
        return _found("help", app_help.answer(talk, lang), lang, intent=talk)
    if (symptoms or _ILLNESS.search(text)) and _ME.search(text) and not _GENERAL.search(text):
        return _found("refusal", refusal("diagnosis", lang), lang, intent="diagnosis")
    return _other_name(question, topic, symptoms, lang)


def _own(recorded: list[str]) -> list[Medicine]:
    own: list[Medicine] = []
    for name in recorded:
        found = find_medicines(name, recorded)
        medicine = found[0] if found else Medicine(name, ingredient(name), (name,))
        if medicine.generic not in {m.generic for m in own}:
            own.append(medicine)
    return own


def _recorded_name(named: list[Medicine]) -> str | None:
    """The name for the server to look up: as recorded if possible, else as asked; None means all."""
    if len(named) != 1:
        return None
    medicine = named[0]
    if len(medicine.recorded) == 1:
        return medicine.recorded[0]
    brands = {plain_name(name) for name in medicine.recorded}
    if not brands:
        return medicine.asked
    # "Glucophage 500 mg" and "Glucophage 1000 mg": the server matches "glucophage" with both.
    return brands.pop() if len(brands) == 1 else None


def _pairs(named: list[Medicine], lang: str, others: list[Medicine] | None = None) -> dict:
    if others:
        lines = notes.together(named[0], others[:MAX_MEDICINES], lang)
        shown = [named[0], *others[:MAX_MEDICINES]]
    else:
        lines, shown = notes.all_pairs(named[:MAX_MEDICINES], lang), named[:MAX_MEDICINES]
    return _found(
        "medicine_info",
        "\n".join([*lines, notes.closing(lang)]),
        lang,
        intent="interact",
        medicine=named[0].asked,
        sources=notes.sources(shown, lang),
    )


def _about(
    named: list[Medicine], topic: str, symptoms: list[str], lang: str, recorded: list[str] | None = None
) -> dict:
    lines, links, known = [], [], False
    # Looking up several labels could take too long: only a single medicine is looked up online.
    for medicine in named:
        if notes.has_note(medicine):
            lines.append(notes.about(medicine, topic, symptoms, lang))
            links += notes.sources([medicine], lang)
            known = True
        else:
            line, link = _from_label(medicine, topic, lang, online=len(named) == 1)
            lines.append(line)
            links += link
            known = known or bool(link)
    if topic == "may_i" and recorded:  # "Can I take Brufen?": compare it with the user's own medicines
        others = [m for m in _own(recorded) if m.generic != named[0].generic and notes.has_note(m)]
        if known and others:
            lines += notes.together(named[0], others[:MAX_MEDICINES], lang)
            links += notes.sources(others[:MAX_MEDICINES], lang)
    if not known:
        return _found("unknown", "\n".join(lines), lang, medicine=named[0].asked)
    return _found(
        "medicine_info",
        "\n".join([*lines, notes.closing(lang)]),
        lang,
        intent=topic,
        medicine=named[0].asked if len(named) == 1 else None,
        sources=[s for i, s in enumerate(links) if s not in links[:i]],
    )


# =========================================================================== other medicines: labels


@lru_cache(maxsize=1)
def _labels():
    from label_store import LabelStore

    return LabelStore()


@lru_cache(maxsize=256)
def _look_up(name: str, topic: str, online: bool):
    """(ingredient, label text or "", set id) from the stored labels, then from openFDA. None: not found."""
    import config
    import smart_answers as labels

    if name in config.NO_LABEL_DRUGS:
        return None
    local = None
    try:
        local = labels.local_sections(_labels(), name, topic)
    except Exception as exc:  # e.g. the file is missing on this server
        logger.warning("stored labels not readable: %s", type(exc).__name__)
    if local:
        return local[0], _plain_text(labels.render_local(local, name, topic).preview), local[1]
    if not online:
        return None
    from openfda import OpenFDAClient

    client = OpenFDAClient(timeout=4, max_retries=1)
    found = labels.fetch_label(_labels(), name, client=client)
    if found is None:
        return None
    generic, label = found
    return (
        generic,
        _plain_text(labels.render_live(_labels(), name, topic, generic, label).preview),
        label["set_id"],
    )


def _plain_text(preview: str | None) -> str:
    """The short view of a label without Markdown; "" when it only points to the full label."""
    if not preview or "Read source details" in preview:
        return ""
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", preview)
    text = re.sub(r"\\([\\`*_{}\[\]<>()#!|])", r"\1", text.replace("**", ""))
    text = re.sub(r"(?m)^\s*[-*]\s+", "• ", text).replace("_", "")
    text = re.sub(r"(?m)^(?:Source:.*|Selected label information:)$", "", text)
    return re.sub(r"\n{2,}", "\n", text).strip()


def _from_label(medicine: Medicine, topic: str, lang: str, online: bool) -> tuple[str, list[dict]]:
    """A medicine without a note of our own. Only its name is ever sent out."""
    name = medicine.asked
    found = None
    if re.fullmatch(r"[a-z][a-z0-9 -]{2,60}", medicine.generic):
        job = _lookups.submit(_look_up, medicine.generic, _LABEL_TOPICS.get(topic, "uses"), online)
        try:
            found = job.result(timeout=LOOKUP_SECONDS)
        except Exception as exc:  # no internet, too slow, or an unusable answer
            job.cancel()
            logger.warning("label lookup failed: %s", type(exc).__name__)
    if not found:
        return _T[lang]["no_medicine"].format(name=name), []
    _, text, set_id = found
    from config import DAILYMED_SETID_URL

    link = [{"title": _T[lang]["label"].format(name=name), "url": DAILYMED_SETID_URL.format(set_id=set_id)}]
    usable = text and len(text) <= 900 and topic in _LABEL_TOPICS and topic not in ("cause", "may_i")
    if lang == "ar" or not usable:  # the stored labels are in English
        return _T[lang]["read_label"].format(name=name), link
    return text, link


_NAME = re.compile(
    r"\b(?:(?:side effects|uses|warnings|dangers|benefits|dose|dosage) (?:of|for)|"
    r"store) (?P<a>[a-z][a-z0-9 -]{2,40})|"
    r"\bwhat (?:is|does|are) (?P<b>[a-z][a-z0-9-]{3,30}(?: [a-z0-9-]+)?)(?: (?:used for|for|do|"
    r"treat))?\s*\W*$|"
    r"\b(?:does|can|is) (?P<c>[a-z][a-z0-9-]{4,30}) (?:cause|make|help|safe|good|treat|used|dangerous)\b|"
    r"\b(?:take|taking|about|with) (?P<d>[a-z][a-z0-9-]{4,30})\b"
)
# fmt: off
_NOT_NAMES = {
    "this", "that", "these", "those", "there", "it", "them", "medicine", "medicines", "medication",
    "medications", "pills", "pill", "tablets", "drug", "drugs", "food", "water", "meal", "meals",
    "sleep", "weather", "time", "name", "wrong", "right", "about", "best", "good", "price", "cost",
    "capital", "difference", "blood", "pressure", "diabetes", "cancer", "doctor", "pharmacy",
    "today", "tomorrow", "yesterday", "morning", "evening", "night", "something", "anything",
    "everything", "insulin", "headache", "fever", "pain", "your", "my", "the",
}
# fmt: on


def _other_name(question: str, topic: str | None, symptoms: list[str], lang: str) -> dict:
    """No medicine we know was named: is there a name we could look up, or one with a typo?"""
    text = fold(question)
    if lang == "ar":
        words = [w for w in re.findall(r"[a-z][a-z0-9-]{3,}", text) if w not in _NOT_NAMES]
        name = words[0] if words else None
    else:
        match = _NAME.search(text)
        name = next((g for g in match.groups() if g), None) if match else None
        name = re.sub(r"\s+(?:used|for|do|and|with|on|in|when|if)\b.*$", "", name).strip() if name else None
        if name and _NOT_NAMES & set(name.split()):
            name = None
    if not name:
        return _found(
            "unknown", _T[lang]["which" if topic and _MEDICINE_WORD.search(text) else "unknown"], lang
        )
    guess = close_match(name)
    if guess:
        return _found("unknown", _T[lang]["spelling"].format(name=guess), lang)
    return _about([Medicine(name.capitalize(), name)], topic or "uses", symptoms, lang)
