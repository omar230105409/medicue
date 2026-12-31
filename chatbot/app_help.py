"""
app_help.py
Greetings, thanks and "how do I ...?" questions about the MediCue app.

The steps use the words on the app's own screens. If a screen changes, change them here too.
"""

from __future__ import annotations

import re

from language_support import fold

_BOTTLE = r"(?:bottle|device|زجاج\w*|ازاز\w*|قزاز\w*|جهاز\w*)"
_ALARM = r"(?:reminders?|alarms?|notifications?|alerts?|تنبيه\w*|منبه\w*|تذكير\w*|اشعار\w*)"
_AR_MEDICINE = r"(?:ال|لل)?(?:دوا\w*|ادوي\w*|علاج\w*|برشام\w*)"

_TOPICS = (
    (
        "pair_bottle",
        rf"\b(?:connect|pair|link|set\s*up|setup|add|register|activate)\w*\b.*\b{_BOTTLE}\b|"
        rf"\b{_BOTTLE}\b.*\b(?:connect|pair|link)\w*\b|"
        rf"\b(?:ا|ن)?(?:ربط|اربط|وصل|اوصل|توصيل|شبك|اشبك|اضيف|اضافه|افعل|اشغل|"
        rf"اركب)\w{{0,2}}\b.*\b(?:ال)?{_BOTTLE}|\b(?:pairing|serial)\b|"
        rf"\b(?:ال)?{_BOTTLE}\b.*\b(?:بتتصل|متصله|بتوصل|مبتتصلش|تتصل)\b|"
        r"\b(?:اوصل|توصيل|اربط|ربط|اشبك)\b.*\b(?:ال|بال)?(?:علبه|موبايل|تليفون|بلوتوث|واي\s?فاي)\b",
    ),
    (
        "caregiver",
        r"\bcare\s?(?:giver|taker)s?\b|\b(?:add|invite|share|let|allow)\b.*\b(?:family|son|daughter|"
        r"mother|mom|father|dad|wife|husband|"
        r"brother|sister|doctor|someone|relative)\b|\bمرافق\w*|\b(?:اضيف|اضافه|ادعو|اعزم|اشارك|يتابع\w*|"
        r"تتابع\w*)\b.*\b(?:ابني|بنتي|"
        r"امي|ابويا|جوزي|مراتي|اخويا|اختي|الدكتور|حد|عيلتي|اهلي)\b",
    ),
    (
        "reminder",
        rf"\b(?:change|edit|set|move|stop|turn|adjust|add|create|make|mute|delete|snooze)\b.*\b{_ALARM}\b|"
        r"\b(?:change|edit|set|move|adjust)\b.*\btimes?\b|"
        rf"\b(?:اغير|اعدل|اضبط|اظبط|اوقف|اقفل|اعمل|احط|اضيف|اشغل|الغي|تغيير|تعديل|ضبط)\b.*\b(?:ال|"
        rf"لل)?{_ALARM}|"
        r"\b(?:اغير|اعدل|تغيير|تعديل|اظبط|اضبط)\b.*\b(?:ميعاد|مواعيد|موعد|معاد)",
    ),
    (
        "add_medicine",
        r"\b(?:add|enter|register|insert|input|save|put)\b.*\b(?:medicines?|medications?|meds|pills?|"
        r"drugs?|prescription)\b|"
        r"\bnew\s+(?:medicine|medication|pill|drug)\b|"
        rf"\b(?:اضيف|اضافه|ادخل|ادخال|اسجل|تسجيل|احط|اكتب)\b.*\b{_AR_MEDICINE}\b",
    ),
    (
        "edit_medicine",
        r"\b(?:edit|update|rename|correct)\b.*\b(?:medicines?|medications?|meds|pills?)\b|"
        rf"\b(?:اعدل|تعديل|احدث)\b.*\b{_AR_MEDICINE}\b",
    ),
    (
        "abilities",
        r"\bwhat\s+(?:can|do)\s+you\s+(?:do|help|know|answer)\b|\bhow\s+(?:can|do)\s+you\s+(?:help|"
        r"work)\b|\bwho\s+are\s+you\b|"
        r"\bwhat\s+are\s+you\b|\bwhat\s+(?:can|should)\s+i\s+ask\b|\bhow\s+(?:do\s+i|to)\s+use\s+(?:this|"
        r"the|you|medicue)\b|\bcan\s+you\s+help\b|"
        r"\bwhat\s+is\s+medicue\b|\b(?:i\s+need|need\s+some)\s+help\s*$|^help\W*$|"
        r"\b(?:بتعمل|تعمل|تقدر|بتقدر|تستطيع|يمكنك|بتعرف|ممكن)\s+(?:تعمل\s+|تساعد\w*\s*|لي\s+)?(?:ايه|"
        r"ماذا|في\s+ايه|تساعد\w*)|\b(?:انت|انتي)\s+مين\b|"
        r"\bمين\s+(?:انت|انتي)\b|\bمن\s+انت\b|\bماذا\s+(?:يمكنك|تستطيع|تفعل)\b|"
        r"\bاسالك\s+(?:عن\s+)?(?:ايه|ماذا)\b|^مساعده\W*$|^ساعدني\W*$|"
        r"\bكيف\s+(?:تساعد\w*|استخدم)\b|\bازاي\s+استخدم\b",
    ),
)
_COMPILED = tuple((topic, re.compile(pattern)) for topic, pattern in _TOPICS)
_THANKS = re.compile(
    r"\b(?:thanks?|thank\s*you|thx|ty|great|perfect|شكر\w*|متشكر\w*|تسلم\w*|ميرسي|مرسي|جزاك\w*)\b"
)
_BYE = re.compile(r"\b(?:bye|goodbye|good\s?night|see\s+you|مع\s+السلامه|باي|تصبح\w*\s+علي\s+خير)\b")
_HELLO = re.compile(
    r"\b(?:hello|hi|hey|hiya|good\s+(?:morning|evening|afternoon)|how\s+are\s+you|salam|السلام\s+عليكم|"
    r"سلام|اهلا|مرحبا|هاي|هلو|"
    r"صباح\s+(?:ال)?(?:خير|نور|فل)|مسا\s+(?:ال)?(?:خير|نور|فل)|ازيك|عامل\w*\s+ايه|كيف\s+حالك|الو)\b"
)

_ANSWERS = {
    "pair_bottle": (
        'On the Home page open "My Bottle", then tap "Pair bottle". Enter the serial number and the '
        "6-digit code shown on the bottle's screen.",
        "من الصفحة الرئيسية افتح «زجاجتي»، ثم اضغط «ربط الزجاجة». اكتب الرقم التسلسلي والكود المكون من 6 "
        "أرقام الظاهر على "
        "شاشة الزجاجة.",
    ),
    "caregiver": (
        'Open Profile, then "My Caregivers", and tap "Invite caregiver". Enter their email address.',
        "افتح الملف الشخصي، ثم «المرافقون»، واضغط «دعوة مرافق». اكتب بريده الإلكتروني.",
    ),
    "reminder": (
        "Open Medicines and tap the medicine. There you can change its reminder times. Keep the times "
        "your doctor gave you.",
        "افتح «الأدوية» واضغط على الدواء. من هناك يمكنك تغيير مواعيد التذكير. التزم بالمواعيد التي حددها "
        "طبيبك.",
    ),
    "add_medicine": (
        'On the Home page tap "Add medicine". Enter its name, its strength and the reminder '
        "times, then save.",
        "من الصفحة الرئيسية اضغط «إضافة دواء». اكتب اسم الدواء وتركيزه ومواعيد التذكير، ثم احفظ.",
    ),
    "edit_medicine": (
        "Open Medicines and tap the medicine to see it and change it.",
        "افتح «الأدوية» واضغط على الدواء لعرضه وتعديله.",
    ),
    "abilities": (
        'I can tell you about your own medicines ("When is my next dose?", "How many pills are left?"), '
        'give short information about a medicine ("What are the side effects of Concor?") and help you '
        "use the app. I can't diagnose or change a dose. In an emergency call 123.",
        "أستطيع أن أخبرك عن أدويتك («متى جرعتي القادمة؟»، «كم حبة باقية؟»)، وأن أعطيك معلومات قصيرة عن "
        "دواء («ما هي الأعراض "
        "الجانبية لكونكور؟»)، وأن أساعدك في استخدام التطبيق. لا أستطيع التشخيص أو تغيير الجرعة. في "
        "الطوارئ اتصل بالرقم 123.",
    ),
    "hello": (
        "Hello! You can ask me about your next dose, your medicines or how to use the app.",
        "أهلًا بك! يمكنك أن تسألني عن جرعتك القادمة أو أدويتك أو طريقة استخدام التطبيق.",
    ),
    "thanks": (
        "You're welcome. Ask me any time.",
        "على الرحب والسعة. اسألني في أي وقت.",
    ),
    "bye": ("Goodbye, and take care.", "مع السلامة، مع تمنياتنا لك بالصحة."),
}


def help_topic(question: str) -> str | None:
    """The app question being asked, if any."""
    text = fold(question)
    return next((topic for topic, pattern in _COMPILED if pattern.search(text)), None)


def small_talk(question: str) -> str | None:
    """hello / thanks / bye, for a short message that asks nothing else."""
    text = fold(question)
    if len(text.split()) > 8:
        return None
    for topic, pattern in (("thanks", _THANKS), ("bye", _BYE), ("hello", _HELLO)):
        if pattern.search(text):
            return topic
    return None


def answer(topic: str, lang: str) -> str:
    return _ANSWERS[topic][lang == "ar"]
