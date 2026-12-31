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
        "open_drawer",
        rf"\b(?:{_BOTTLE}|drawer|lid|(?:ال)?(?:علبه|درج))\b.*\b(?:open|close|stuck|jammed|تفتح|يفتح|افتح\w*|تتفتح|بتتقفل|"
        rf"بتتفتح|معلق\w*)\b|\b(?:open|close|افتح|اقفل)\b.*\b(?:{_BOTTLE}|drawer|lid|(?:ال)?(?:علبه|درج))\b",
    ),
    (
        "power",
        rf"\bcharg(?:e|ing|er)\b.*\b{_BOTTLE}|\b{_BOTTLE}\b.*\b(?:charg\w*|battery|power|plug\w*)\b|"
        rf"\b(?:اشحن|شحن|شاحن|كهربا|بطاريه)\b.*{_BOTTLE}|{_BOTTLE}.*\b(?:شحن\w*|تتشحن|كهربا|بطاريه)\b",
    ),
    (
        "wifi",
        r"\b(?:wi\s?-?\s?fi|internet|offline|network|واي\s?فاي|الواي\s?فاي|انترنت)\b",
    ),
    (
        "no_reminder",
        rf"\b(?:didn'?t|didnt|doesn'?t|doesnt|not|never|no|won'?t|wont|isn'?t)\b.{{0,20}}\b(?:ring\w*|remind\w*|"
        rf"beep\w*|sound|{_ALARM})\b|\b{_ALARM}\b.{{0,25}}\b(?:not|didn'?t|doesn'?t|doesnt|stopped)\b|"
        rf"\b(?:مش|ما|لا)\s*(?:بيجيلي|بتجيلي|بيوصلي|بيوصلني|بتوصلني)\b.{{0,15}}\b{_ALARM}|"
        rf"\b(?:مش|ما|لا)\s*(?:\w+\s+)?(?:بيرن\w*|رن\w*|بيفكرني\w*|بينبه\w*)|\bم(?:ا)?(?:رنش|بيرنش|فكرنيش|بيفكرنيش)\b",
    ),
    (
        "sound",
        r"\b(?:beep\w*|buzz\w*|ringing)\b.{0,30}\b(?:stop|off|quiet)\b|"
        r"\b(?:turn\s+off|mute|silence|stop|disable|lower)\b.{0,25}\b(?:sound|noise|beep\w*|buzzer|ringing)\b|"
        r"\b(?:اقفل|اكتم|اوقف|اسكت|اوطي)\b.{0,20}\b(?:ال)?(?:صوت|صفار\w*|زن\w*)\b",
    ),
    (
        "light",
        rf"\b(?:lights?|leds?|blink\w*|flash\w*)\b.*\b(?:{_BOTTLE}|mean\w*|blink\w*|why|what)\b|"
        rf"\b(?:ال)?(?:نور|لمبه|لمبات|ضوء)\b.*\b(?:بينور|بيرعش|بتنور|{_BOTTLE}|يعني)",
    ),
    (
        "language",
        r"\b(?:change|switch|use|make|set|in)\b.*\b(?:language|arabic|english)\b|"
        r"\b(?:اللغه|لغه)\b|\b(?:تطبيق|ابلكيشن|البرنامج|الابلكيشن|التطبيق)\b.*\b(?:عربي|انجليزي|بالعربي|للعربي|للانجليزي)\b",
    ),
    (
        "login",
        r"\b(?:log\s?in|sign\s?in|password|locked\s+out)\b|"
        r"\b(?:باسورد|الباسورد|كلمه\s+(?:ال)?(?:سر|مرور))\b|\b(?:ادخل|افتح|دخول)\b.*\b(?:حسابي|الحساب|حساب)\b",
    ),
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
        r"\b(?:son|daughter|mother|mom|father|dad|wife|husband|brother|sister|doctor|family)\b.{0,15}\b(?:see|"
        r"follow|check|watch)\b.{0,30}\b(?:this|it|app|phone|medic\w+|doses?)\b|"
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
    r"^(?:morning|evening)\b|\b(?:hello|hi|hey|hiya|good\s+(?:morning|evening|afternoon)|how\s+are\s+you|salam|السلام\s+عليكم|"
    r"سلام|اهلا|مرحبا|هاي|هلو|"
    r"صباح\s+(?:ال)?(?:خير|نور|فل)|مسا\s+(?:ال)?(?:خير|نور|فل)|ازيك|عامل\w*\s+ايه|كيف\s+حالك|الو)\b"
)

_ANSWERS = {
    "open_drawer": (
        "Pull the drawer straight out, and push it fully in to close it. If it is stuck, "
        "don't use force: ask someone to help you. Keep the bottle where children can't reach it.",
        "اسحب الدرج إلى الخارج بشكل مستقيم، وادفعه إلى الداخل بالكامل لإغلاقه. إذا كان عالقًا فلا "
        "تستخدم القوة واطلب المساعدة. احفظ الزجاجة بعيدًا عن متناول الأطفال.",
    ),
    "power": (
        "The bottle works while its USB cable is plugged in. After a power cut it needs Wi-Fi "
        "to know the time again.",
        "تعمل الزجاجة وكابل USB موصول بالكهرباء. بعد انقطاع الكهرباء تحتاج إلى الواي فاي لتعرف "
        "الوقت من جديد.",
    ),
    "wifi": (
        "The bottle works with 2.4 GHz Wi-Fi only. Check that the Wi-Fi is on and close to the "
        "bottle. If the Wi-Fi "
        "name or password changed, it must be set again in the bottle, so ask the person who set it "
        "up. Without "
        "Wi-Fi the bottle still reminds you, and it sends your doses later.",
        "الزجاجة تعمل مع شبكة واي فاي 2.4 جيجاهرتز فقط. تأكد أن الشبكة تعمل وقريبة من الزجاجة. إذا "
        "تغيّر اسم الشبكة "
        "أو كلمة السر فيجب ضبطهما في الزجاجة من جديد، فاسأل من قام بإعدادها. بدون واي فاي تظل "
        "الزجاجة تذكّرك، وترسل "
        "جرعاتك لاحقًا.",
    ),
    "no_reminder": (
        'Check three things: the medicine\'s times in Medicines, "Quiet hours" and "Buzzer" in Settings, and '
        "that your phone allows notifications from MediCue. Home shows which doses are still open. "
        "If a dose was "
        "missed, ask your doctor or pharmacist what to do, and don't take a double dose.",
        "تأكد من ثلاثة أشياء: مواعيد الدواء في «الأدوية»، و«ساعات الهدوء» و«الصفارة» في «الإعدادات»، "
        "وأن الهاتف يسمح "
        "بإشعارات MediCue. تظهر الجرعات التي لم تؤخذ في الصفحة الرئيسية. إذا فاتتك جرعة فاسأل طبيبك "
        "أو الصيدلي، ولا "
        "تأخذ جرعة مضاعفة.",
    ),
    "sound": (
        'To make the bottle quiet, open Settings and turn off "Buzzer", or set "Quiet hours". '
        "The light still shows "
        "that a dose is due.",
        "لإسكات الزجاجة افتح «الإعدادات» وأوقف «الصفارة»، أو حدد «ساعات الهدوء». يظل الضوء يخبرك "
        "بموعد الجرعة.",
    ),
    "light": (
        "A light at a slot means that a dose from that slot is due. Take it, close the drawer and "
        "press CONFIRM on "
        "the bottle.",
        "الضوء عند خانة يعني أن موعد جرعة من هذه الخانة قد حان. خذ الجرعة وأغلق الدرج ثم اضغط زر "
        "CONFIRM على الزجاجة.",
    ),
    "language": (
        'Open Settings. Under "Language" choose English or Arabic.',
        "افتح «الإعدادات»، ومن «اللغة» اختر العربية أو الإنجليزية.",
    ),
    "login": (
        "Log in with the same email as before; your medicines are saved in your account. If you "
        "forgot the password, "
        'tap "Forgot password?" on the login page.',
        "سجّل الدخول بنفس البريد الإلكتروني، فأدويتك محفوظة في حسابك. إذا نسيت كلمة المرور فاضغط "
        "«نسيت كلمة المرور؟» "
        "في صفحة الدخول.",
    ),
    "pair_bottle": (
        'On the Home page open "My Bottle", then tap "Pair bottle". Enter the serial number and the '
        "6-digit code you got with the bottle.",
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
