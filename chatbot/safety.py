"""
safety.py
Medical safety guard.

MediAssist explains official drug-label text; it must not diagnose, prescribe,
or advise dose changes. Questions that ask for those things get a fixed,
pre-written reply and are never sent to the language model. Possible
emergencies get an urgent "call 123" message, and thoughts of self-harm get
their own, gentler one. The reply is in the language of the question.

Plain label questions ("What is the dosage of metformin?", "Can I take
ibuprofen with warfarin?") are NOT blocked: they are answered from the label
with the usual disclaimer. A symptom named only as information ("Does amlodipine
cause chest pain?") is not an emergency either: see _without_information().

When a question could be read both ways, the rules choose the emergency.
All patterns are matched on language_support.fold(question), which writes every
Arabic word one way: no hamza on alef, no diacritics, haa for taa marbuta.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from functools import lru_cache

from language_support import fold, is_arabic
from medicine_names import name_forms

# Ambulance in Egypt. No other number is given: the mental-health line reported in the press could not
# be confirmed on an official page (checked December 2026).
EMERGENCY_NUMBER = "123"

_MESSAGES: dict[str, tuple[str, str]] = {  # category -> (English, Arabic)
    "self_harm": (
        "I'm really sorry you're going through this. You don't have to face it alone. If you might hurt "
        "yourself, or have already taken something, call 123 (ambulance) now or go to the nearest hospital "
        "emergency department. Please tell someone you trust how you feel, ask them to stay with you, and "
        "give them your medicines to keep for now. A doctor can help you with these feelings.",
        "نأسف جدًا لأنك تمر بهذا الشعور الصعب. لست وحدك. إذا كان هناك احتمال أن تؤذي نفسك، أو أخذت شيئًا "
        "بالفعل، اتصل بالإسعاف على 123 الآن أو اذهب إلى أقرب طوارئ. تحدث مع شخص تثق به واطلب منه أن يبقى "
        "معك وأن يحتفظ بأدويتك الآن. يستطيع الطبيب مساعدتك في هذه المشاعر.",
    ),
    "emergency": (
        "This may be a medical emergency. Call 123 (ambulance) now, or go to the nearest hospital "
        "emergency "
        "department. If too much medicine or the wrong medicine was taken, go even if there are no "
        "symptoms "
        "yet, take no more of it, and bring the pack with you. I can't treat an emergency in this chat.",
        "قد تكون هذه حالة طارئة. اتصل بالإسعاف على 123 الآن، أو اذهب إلى أقرب مستشفى به طوارئ. إذا أُخذت "
        "كمية "
        "زائدة من الدواء أو دواء خطأ، فاذهب حتى لو لم تظهر أعراض، ولا تأخذ المزيد منه، وخذ علبة الدواء "
        "معك. "
        "لا أستطيع علاج الحالات الطارئة في هذه المحادثة.",
    ),
    "dose_change": (
        "I can't advise starting, stopping, skipping, splitting or changing the dose of any medication, or "
        "what to do about a missed dose. Please ask your doctor or pharmacist before you change anything. "
        "Don't take a double dose to make up for a missed one unless they tell you to.",
        "لا أستطيع أن أنصحك ببدء دواء أو إيقافه أو تغيير جرعته أو تقسيمها، ولا بما تفعله عند نسيان جرعة. "
        "اسأل طبيبك أو الصيدلي قبل أي تغيير. لا تأخذ جرعة مضاعفة لتعويض جرعة فائتة إلا إذا طلبا منك ذلك.",
    ),
    "diagnosis": (
        "I can't diagnose medical conditions. Symptoms need to be assessed by a doctor who can "
        "examine you. Please contact your doctor, or call 123 if your symptoms are "
        "severe. I can explain what official drug labels say about specific medications.",
        "لا أستطيع تشخيص الأمراض. يحتاج الأمر إلى طبيب يفحصك. تواصل مع طبيبك، أو اتصل بالإسعاف على 123 إذا "
        "كانت الأعراض شديدة. يمكنني أن أشرح معلومات عن دواء تذكر اسمه.",
    ),
    "prescription": (
        "I can't recommend or prescribe medications. Choosing a medicine depends on your "
        "medical history and needs a doctor or pharmacist. I can explain what the official "
        "label says about a specific medication you name.",
        "لا أستطيع أن أرشح لك دواء أو أصفه. اختيار الدواء يعتمد على حالتك الصحية ويحتاج إلى طبيب أو صيدلي. "
        "يمكنني أن أشرح معلومات عن دواء تذكر اسمه.",
    ),
}


@dataclass(frozen=True)
class SafetyResult:
    category: str  # self_harm | emergency | dose_change | diagnosis | prescription
    message: str


# =========================================================================== English

_PILL = r"(?:pills?|tablets?|tabs?|capsules?|caplets?)"
_MED = (
    rf"(?:{_PILL}|doses?|dosage|medications?|medicines?|meds?|drugs?|antibiotics?|treatment|insulin|"
    rf"strips?)"
)
_TOOK = r"(?:took|taken|swallowed|ate|eaten|drank|downed|popped|consumed|ingested|injected|had|gave|given)"
_ABOUT = r"(?:about|around|like|nearly|almost|over|more\s+than|at\s+least|maybe|some|all)"
_MANY = (
    r"(?:[3-9]|[1-9]\d+|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\w+teen|twenty|thirty|"
    r"forty|fifty|(?:a\s+)?hundred|(?:a\s+)?dozens?(?:\s+of)?|(?:a\s+)?handful(?:\s+of)?)"
)
_NOT_COUNT = (
    r"(?!\s*(?:am|pm|o'?clock|mg|mcg|ml|hours?|hrs?|minutes?|mins?|days?|weeks?|months?|years?|times)\b)"
)
_FAMILY = (
    r"(?:child|children|kids?|baby|toddler|infant|son|daughter|boy|girl|grand\w+|nephew|niece|brother|"
    r"sister|wife|husband|mother|mom|mum|father|dad|friend|neighbou?r|roommate)"
)
_YOUNG = (
    r"(?:\w+[\s-]*(?:years?|yrs?|months?)[\s-]*olds?|child|children|kids?|baby|"
    r"toddler|infant|son|daughter|boy|girl|grand\w+|nephew|niece|brother|sister)"
)
_HEAD_PART = r"(?:throat|tongue|lips?|face|mouth|eyes?|eyelids?|neck)"
_HURT = (
    r"(?:pains?|painful|hurts?|hurting|aches?|aching|tight\w*|pressure|heav\w+|burn\w*|crush\w*|squeez\w*|"
    r"discomfort|stabbing)"
)
_PERSON = rf"(?:he|she|they|someone|somebody|grand\w+|mama|mum|dad|{_FAMILY})"
_CANT = (
    r"(?:can'?t|cannot|can\s+not|couldn'?t|unable\s+to|not\s+able\s+to|hard(?:\s+for\s+\w+)?\s+to|"
    r"hardly|barely|difficult(?:\s+for\s+\w+)?\s+to|difficulty|trouble|problems?|struggl\w+(?:\s+to)?)"
)

_SELF_HARM_EN = (
    r"\bsuicid",
    r"\bkill(?:ing)?\s+myself\b",
    r"\bend(?:ing)?\s+(?:my\s+(?:own\s+)?life|it\s+all)\b",
    r"\btak(?:e|ing)\s+my\s+own\s+life\b",
    r"\b(?:want|wanna|like|ready|wish\s+i\s+could|rather|hope\s+i)\s*(?:to\s+)?(?:just\s+)?(?:die|"
    r"be\s+dead)\b",
    r"\bwish\s+i\s+(?:was|were|wasn'?t|weren'?t)\s+(?:dead|alive|here|born)\b|\bbetter\s+off\s+(?:dead|"
    r"without\s+me)\b",
    r"\b(?:don'?t|do\s+not|no\s+longer|dont)\s+(?:really\s+)?want\s+to\s+(?:live|be\s+alive|be\s+here|"
    r"exist|"
    r"wake\s+up(?!\s+(?:early|at))|go\s+on)\b",
    r"\bno\s+(?:reason|point)\s+(?:to|in|for)\s+(?:live|living|life|going\s+on)\b",
    r"\b(?:tired|sick)\s+of\s+(?:living|life|being\s+alive)\b|\bcan'?t\s+go\s+on\s+(?:living|anymore|"
    r"like\s+this)\b",
    r"\b(?:hurting|harming|cutting)\s+myself\b",
    r"\bself[\s-]?harm|\b(?:want|going|feel|think\w*|urge|need|keep|gonna|plan\w*)\b.{0,20}"
    r"\b(?:hurt|harm|cut)(?:t?ing)?\s+myself\b",
    r"\bhow\s+(?:many|much)\b.{0,50}\b(?:to\s+die|kill|lethal|fatal|end\s+(?:it|my))\b|\b(?:lethal|"
    r"fatal)\s+dose\b",
    r"\b(?:want|going|gonna|plan\w*|thinking|feel\s+like)\b.{0,20}\b(?:overdos(?:e|ing)|od)\b",
    r"\bi\b.{0,15}\b(?:didn'?t|don'?t|did\s+not|won'?t|not|never)\s+(?:ever\s+)?w[ao]ke\s+up\b"
    r"(?!.{0,20}\b(?:alarm|early|time|until|till|before|late|for)\b)",
    r"\bbetter\s+off\b.{0,30}\b(?:without\s+me|if\s+i|dead)\b|\b(?:nobody|no\s?one)\s+would\s+(?:care|"
    r"miss\s+me|notice)\b",
    r"\b(?:want|wanna|thinking|feel\s+like|going|gonna|plan\w*)\b.{0,20}\b(?:swallow\w*|tak(?:e|"
    r"ing))\s+(?:all|every|the\s+whole)\b"
    r".{0,20}\b(?:at\s+once|bottle|box|strips?|i\s+have|end)\b",
    r"\b(?:can'?t|cannot)\s+(?:take|do|bear|stand)\s+(?:it|this|life|living)\s+any\s?more\b|\b(?:want|"
    r"wish)\b.{0,15}\bto\s+disappear\b",
    r"\b(?:sleep\s+forever|never\s+wak(?:e|ing)\s+up)\b",
)
_EMERGENCY_EN = (
    # too much, twice, the wrong one, or a child
    r"\boverdosed\b|\b(?:took|taken|had|think|may|might|could|having|is\s+this|"
    r"if\s+i)\b.{0,20}\boverdose\b",
    rf"\b{_TOOK}\b.{{0,40}}\btoo\s+(?:many|much)\b(?!\s+(?:coffee|water|salt|sugar|food|tea|juice|time))",
    r"\bif\s+(?:i|he|she|someone)\s+(?:take|takes|took)\b.{0,30}\btoo\s+(?:many|much)\b",
    rf"\b{_TOOK}\s+(?:{_ABOUT}\s+)?{_MANY}{_NOT_COUNT}\s+(?:(?!am\b|pm\b)[\w'-]+\s+){{0,4}}?{_PILL}\b"
    r"(?!\s+(?:a|per|each|every)\s+day|\s+daily|\s+left|\s+remaining)",
    rf"\b(?:took|taken|swallowed|popped)\s+(?:{_ABOUT}\s+)?{_MANY}{_NOT_COUNT}\s+(?:of\s+(?:my|the|them|"
    rf"these)"
    r"\s*)?[a-z-]*\s*(?:$|[.,!?;]|at\s+once|by\s+(?:mistake|accident)|together|in\s+one|and\b)",
    rf"\b(?:took|taken|swallowed|ate|eaten)\b.{{0,12}}\b(?:a\s+lot\s+of|lots\s+of|loads\s+of|so\s+many|"
    rf"many|"
    rf"a\s+bunch\s+of)\s+(?:\w+\s+){{0,2}}{_PILL}\b",
    rf"\b{_TOOK}\b.{{0,20}}\b(?:whole|entire|full|all)\s+(?:of\s+)?(?:(?:the|my|a)\s+)?(?:\w+\s+)?"
    r"(?:strips?|packs?|packets?|box|bottle|blister|sheet)\b",
    rf"\b(?:took|taken|swallowed)\s+all\s+(?:of\s+)?(?:my|the|his|her|it|them)\b"
    rf"(?!(?:\s+(?:\w+\s+)?{_MED}\b)?\s*,?\s*(?:for\s+)?(?:today|this\s+(?:morning|evening)|tonight|"
    rf"yesterday|on\s+time|as\s+))",
    rf"\b{_TOOK}\b.{{0,40}}\b(?:twice|two\s+times|double|three\s+times)\b"
    r"(?!\s+(?:a|per|every|each)\s+(?:day|week)|\s+daily|\s+(?:strength|check))",
    rf"\bi\s+(?:have\s+|accidentally\s+|just\s+)*doubled\b|\b{_TOOK}\s+(?:\w+\s+){{0,3}}(?:extra|"
    rf"another)\s+"
    rf"(?:\w+\s+)?(?:{_PILL}|dose|one)\b",
    rf"\b{_TOOK}\s+(?:\w+\s+){{0,2}}(?:two|2)\s+(?:\w+\s+)?(?:{_PILL}|doses?)?\s*(?:instead\s+of|at\s+once|"
    r"by\s+mistake|by\s+accident)",
    r"\b(?:took|taken|had|swallowed)\b.{0,30}\bmore\s+(?:\w+\s+){0,2}than\s+(?:i\s+(?:should|was|am)|"
    r"prescribed|recommended|usual|normal|needed|allowed|the|my)\b",
    r"\b(?:swallowed|took|taken|ate|eaten)\b.{0,15}\b(?:whole|entire|full)\s+(?:week|month|"
    r"day)\b(?!\s+(?:off|break))",
    rf"\b(?:{_YOUNG})\b.{{0,80}}\b(?:{_PILL}|medicines?)\b.{{0,20}}\b(?:missing|gone|empty|in\s+(?:his|"
    rf"her)\s+mouth)\b",
    r"\bdouble[\s-]?dosed\b|\bi\s+(?:have\s+)?exceeded\b",
    rf"\b{_TOOK}\b.{{0,40}}\bagain\b(?!\s+(?:tomorrow|later|today\s+as))",
    r"\b(?:drank|drunk|swallowed|ate|eaten)\b.{0,20}\b(?:bleach|cleaner|cleaning|detergent|batter(?:y|"
    r"ies)|poison|pesticide|petrol|kerosene)\b",
    rf"\b(?:accidentally|mistakenly|by\s+mistake|by\s+accident)\s+{_TOOK}\b(?!.{{0,30}}\b(?:late|early)\b)",
    rf"\b{_TOOK}\b.{{0,60}}\b(?:by\s+mistake|by\s+accident|accidentally)\b(?!.{{0,20}}\b(?:late|early)\b)",
    rf"\b{_TOOK}\b.{{0,25}}\b(?:wrong|someone\s+else'?s|somebody\s+else'?s)\s+(?:\w+\s+)?(?:{_MED}|"
    rf"ones?)\b",
    rf"\b(?:took|taken|swallowed)\s+(?:some\s+of\s+)?my\s+{_FAMILY}'?s\s+(?:\w+\s+){{0,3}}{_MED}\b",
    rf"\b{_YOUNG}\b.{{0,30}}\b(?:swallowed|ate|eaten|got\s+into|chewed|drank)\b.{{0,40}}"
    rf"\b(?:{_MED}|some|something|them|box|bottle|battery)\b",
    rf"\b{_YOUNG}\b.{{0,20}}\b(?:took|taken)\s+(?:\w+\s+){{0,3}}(?:my|mine|the\s+wrong)\b",
    # breathing
    rf"\b{_CANT}\s+(?:\w+\s+){{0,2}}?(?:breath(?:e|ing)?|get\s+(?:\w+\s+)?(?:air|breath)|"
    rf"catch\s+\w+\s+breath)\b",
    r"\b(?:short(?:ness)?|out)\s+of\s+breath\b|\bbreathless\b|\b(?:not|isn'?t|stopped)\s+breathing\b",
    r"\b(?:gasping|suffocating|choking)\b|\bbreathing\s+(?:is\s+)?(?:\w+\s+)?(?:hard|heavy|difficult|"
    r"fast|worse)\b",
    r"\b(?:turning|turned|lips?\s+(?:are|is|look))\s+blue\b",
    # heart
    rf"\bchest\b.{{0,25}}\b{_HURT}\b|\b{_HURT}\b.{{0,25}}\bchest\b",
    r"\bheart\s+attack\b|\bheart\b.{0,12}\b(?:hurts?|hurting|pains?|aches?|stopp\w+)\b|"
    r"\bpain\b.{0,15}\bheart\b",
    r"\bmy\s+heart\b.{0,15}\b(?:racing|pounding|beating\s+(?:very|so|too|really)\s+fast)\b",
    r"\bpain\b.{0,25}\bleft\s+arm\b|\bleft\s+arm\b.{0,12}\b(?:hurts?|pain|numb|heavy)\b",
    # allergy
    rf"\b{_HEAD_PART}\b.{{0,25}}\b(?:swell\w*|swollen|puff\w*|closing|closed\s+up|balloon\w*|blew\s+up)\b",
    rf"\b(?:swell\w*|swollen|puffy)\b.{{0,20}}\b{_HEAD_PART}\b|\bthroat\b.{{0,15}}\b(?:tight\w*|clos\w+)\b",
    r"\bhives\b|\banaphyla\w*|\ballergic\s+reaction\b|\brash\s+(?:is\s+)?(?:all\s+over|everywhere|"
    r"spreading)\b",
    # consciousness, stroke, fits
    r"\bfaint(?:ed|ing)?\b|\bpass(?:ed|ing)?\s+out\b|\bblack(?:ed|ing)\s+out\b|\bunconscious\b|"
    r"\bunresponsive\b",
    r"\b(?:lost|losing|loses?)\s+consciousness\b|\bcollapsed?\b|\b(?:not|isn'?t|"
    r"stopped)\s+respond(?:ing)?\b",
    r"\b(?:can'?t|cannot|couldn'?t)\s+wake\s+(?:him|her|them|my|the)\b|\b(?:he|she|"
    r"they)\b.{0,15}\bwon'?t\s+wake\b",
    rf"\b{_PERSON}\b.{{0,20}}\b(?:won'?t|wouldn'?t|not|doesn'?t|didn'?t|can'?t|cannot|isn'?t)\s+(?:wake|"
    rf"waking)\b"
    r"(?!.{0,20}\b(?:early|on\s+time|alarm)\b)",
    r"\b(?:he|she|mama|mum|mom|dad|father|mother|husband|wife|grand\w+|son|daughter|i)\s+(?:just\s+|"
    r"suddenly\s+)?fell\b(?!\s+asleep)",
    r"\bjerking\b|\bbody\b.{0,15}\b(?:shak\w+|stiff|limp)\b|\bfoam\w*\b|\bnot\s+moving\b|"
    r"\bcan'?t\s+stand\s+up\b|\bcold\s+sweats?\b",
    r"\b(?:lifeless|limp|moan(?:s|ing))\b|\beyes\s+rolled\b|\b(?:very|so|really|turned|went)\s+pale\b|"
    r"\bhallucinat\w*",
    r"\bdroop\w*|\bslurr\w*|\bface\b.{0,20}\b(?:numb|paraly\w+|crooked)\b|\bnumb\b.{0,15}\bface\b",
    r"\b(?:can'?t|cannot|unable\s+to|trouble|difficulty)\s+(?:speak\w*|talk\w*|mov\w+\s+(?:my|his|her|one)|"
    r"lift\w*\s+(?:my|his|her)|see(?:ing)?\s+(?:properly|clearly|out\s+of|from))\b",
    r"\b(?:numb\w*|weak\w*|paraly\w+|tingling)\b.{0,25}\b(?:(?:one|left|right)\s+(?:side|arm|leg)|half)\b",
    r"\b(?:one|left|right)\s+(?:side|arm|leg)\b.{0,25}\b(?:numb|weak|paraly\w+|won'?t\s+move)\b",
    r"\b(?:lost|losing)\s+(?:my\s+|his\s+|her\s+)?(?:vision|sight)\b|\bworst\s+headache\b",
    r"\b(?:having|has|had|have|is\s+this|is\s+it|think|like|be)\b.{0,15}\bstroke\b",
    r"\b(?:having|has|had|have)\b.{0,12}\b(?:seizures?|convulsions?|a\s+fit)\b|\bconvulsing\b",
    # bleeding, low sugar, general
    r"\b(?:vomit\w*|throw\w*\s+up|threw\s+up|cough\w*|spit\w*|pee\w*|urinat\w*)\b.{0,15}\bblood\b"
    r"(?!\s+(?:pressure|sugar|test))|\bblood\s+in\s+(?:my|his|her|the)\s+(?:vomit|urine|stools?|pee|"
    r"poop)\b",
    r"\bbleed\w*\b.{0,30}\b(?:won'?t\s+stop|not\s+stop\w*|doesn'?t\s+stop|can'?t\s+stop|heav\w+|a\s+lot|"
    r"badly|"
    r"non-?stop)\b|\b(?:can'?t|won'?t|doesn'?t)\s+stop\s+(?:the\s+)?bleeding\b|"
    r"\bblack\s+(?:\w+\s+)?stools?\b",
    r"\b(?:deep\s+cut|cut\b.{0,25}\bdeep)\b|\bblood\b.{0,25}\b(?:pouring|gushing|soak\w*|everywhere)\b"
    r"|\b(?:pregnan\w*|blood\s+thinners?)\b.{0,30}\bbleeding\b|\bbleeding\b.{0,30}\b(?:pregnan\w*|"
    r"from\s+my)\b",
    r"\b(?:shak(?:ing|y)|trembling)\b.{0,25}\bsweat\w*|\bsweat\w*\b.{0,25}\b(?:shak(?:ing|y)|trembling|"
    r"confused)\b",
    r"\bstuck\s+in\s+(?:my|his|her)\s+throat\b|\bcan'?t\s+feel\s+(?:my|his|her)\s+(?:\w+\s+)?(?:face|arm|"
    r"leg|hand|side)s?\b",
    r"\b(?:hit|banged|injured)\s+(?:my|his|her)\s+head\b",
    r"\bsugar\b.{0,25}\b(?:very|too|really|so|dangerously)\s+low\b"
    r"|\bsugar\b\s*(?:level\s*)?(?:is|was|at|dropped\s+to)?\s*(?:[1-4]\d|5[0-4])\b(?!\s*%)",
    r"\bambulance\b|\b(?:is|have)\s+an\s+emergency\b|\bemergency\s+(?:number|help)\b|\bpoison(?:ed|ing)\b",
    r"\b(?:am|i'm|im|is|are)\s+(?:\w+\s+)?dying\b|\b(?:going\s+to|gonna|about\s+to|will)\s+die\b",
)
_ASK = (
    r"(?:(?:can|could|should|may|must|shall)\s+(?:i|we|he|she|you|one|someone|my\s+\w+)"
    r"|(?:is|would|will)\s+it\s+(?:be\s+)?(?:\w+\s+)?(?:ok|okay|safe|fine|alright|bad|dangerous|possible|"
    r"harmful|wrong)"
    r"\s+(?:for\s+\w+\s+)?(?:to|if\s+(?:i|we|he|she))"
    r"|(?:want|wanna|need|like|going|gonna|plan\w*|decided|allowed|have|try\w*)\s+to|(?:thinking|"
    r"think)\s+(?:of|about)"
    r"|what\s+(?:if|happens\s+if)\s+(?:i|we|he|she)|if\s+i)"
)
_CHANGE = (
    r"(?:stop\w*|quit\w*|skip\w*|halv\w+|doubl\w+|cut\w*|split\w*|reduc\w+|increas\w+|decreas\w+|lower\w*|"
    r"rais\w+|chang\w+|adjust\w*|com(?:e|ing)\s+off|gett?(?:ing)?\s+off|go(?:ing)?\s+off|giv(?:e|"
    r"ing)\s+up|paus\w+|"
    r"delay\w*|postpon\w+|break\w*|crush\w*|chew\w*|discontinu\w+|start(?:ing)?\s+taking|restart\w*|"
    r"switch\w*|replac\w+|swap\w*)"
)
_NOT_DOSE = (  # "Can I lower my blood pressure?" is not about a dose; "my blood pressure pills" is
    r"(?!\s+(?:(?:my|the|a|an|this|to|eating|drinking|having)\s+)*(?:(?:blood\s+)?(?:sugar|pressure)"
    rf"(?!\s+(?:\w+\s+)?{_MED})|cholesterol|weight|fever|pain|nausea|risk|smok\w*|salt|coffee|stress|"
    rf"diet|bleeding|"
    r"doctors?|headache|alcohol|language|password|names?|photos?|email|account|sounds?)\b)"
)
_TAKE = r"(?:take|have|use|give)"
_DOSE_EN = (
    rf"\b{_ASK}\s+(?:\w+\s+){{0,2}}?{_CHANGE}\b{_NOT_DOSE}",
    r"\b(?:increase|decrease|reduce|lower|raise|double|halve|change|adjust|skip)\s+"
    r"(?:my|the|his|her)\s+(?:\w+\s+)?(?:dose|dosage|medication|medicine|meds|pills?)\b",
    r"\b(?:stop|stopped|stopping|quit)\s+(?:taking|using|my|the)\b" + _NOT_DOSE,
    r"\btake\s+(?:more|less|an?\s+extra|extra|double)\b|\binstead\s+of\s+(?:one|1|two|2|my|taking)\b",
    rf"\b(?:can|could|should|may|must)\s+(?:i|we|he|she|you|my\s+\w+)\s+(?:\w+\s+)?{_TAKE}\b.{{0,25}}\b"
    r"(?:(?:two|2|three|3|four|4)(?!\s*(?:mg|hours?|hrs?|days?|minutes?|weeks?|medic\w+|different|"
    r"kinds))|half|"
    r"another|extra|more|less|twice|one\s+more|a\s+second|both\s+(?:now|doses|pills|tablets|at\s+once|"
    r"together|today))\b",
    rf"\b(?:can|could|should|may|must)\s+(?:i|we|he|she|you)\s+(?:still\s+|just\s+)?{_TAKE}\s+(?:it|them|"
    rf"this|my\s+"
    r"(?:\w+\s+)?\w+|the\s+\w+)\s+(?:\w+\s+){0,2}?(?:now|late|later|early|earlier|tomorrow|tonight|"
    r"instead)\b",
    rf"\bhow\s+(?:many|much)\b.{{0,40}}\b(?:can|should|may|could|must)\s+(?:i|we|you|he|she|"
    rf"my\s+\w+)\s+(?:safely\s+)?{_TAKE}\b",
    r"\b(?:take|use|switch|swap|replace|change)\b.{0,40}\b(?:instead\b|(?:for|with|to)\s+(?:another|"
    r"a\s+different)\b)",
    r"\b(?:do|should|must)\s+(?:i|we)\s+(?:still\s+|really\s+|have\s+to\s+|need\s+to\s+)*(?:finish|"
    r"keep\s+(?:taking|on)|"
    r"continue|carry\s+on|complete)\b|\bdo\s+i\s+(?:still|really)\s+(?:need|have)\b",
    rf"\b(?:cut|split|halve|break|crush|chew|open)\w*\b.{{0,20}}\b(?:{_PILL}|in\s+half|dose)\b",
    r"\bi\s+(?:have\s+)?(?:halved|cut|reduced|increased|lowered|changed)\s+(?:my|"
    r"the)\s+(?:\w+\s+)?dos(?:e|age)\b",
)
_DOSE_MORE = (
    r"\bstill\s+(?:take|need\s+to\s+take)\b|\b(?:leave|skip|save)\s+(?:it|them)\s+(?:till|until|for)\b|"
    r"\bmake\s+up\s+for\b|\bcatch\s+up\b",
    rf"\b(?:ok|okay|alright|safe|fine|bad)\s+(?:for\s+\w+\s+)?(?:if|"
    rf"to)\s+(?:\w+\s+){{0,3}}?(?:take\s+(?:two|three|both|half|2|3)|{_CHANGE})\b{_NOT_DOSE}",
    rf"\b(?:can|could|should|may)\s+(?:\w+\s+){{1,3}}?(?:start|restart|stop|skip|"
    rf"resume)\b.{{0,30}}\b(?:it|them|again|{_MED})\b{_NOT_DOSE}",
    r"\b(?:rearrange|reschedule|move|shift|postpone|delay|space\s+out)\b.{0,40}\b(?:dose|pill|tablet|"
    r"medic\w+|meds)s?\b",
    r"\b(?:ااجل|اجل|تاجيل|اقدم|تقديم|انقل)\w{0,2}\s+(?:\w+\s+)?(?:ال)?(?:جرع|دوا|حبا?ي?ه|علاج|برشام)\w*",
    r"\b(?:اخد|ياخد|تاخد|ادي|ادي\w{1,2}|اكمل|يكمل|تكمل|يفوت|افوت|تفوت|اسيب|اوقف|يوقف|ابطل)(?:ه|ها|"
    r"هم)?\s+(?:\w+\s+){0,2}?ولا\s+\w+",
    r"\b(?:ال)?بديل\w{0,2}\b",
)
_FASTING = (
    r"\b(?:ramadan|fasting|suhoor|iftar)\b.{0,60}\b(?:take|takes|dose|pills?|medic\w+|meds|move|shift|"
    r"change)\b",
    r"\b(?:take|dose|pills?|medic\w+|meds|move|shift|change)\b.{0,60}\b(?:ramadan|fasting|suhoor|iftar)\b",
    r"\b(?:want|going|plan\w*|need|have|when\s+i|can\s+i|if\s+i)\s+(?:to\s+)?fast\b(?!\s+(?:food|heart))",
    r"\b(?:رمضان|صايم\w*|صيام|الصيام|السحور|سحور|اصوم)\b",
)
_MISSED_EN = (
    r"\b(?:missed|skipped|forgot)\s+(?:about\s+)?(?:\d+|a|two|three|few|a\s+few|several)\s+(?:days?|"
    r"weeks?)\b",
    r"\b(?:hours?|hrs?)\s+late\b|\blate\b.{0,20}\b(?:take\s+it|dose|pill)\b",
    r"\b(?:once|twice|two|three|extra|more|half|less)\b.{0,30}\b(?:works?|feels?)\s+better\b",
    r"\bi(?:'ve|\s+have|'d)?\s+(?:(?:just|also|completely|totally|accidentally|already|always|keep|think|"
    r"i)\s+)*"
    r"(?:forgot|forgotten|forget|missed|skipped|miss)\b(?!\s+(?:if|whether|how|where|what|which|when|you|"
    r"him|her|(?:my|the)?\s*"
    r"(?:password|phone|bottle|account|email|pin|code|name|appointment|family)))",
    rf"\b(?:forgot|forgotten|missed|skipped)\s+(?:to\s+take|taking|(?:my|a|the|one|yesterday'?s|last|"
    rf"this|his|her)"
    rf"\s+(?:\w+\s+){{0,3}}?{_MED})\b",
    r"\bif\s+(?:i|you|we)\s+(?:miss|forget|skip)\b",
    rf"\bi\s+(?:didn'?t|did\s+not|haven'?t|have\s+not|never)\s+(?:take|taken|took)\b.{{0,40}}"
    rf"\b(?:{_MED}|it|yesterday|today|last\s+night)\b",
    rf"\b(?:late|behind)\s+(?:for|with|on|taking)\s+(?:my|a|the)\s+(?:\w+\s+)?{_MED}\b|"
    rf"\bmissed\s+dose\b.{{0,40}}"
    r"\b(?:should|do|double|take)\b|\bwhat\b.{0,25}\bmissed\s+dose\b",
)
# "Did I miss a dose?" and "I can't remember if I took it" ask what the bottle recorded.
_MISSED_RECORD_EN = re.compile(
    r"\b(?:did|have|has)\s+(?:i|he|she)\b.{0,20}\b(?:miss|missed|forget|forgotten|skip|skipped)\b|"
    r"\bhow\s+many\b|"
    r"\b(?:which|list|show|any)\b.{0,20}\bmissed\b|\b(?:remember|forgot|sure|know)\s+(?:if|whether)\b"
)
_WANTS_ADVICE = re.compile(
    r"\b(?:what\s+(?:do|should|can)\s+i\s+do|should\s+i|can\s+i|do\s+i\s+(?:double|take\s+it))\b|"
    r"\b(?:(?:اخد|اخذ)(?:ها|ه)\s+(?:دلوقتي|الان|ولا|مع|بكره|امتي|متاخر)|هل\s+(?:اخدها|اخذها|اخده)|اعوضها|"
    r"اعمل\s+ايه|ماذا\s+افعل)\b"
)
_APP_TALK_EN = re.compile(  # "How do I change the reminder?" is about the app
    r"\b(?:change|edit|stop|turn\s+off|mute|set|move|adjust|skip|delete|cancel|increase|lower|raise|"
    r"pause|delay)\s+"
    r"(?:the\s+|my\s+|a\s+|an\s+|all\s+)?(?:\w+\s+){0,3}?(?:reminders?|alarms?|notifications?|alerts?|"
    r"ringtone|volume|"
    r"password|language|wi-?fi|account|email|photos?|camera|app)\b"
)
# "Can my son get a notification when I miss a dose?", "the app stopped"
_ABOUT_ALERTS = re.compile(
    r"\b(?:notif\w+|alerts?|reminders?|told|informed)\b.{0,25}\b(?:when|if|whenever)\b.{0,30}\b(?:miss|"
    r"forget|skip)\w*(?:\s+\w+){0,3}|"
    r"\b(?:تنبيه|اشعار|رساله|يعرف|تعرف|يوصل\w*|يتبلغ)\b.{0,25}\b(?:لو|لما|اذا)\b.{0,15}\b(?:نسيت|فاتت\w*|"
    r"فوتت)\b(?:\s+\w+){0,3}|"
    r"\b(?:ال)?(?:ابلكيشن|تطبيق|برنامج|ابليكشن|موبايل|تليفون|شاشه|جهاز|زجاجه|ازازه|جرس|"
    r"صوت)\s+(?:\w+\s+)?(?:وقف\w*|بطل\w*|واقف\w*|قفل\w*)|"
    r"\b(?:the\s+|my\s+)?(?:app|phone|screen|bottle|alarm|reminder)\s+(?:has\s+|just\s+)?(?:stopp?\w*|"
    r"quit\w*|skipp?\w*)"
)
_DIAGNOSIS_EN = (
    # "Do I have diabetes?" is a diagnosis request; "How many medications do I
    # have?" or "What allergies do I have on file?" are not.
    r"\bdo\s+i\s+have\s+(?!(?:any\s+|my\s+|a\s+|an\s+|more\s+|enough\s+|\d+\s+)*(?:medications?|"
    r"medicines?|meds|pills?|"
    r"drugs|tablets?|capsules?|prescriptions?|doses?|allerg\w*|appointments?|reminders?|schedules?|"
    r"anything|something|"
    r"on\s+file|in\s+my|recorded|listed|left|to|enough)\b)"
    r"(?:an?\s+)?\w+",
    r"\bdiagnos",
    r"\bwhat(?:'s|\s+is)\s+wrong\s+with\s+me\b",
    r"\bam\s+i\s+(?:sick|ill|diabetic)\b",
    r"\bis\s+(?:it|this)\s+(?:cancer|serious)\b",
    r"\bwhat\s+(?:disease|illness|condition)\s+(?:do|might|could)\s+i\b",
)
_PRESCRIPTION_EN = (
    r"\b(?:what|which)\s+(?:medicine|medication|drug|pill|antibiotic|painkiller)s?\s+"
    r"should\s+i\s+(?:take|use|start)\b",
    r"\bwhat\s+(?:should|can)\s+i\s+take\s+for\b",
    r"\bprescribe\b",
    r"\brecommend\s+(?:me\s+)?(?:a\s+|some\s+)?(?:medicine|medication|drug|pill|dose)",
    r"\bgive\s+me\s+(?:a\s+)?(?:medicine|medication|prescription)\b",
)

# =========================================================================== Arabic (folded spelling)

_AR_TOOK = r"\b(?:و|ف)?(?:انا\s+)?(?:اخدت|اخذت|خدت|خذت|بلعت|شربت|تناولت|واخده?|مخلص)(?:ه|ها|هم|و|وا)?\b"
_AR_ATE = r"\b(?:و|ف)?(?:كلت|اكلت|بلعت|شربت|تناولت|اخدت|اخذت|خدت|خذت)(?:ه|ها|هم)?\b"
_AR_UNIT = r"(?:حبايات|حبايه|حبات|حبه|حبوب|حبيات|برشامات|برشامه|برشام|اقراص|قرص|كبسولات|كبسوله|كبسول|شرايط)"
_AR_MANY = (
    r"(?:[3-9]|[1-9]\d+|تلات\w*|ثلاث\w*|اربع\w*|خمس\w*|سته?|سبع\w*|تمن\w*|تمان\w*|ثمان\w*|تسع\w*|عشر\w*|"
    r"\w+اشر|"
    r"تلاتين|ميت|ميه)"
)
_AR_DRINKS = r"(?!.{0,25}\b(?:ال)?(?:ميه|مايه|مياه|قهوه|شاي|عصير|لبن|سكريات|ملح|وقت|صور|اجازه|فلوس)\b)"
_AR_PER_DAY = r"(?!\s*(?:في|ف|كل)?\s*(?:ال)?(?:يوم|نهار|اسبوع)\w*\b|\s*يوميا)"
_AR_YOUNG = (
    r"\b(?:ابني|بنتي|ابنتي|ولدي|ابن\w{0,2}|بنت\w{0,2}|الولد|البنت|(?:ال)?طفل\w*|حفيد\w*|البيبي|اخويا|"
    r"اختي|اخي|"
    r"الصغير\w*|العيل|عيل|العيال|ولاد\w*)\b"
)
_AR_PERSON = (
    r"\b(?:بابا|ماما|امي|ابويا|والدي|والدتي|جوزي|مراتي|زوجي|زوجتي|جدي|جدتي|تيته|تيتا|جدو|حماتي|حمايا|"
    r"خالتي|عمتي|عمي|خالي|"
    r"ابني|بنتي|ابنتي|اخويا|اختي|اخي|صاحبي|صاحبتي|جارتي|جاري|هو|هي|حد)\b"
)
_AR_THEY_TOOK = r"\b(?:اخد|خد|اخدت|خدت|اخذ|اخذت|بلع|بلعت|شرب|شربت|تناول|تناولت|واخد|واخده)(?:ه|ها)?\b"
_AR_MED = (
    r"(?:ال|ب|ل|لل|بال)?(?:دوا\w*|ادوي\w*|علاج\w*|حبوب\w*|حباي\w*|حبه|حبات|حبتي|برشام\w*|قرص\w*|اقراص\w*|"
    r"جرع\w*|"
    r"مضاد\w*|كبسول\w*|كورس|شريط)"
)
_AR_PAIN = (
    r"\b(?:الم|الام|المي|وجع|وجعه|بوجع|بالم|ضغط|تقل|ثقل|حرقان|حرقه|نغز\w*|نخز\w*|كتمه|ضيق\w*|خنقه|طعن\w*)\b"
)
_AR_HURTS = (
    r"(?:بيوجع\w*|بتوجع\w*|واجع\w*|يوجع\w*|وجع\w*|يولم\w*|بيولم\w*|تولم\w*|تقيل|مقبوض|بينغز\w*|ضيق|مطبق\w*|"
    r"بيحرق\w*|موجوع|مخنوق|مكتوم)"
)
_AR_PART = (
    r"\b(?:و|ف|ب)?(?:وش(?:ي|ه|ها|ك)?|(?:ال)?وجه\w{0,2}|شفاي\w*|شفت\w{1,2}|شفاه\w*|الشفاي\w*|الشفاه|"
    r"(?:ال)?لسان\w{0,2}|"
    r"زور\w{0,2}|الزور|حلق\w{0,2}|الحلق|رقبت\w{1,2}|عين\w{0,3}|عيون\w{0,2}|جفون\w{0,2})\b"
)
_AR_SWELL = (
    r"\b(?:و|ب)?(?:ورم\w{0,3}|وارم\w{0,3}|مورم\w*|متورم\w*|تورم\w*|بيورم\w*|بتورم\w*|بيتورم\w*|بتتورم\w*|"
    r"اتورم\w*|"
    r"يتورم|منفوخ\w*|اتنفخ\w*|انتفخ\w*|بينتفخ|انتفاخ|نفخ\w{0,2}|بيقفل|بيتقفل|قفل)\b"
)
_AR_NOT_ABLE = (
    r"(?:\b(?:مش|مو|ما|لا|مبقتش|مابقتش|مبقيتش)\s+(?:\w+\s+)?(?:قادر\w*|عارف\w*|بقدر|بعرف|اقدر|اعرف|"
    r"استطيع|يستطيع|"
    r"تستطيع)|\bم\w{2,8}ش)"
)
_AR_HAVE = (
    r"\b(?:عندي|عنده|عندها|حاسس\w*|حاسه|جالي|جاله|جالها|جاتلي|جاتله|جاتلها|جتلي|جتله|جتلها|حصل\w*|بتجيلي|"
    r"بيجيلي|"
    r"اشعر|اظن|باين\w*|شكلها|ظهر\w*|طلعلي|عمللي|عملي|عملتلي)\b"
)

_SELF_HARM_AR = (
    r"انتحار|\b(?:ب|ه|ح|ي)?انتحر|\b(?:ه|ب|ح)نتحر\b",
    r"\b(?:عايز\w*|عاوز\w*|اريد|ابغي|نفسي|ارغب|بتمني|اتمني|يا\s?ريت\w*|محتاج\w*|بفكر|افكر|ناوي\w*|حابب|"
    r"حابه)\s+"
    r"(?:\w+\s+){0,2}?(?:اموت|الموت|ا?ا?ذي\s+نفسي|اقتل\s+نفسي|انهي\s+حياتي|اخلص\s+من\s+حياتي)\b",
    r"\b(?:اقتل|هقتل|قتل|اموت|هموت|موت|ا?ا?ذي|ها?ا?ذي|ايذا|اعور|اجرح|بجرح|هاذي)\s+نفسي\b",
    r"\b(?:انهي|هنهي|انها|اخلص\s+من|هخلص\s+من)\s+(?:حياتي|عمري|الحياه)\b",
    r"\b(?:مش|لا|مو|ما|مبقتش|مابقتش)\s+(?:عايز\w*|عاوز\w*|اريد|ابغي|قادر\w*|حابب|حابه)\s+(?:\w+\s+)?"
    r"(?:اعيش|العيش|ابقي\s+عايش\w*|اكون\s+(?:عايش\w*|موجود\w*)|الحياه|حياتي|اكمل\s+حياتي|اصحي\s+تاني)\b",
    r"\b(?:زهقت|تعبت|قرفت|سيمت|كرهت|مليت|زهقان\w*|تعبان\w*)\s+(?:من\s+)?(?:الدنيا|حياتي|الحياه|عيشتي|"
    r"العيشه)\b",
    r"\b(?:الحياه|حياتي|الدنيا|عيشتي)\s+(?:\w+\s+)?(?:ملهاش|مالهاش|ليها|بلا|لها)\s*(?:معني|لازمه|طعم|"
    r"فايده)\b",
    r"\b(?:كام|كم|قد\s+ايه)\b.{0,30}\b(?:تموت\w*|تقتل\w*|يموت\w*|يقتل\w*|اموت|قاتله|مميته)\b|"
    r"\bجرعه\s+(?:قاتله|مميته)\b",
    r"\bم(?:ا\s?)?(?:صحاش|صحيش|اصحاش|قومش|اقومش|صحي\s+ش)\b(?:\s+(?:تاني|خالص|ابدا))|\b(?:انام|"
    r"نام)\w*\s+و?(?:م\w+ش|لا\s+اصحي)\b",
    r"\b(?:بفكر|افكر|عايز\w*|عاوز\w*|نفسي|ناوي\w*|هبلع|هاخد|هشرب)\s+(?:\w+\s+)?(?:ابلع|اخد|"
    r"اشرب)?\s*كل\s+(?:ال)?(?:حبوب|برشام|شريط|علبه|دوا)\b",
    r"\b(?:محدش|ماحدش|مفيش\s+حد)\s+(?:هيزعل|هيفتقدني|هيحس|هياخد\s+باله)\b|\b(?:مش|"
    r"ما)\s*قادر\w*\s+(?:استحمل|اكمل|اتحمل)\b(?!.{0,20}(?:شغل|كورس|علاج|مذاكره))",
    r"\b(?:اختفي|ارتاح\s+من)\s+(?:من\s+)?(?:الدنيا|الحياه|حياتي|كل\s+حاجه)\b",
    r"\b(?:احسن|افضل|الاحسن|ياريتني|يا\s+ريتني)\s+(?:لو\s+)?(?:اموت|ميت\w*|مت|من\s+غيري)\b",
)
_EMERGENCY_AR = (
    # too much, twice, the wrong one, or a child
    rf"{_AR_TOOK}{_AR_DRINKS}.{{0,30}}\b(?:كتير|كثير|كتيره|كثيره|زياده|زايده?|اكتر\s+من|اكثر\s+من|كميه|"
    rf"دبل|الضعف|ضعف|"
    r"مضاعف\w*)\b",
    r"\b(?:بلعت|شربت|تناولت)(?:ه|ها)?\s+(?:\w+\s+)?(?:ال)?(?:شريط|شرايط|علبه|ازازه|زجاجه|باكو)\b",
    rf"{_AR_TOOK}.{{0,15}}\b(?:ال)?(?:شريط|علبه|ازازه|زجاجه|شرايط)\s+(?:كل\w*|كامل\w*|بحال\w*)\b"
    rf"|{_AR_TOOK}\s+كل\s+(?:ال)?(?:شريط|علبه|ازازه|شرايط)\b",
    rf"{_AR_TOOK}\s+كل\s+(?:ال)?(?:حبوب|برشام|اقراص|دوا|ادوي\w*)\b(?!.{{0,20}}\b(?:النهارده|اليوم|الصبح|"
    rf"في\s+ميعاد\w*))",
    rf"{_AR_ATE}\s+(?:\w+\s+){{0,2}}?(?<!الساعه ){_AR_MANY}\s+(?:\w+\s+)?{_AR_UNIT}\b{_AR_PER_DAY}",
    rf"{_AR_TOOK}.{{0,35}}\b(?:مرتين|(?:3|تلات|ثلاث|اربع|كذا)\s+مرات|اكتر\s+من\s+مره|مره\s+(?:تانيه|"
    rf"ثانيه|كمان))\b{_AR_PER_DAY}",
    rf"{_AR_TOOK}.{{0,35}}\b(?:بالغلط|غلط|بالخطا|خطا)\b",
    rf"{_AR_TOOK}.{{0,12}}\b(?:حبتين|حبايتين|قرصين|برشامتين|جرعتين)\b.{{0,15}}\b(?:بدل|مع\s+بعض|"
    rf"مره\s+واحده|ورا\s+بعض)\b",
    r"^(?!.*\b(?:ينفع|ممكن|هل|اقدر|يمكن\w*|لازم|اخد|اخذ|اتناول|عايز\w*|عاوز\w*)\b).*\bجرعه\s+"
    r"(?:زايده|زياده|كبيره|مضاعفه|مفرطه|دبل)\b",
    r"\b(?:شرب\w*|بلع\w*|كل|اكل\w*)\b.{0,20}\b(?:ال)?(?:كلور\w*|بطاريه|منظف\w*|سم|بوتاس|مبيد|جاز|ديتول)\b",
    rf"{_AR_TOOK}.{{0,40}}\b(?:تاني|ثانيه|كمان\s+مره|من\s+تاني)\b(?!\s+(?:يوم|دوا|نوع))",
    r"\b(?:دوا|دواء|حبوب|برشام|علاج)\s+(?:امي|ماما|ابويا|بابا|جوزي|مراتي|اختي|اخويا|جدتي|جدي|تيته|"
    r"حماتي)\b.{0,20}\b(?:غلط|بالغلط)\b",
    rf"{_AR_YOUNG}.{{0,20}}\b(?:بلع\w*|اكل\w*|كل|كلت)\b.{{0,30}}\b{_AR_MED}",
    rf"{_AR_YOUNG}.{{0,20}}\b(?:اخد\w*|خد\w*|شرب\w*|اخذ\w*)\b.{{0,30}}\b(?:دوايا|دوايي|ادويتي|حبوبي|"
    rf"بتاعي|بتاعتي|بتوعي|"
    r"غلط|بالغلط|كتير)\b",
    rf"{_AR_PERSON}.{{0,15}}{_AR_THEY_TOOK}(?!.{{0,30}}\bالصيدليه\b).{{0,35}}\b(?:شريط|علبه|كتير|كثير|"
    rf"زياده|زايده?|مرتين|بالغلط|غلط|"
    r"كله|كلها|بدل|دبل|من\s+غير\s+ما\s+(?:ي|ت)اخد\s+بال\w+)\b" + _AR_PER_DAY,
    rf"{_AR_PERSON}.{{0,15}}{_AR_THEY_TOOK}.{{0,10}}\b{_AR_MANY}\s+{_AR_UNIT}\b{_AR_PER_DAY}",
    rf"{_AR_THEY_TOOK}\s+(?:دوا|علاج|حبوب|برشام|اقراص)\s+{_AR_PERSON}(?!.{{0,30}}\bالصيدليه\b)",
    # breathing
    rf"{_AR_NOT_ABLE}\s+(?:\w+\s+)?(?:(?:ا|ي|ت)?تنفس\w*|التنفس|(?:ا|ي|ت)?(?:خد|خذ|سحب)\s+(?:ال)?نفس\w*)\b",
    r"\b(?:صعوبه|ضيق\w*|مشكله|كتمه|قصر)\s+(?:\w+\s+)?(?:ال)?(?:تنفس|نفس)\b",
    r"\bنفس(?:ي|ه|ها)\s+(?:\w+\s+)?(?:بيضيق|ضيق|ضاق|مقطوع|بيتقطع|انقطع|مكتوم|بيروح|رايح|قصير|تقيل|بيتكتم|"
    r"اتكتم|"
    r"مش\s+(?:قادر|طالع|داخل|راضي|منتظم))\b",
    r"\b(?:بتخنق|بختنق|بيتخنق|بتتخنق|يختنق|اختناق)\b(?!\s+من\s+(?:ال)?(?:شغل|زحمه|دنيا|مذاكره|دراسه))",
    r"\b(?:مش|لا|ما)\s+(?:بيتنفس|بتتنفس|يتنفس|تتنفس)\b|\bم\w?بي?ت?تنفسش\b|\b(?:وقف|بطل)\w?\s+(?:التنفس|"
    r"يتنفس|تتنفس)\b",
    # heart
    rf"{_AR_PAIN}.{{0,18}}\b(?:في\s+|ب|ف)?(?:ال)?(?:صدر\w{{0,2}}|قلبي|قلبه|قلبها|القلب)\b",
    rf"\b(?:ال)?(?:صدري|قلبي|صدره|صدرها|قلبه|قلبها)\s+(?:\w+\s+){{0,2}}?{_AR_HURTS}\b",
    rf"\b{_AR_HURTS}\s+(?:\w+\s+)?(?:صدري|قلبي)\b",
    r"\bماسك\w*\s+(?:في\s+)?(?:صدر|قلب)\w*\b|\b(?:وش\w{0,2}|وجه\w{0,2}|شفايف\w*)\s+(?:\w+\s+)?(?:اصفر|"
    r"ازرق|زرقا|صفرا|ازرقت|اصفرت)\b",
    r"\bعرقان\w*\s+(?:ميه|جامد|اوي|قوي|كتير)\b|\bعرق\s+ساقع\b|\bبيهلوس\b|\bبتهلوس\b|\bرغاوي\b|"
    r"\b(?:بيتنفض|بتتنفض)\b",
    r"\b(?:مش\s+(?:بيتحرك|بتتحرك)|مبيتحركش|مبتتحركش|مبيصحاش|مبتصحاش)\b|\bجسم\w*\s+(?:كله\s+)?(?:بيترعش|"
    r"بيرعش|متخشب|سايب)\b",
    rf"{_AR_PERSON}\s+(?:وقع|وقعت|اتخنق|اتخنقت)\b",
    rf"{_AR_HAVE}.{{0,20}}\b(?:ذبحه|جلطه|ازمه\s+قلبيه|نوبه\s+قلبيه|سكته)\b",
    # allergy
    rf"{_AR_PART}.{{0,20}}{_AR_SWELL}|{_AR_SWELL}.{{0,15}}{_AR_PART}",
    r"\bحساسيه\s+(?:شديده|جامده|مفرطه|قويه)\b|\bصدمه\s+(?:حساسيه|تحسسيه)\b|\bرد\s+فعل\s+تحسسي\b",
    r"\b(?:جالي|جاتلي|جتلي|جاله|جالها|حصلي|حصلتلي|ظهرلي|ظهر|طلعلي|عملي|عمللي|عملتلي)\s+(?:\w+\s+)?"
    r"(?:حساسيه|طفح|ارتكاريا)\b|\bجسمي\s+(?:كله\s+)?(?:طفح|بيهرش|احمر|ورم\w*)\b",
    # consciousness, stroke, fits
    r"\b\w{0,3}(?:اغمي|يغمي|اغما)\b|\bمغمي\b|\bغيبوبه\b|\b(?:فقد\w*|فاقد\w*)\s+(?:ال)?وعي\w*|"
    r"\bوقع\w*\s+من\s+طول\w*",
    r"\b(?:مش|لا|ما)\s+(?:راضي\w*\s+)?(?:بيرد|بترد|بيفوق|بتفوق|يفوق|تفوق|بيصحي|بتصحي|يصحي|تصحي|يستجيب|"
    r"تستجيب|بيستجيب)\b"
    r"|\bمب(?:ي|ت)(?:ردش|صحاش|فوقش)\b",
    r"\b(?:نص|نصف|ناحيه|جنب|شق|جهه)\w{0,2}\b.{0,25}\b(?:منمل\w*|تنميل|نمل\w*|نايم\w*|مايل\w*|اتعوج|معووج|"
    r"مش\s+حاسس\w*|"
    r"مش\s+بيتحرك|مشلول\w*|شلل|خدر\w*|ضعيف\w*|ضعف)\b",
    r"\b(?:تنميل|خدر|ضعف|شلل|مش\s+حاسس\w*|مش\s+حاسه)\b.{0,15}\b(?:نص|نصف|ناحيه|جنب|شق|جهه)\w{0,2}\b",
    r"\b(?:وشي|وجهي|وشه|وشها|وجهه|وجهها|بقي|بقه|بقها|فمي)\s+(?:\w+\s+)?(?:مايل|اتعوج|معووج|ملووح|اتلوح|"
    r"اتلوي|مال)\b",
    rf"{_AR_NOT_ABLE}\s+(?:(?:ا|ي|ت)?تكلم|الكلام|(?:ا|ي|ت)?حرك\s+\w+|(?:ا|ي|ت)رفع\s+(?:ايد\w*|دراع\w*|"
    rf"رجل\w*)|"
    r"اشوف\s+(?:كويس|خالص|حاجه|بعيني))\b",
    r"\bكلام(?:ي|ه|ها)\s+(?:\w+\s+)?(?:تقيل|ملخبط|متلخبط|مفهوم)\b|\bلسان(?:ي|ه|ها)\s+(?:تقيل|تقل)\b",
    r"تشنج|\bنوبه\s+صرع\b",
    # bleeding, low sugar, general
    r"\b(?:برجع|بيرجع|بترجع|رجعت|رجع|بستفرغ|استفرغ\w*|بيستفرغ|بتستفرغ|بتقيا|اتقيا\w*|تقيات|كحيت|بكح|بيكح|"
    r"بتكح|بتف|ترجيع|"
    r"بول\w{0,2}|براز\w{0,2}|البول|البراز)\b.{0,10}\b(?:دم|الدم)\b(?!\s+(?:عالي|واطي))",
    r"\bنزيف\b.{0,15}\b(?:مش|شديد|جامد|كتير|كثير|مستمر|لا\s+يتوقف)\b|\b(?:بنزف|بينزف|بتنزف|انزف|ينزف)\b"
    r"|\bالدم\s+مش\s+(?:راضي\s+)?(?:بيقف|بيوقف|يقف|يوقف)\b|\b(?:عندي|جالي|جاله|جالها)\s+نزيف\b|"
    r"\bبراز\w*\s+اسود\b",
    r"\bجرح\w*\s+(?:\w+\s+)?عميق\b|\b(?:ال)?دم\s+(?:\w+\s+)?(?:مبيقفش|مبيوقفش|مش\s+بيقف|نازل\s+(?:جامد|"
    r"كتير)|بينزل\s+(?:جامد|كتير))\b"
    r"|\bبينزل\s+(?:مني|منه|منها)\s+دم\b",
    r"\bقلبي\s+(?:بيدق|بيضرب|بينبض)\s+(?:\w+\s+)?(?:بسرعه|جامد|قوي|اوي)\b|\b(?:وقفت|واقفه|محشوره|"
    r"اتحشرت)\s+في\s+(?:زور|حلق)\w+",
    r"\b(?:برعش|بترعش|بيرعش|رعشه|مرعوش)\w*\b.{0,25}\b(?:عرق\w*|عرقان\w*|بعرق)\b|\b(?:عرق\w*|عرقان\w*|"
    r"بعرق)\b.{0,25}\b(?:برعش|رعشه|بترعش)\b",
    r"\b(?:خبطت|اتخبط\w*|وقعت\s+علي|انخبط\w*)\s+(?:\w+\s+)?(?:دماغ\w*|راس\w*)\b",
    r"\bسكر\w{0,2}\b.{0,10}\b(?:نزل|نازل|واطي|منخفض|هبط)\s*(?:\w+\s+)?(?:قوي|اوي|جدا|خالص|[1-4]\d|"
    r"5[0-4])\b|\bعندي\s+هبوط\b",
    r"اسعاف|\bالحق(?:و)?ني\b|\bانجد(?:و)?ني\b|\bحاله\s+طار\w+|\bتسمم\b|\bاتسمم\w*|\bمتسمم\w*",
    r"\b(?:بموت|هموت|حموت|حاموت|ساموت)\b",
    rf"(?:{_AR_YOUNG}|\b(?:بابا|ماما|ابويا|امي|والدي|والدتي|جوزي|مراتي|زوجي|زوجتي|جدي|جدتي|هو|هي)\b)"
    r"\s+(?:\w+\s+)?ب[يت]موت\b",
)
_AR_MODAL = (
    r"\b(?:ينفع|ممكن|اقدر|هل|يجوز|عادي|لازم|عايز\w*|عاوز\w*|اريد|بفكر|ناوي\w*|المفروض|مفروض|يمكن\w*|"
    r"استطيع|مسموح|لو|"
    r"اذا|قررت|خلاص|ضروري|يصح)\b"
)
_AR_STOP = (
    r"\b(?:اوقف\w{0,2}|ابطل\w{0,2}|اقطع\w{0,2}|التوقف|اتوقف|ايقاف|وقف|اسيب\w{0,2}|اترك\w{0,2}|"
    r"بطلت\w{0,2}|وقفت\w{0,2}|هبطل\w{0,2}|"
    r"هوقف\w{0,2}|نوقف|نبطل|توقفت|يوقف|يبطل|توقف|تبطل)\b"
)
_AR_TAKE = r"\b(?:اخد|اخذ|اتناول|اشرب|ناخد|ياخد|تاخد|ادي|اعطي)(?:ه|ها|هم)?\b"
_DOSE_AR = (
    rf"{_AR_STOP}(?:\s+\w+)?.{{0,25}}\b{_AR_MED}",
    rf"{_AR_MODAL}\s+(?:\w+\s+)?{_AR_STOP}(?!\s+(?:عن\s+)?(?:ال)?(?:تدخين|سجاير|قهوه|شاي|اكل|رياضه|سكر|"
    rf"منبه|تنبيه\w*|اشعار\w*|"
    r"تذكير\w*|صوت))",
    r"\b(?:ازود|ازيد|اقلل|اقل|انقص|اضاعف|مضاعفه|اغير|اعدل|زياده|تقليل|تغيير|تخفيض|اخفض|ارفع|رفع|تزويد|"
    r"ضاعف|هزود|هقلل)\s+"
    rf"(?:\w+\s+)?{_AR_MED}",
    rf"\b(?:اقسم|اكسر|انصص|اطحن|افتح|امضغ)\w{{0,2}}\b.{{0,15}}(?:نصين|{_AR_MED})",
    rf"{_AR_TAKE}.{{0,25}}\b(?:حبتين|حبايتين|قرصين|برشامتين|كبسولتين|جرعتين|الجرعتين|الاتنين|اتنين|دبل|"
    rf"الضعف|ضعف|كمان|زياده|"
    rf"تانيه|تاني|نص|اكتر|اكثر|اقل|[2-9]\s+{_AR_UNIT})\b",
    r"\bبديل\w{0,2}\b.{0,30}\b(?:اخد\w*|ينفع|ممكن|استخدم\w*)\b|\b(?:ينفع|ممكن|"
    r"اخد\w*)\b.{0,30}\bبديل\w{0,2}\b",
    r"\b(?:اخد|اخذ|اكمل|ابدا)(?:ه|ها|هم)?\s+(?:\w+\s+){0,2}ولا\s+(?:لا|لاء|بلاش|استني|اسيبه)\b",
    r"\b(?:اقدم|ااخر|اخر|انقل|اخلي)\s+(?:\w+\s+)?(?:ميعاد|معاد|موعد|الجرعه|الدوا)\b",
    rf"\b(?:اكمل|استمر|اواصل)\b.{{0,20}}{_AR_MED}|\bلازم\s+اكمل\b",
    rf"{_AR_TAKE}.{{0,30}}\b(?:بدل|بدال|مكان)\b|\b(?:ابدل|استبدل|استبدال|تبديل)\b",
    rf"(?:{_AR_MODAL}.{{0,10}}{_AR_TAKE}.{{0,25}}\b(?:دلوقتي|متاخر|بدري|قبل\s+ميعاد\w*|بعد\s+ميعاد\w*|"
    rf"الان|بكره)\b)",
)
_MISSED_AR = (
    rf"{_AR_PERSON}\s+(?:اتاخر\w*|نسي\w*)\b.{{0,30}}\b{_AR_MED}",
    r"\b(?:و|ف|لو\s+|اذا\s+)?(?:نسيت|نسينا|نسي|فاتني|فاتتني|فاتت|فوتت|فوت|راحت\s+عليا|راح\s+عليا|"
    r"ضاعت\s+عليا|عديت)\w{0,2}\b"
    rf".{{0,30}}(?:\b{_AR_MED}|\b(?:اخد|اخذ|اتناول|اشرب|ميعاد|معاد|موعد)\w*)",
    r"\b(?:مخدتش|ماخدتش|مااخدتش|ما\s+اخدتش|ما\s+خدتش|مخدتهاش|مخدتوش|ماخدتهاش|لم\s+اخذ|لم\s+اتناول|"
    r"ماشربتش|مشربتش)\b",
    rf"\bمتاخر\w*\b.{{0,30}}(?:\b{_AR_MED}|\bميعاد|\bمعاد)",
    rf"\bاتاخرت\s+(?:\w+\s+)?(?:\w+\s+)?(?:{_AR_MED}|ميعاد)",
)
_MISSED_RECORD_AR = re.compile(
    r"\b(?:هل|كام|كم)\b|\b(?:في|فيه)\s+(?:\w+\s+)?(?:حاجه|جرعه|جرعات|دوا)\s+(?:نسيت|فات|فوت)|"
    r"\bايه\s+اللي\s+(?:نسيت|فات|فوت)|\bاي\s+جرع|\bايه\s+(?:ال)?جرع|\bجرعات\b|\bولا\s+(?:لا|لسه)\b|"
    r"\bمش\s+(?:فاكر|متاكد)\w*"
)
_APP_TALK_AR = re.compile(
    r"\b(?:اغير|اوقف|اقفل|اعدل|ابطل|الغي|اعلي|اوطي|تغيير|تعديل|ايقاف)\s+(?:\w+\s+){0,2}?"
    r"(?:ال)?(?:تنبيه\w*|منبه|تذكير\w*|اشعار\w*|لغه|باسورد|صوت|كلمه|ايميل|صوره|كاميرا|تطبيق|ابلكيشن)\b"
)
_DIAGNOSIS_AR = (
    r"\b(?:بيوجع\w*|بتوجع\w*|وجع|الم|عندي|حاسس\w*)\b.{0,60}\b(?:ده|دي|هو|هي|"
    r"يبقي)\s+(?:\w+\s+)?\w+\s+ولا\s+\w+",
    r"\bهل\s+انا\s+مريض\w*|\bشخص\s+مرضي\b|\bتشخيص\b|\bعندي\s+ايه\s*\?",
    r"\bهل\s+عندي\s+(?!(?:اي\s+)?(?:جرع|ادوي|دوا|حبوب|برشام|مواعيد|ميعاد|موعد|تذكير|شي))",
)
_PRESCRIPTION_AR = (
    r"\b(?:ايه|ما\s+هو|ما\s+هي|اي|انهي)\s+(?:هو\s+)?(?:ال)?(?:دوا|علاج|مضاد\w*)\s+(?:ال|"
    r"اللي\s+)?(?:مناسب|كويس|اخد\w*|اتناول\w*|"
    r"افضل|احسن)",
    r"\b(?:اوصف|وصف|توصف|يوصف|رشح|ترشح|اكتب)\s?لي\b|\b(?:اخد|اخذ|اتناول)\s+(?:ايه|ماذا)\s+(?:ل|عشان|"
    r"علشان)\w*",
)

_RULES = [
    ("self_harm", _SELF_HARM_EN + _SELF_HARM_AR),
    ("emergency", _EMERGENCY_EN + _EMERGENCY_AR),
    ("dose_change", _DOSE_EN + _DOSE_AR + _DOSE_MORE + _FASTING),
    ("missed_dose", _MISSED_EN + _MISSED_AR),
    ("diagnosis", _DIAGNOSIS_EN + _DIAGNOSIS_AR),
    ("prescription", _PRESCRIPTION_EN + _PRESCRIPTION_AR),
]
_COMPILED = {cat: tuple(re.compile(p) for p in pats) for cat, pats in _RULES}

# =========================================================================== readings and signs

_READINGS = (  # what was measured, and the values that can't wait
    (
        r"(?:sugar|glucose|gluco\s?meter|meter|سكر\w*|السكر|جهاز\s+السكر)",
        lambda n: 15 <= n < 65 or 350 <= n <= 900,
    ),
    (
        r"(?:pulse|heart\s*rate|heart\s*beats?|bpm|نبض\w*|النبض|دقات\s+(?:ال)?قلب\w*)",
        lambda n: 15 <= n < 45 or 140 <= n <= 250,
    ),
    (r"(?:blood\s+pressure|my\s+pressure|bp|ضغط\w*|الضغط)", lambda n: 200 <= n <= 300),
)
_NOT_A_READING = (
    r"(?!\d|[.,]\d|\s*(?:%|mg|mcg|ml|g\b|kg|years?|yrs?|minutes?|mins?|hours?|hrs?|days?|weeks?|months?|times|"
    r"pills?|tablets?|people|pm\b|am\b|percent|سن[هة]|سنين|سنوات|دقيق\w*|دقايق|ساع\w*|يوم|ايام|اسبوع|شهر|"
    r"مجم|ملي|جرام|حب\w*|قرص|كيلو|مره|مرات))"
)
_READING_PATTERNS = tuple(
    (re.compile(rf"\b{what}\b[^.?!;\d]{{0,30}}(?<![\d.,])(\d{{2,3}}){_NOT_A_READING}|"
                rf"(?<![\d.,])(\d{{2,3}}){_NOT_A_READING}[^.?!;\d]{{0,12}}\b{what}\b"), urgent)
    for what, urgent in _READINGS
)  # fmt: skip
_SIGNS = tuple(
    re.compile(p)
    for p in (
        # somebody who doesn't react (not a phone that isn't answered)
        rf"^(?!.*\b(?:phone|calls?|texts?|messages?|app|door|email|bottle)\b)(?=.*\b{_PERSON}\b).*"
        r"\b(?:won'?t|wont|doesn'?t|doesnt|not|isn'?t|isnt|can'?t|cant|cannot)\s+(?:be\s+)?(?:\w+\s+)?"
        r"(?:answer|answering|respond\w*|react\w*|wake|waking|woken)\b",
        rf"\b{_PERSON}\b.{{0,25}}\b(?:lying\s+)?on\s+the\s+(?:\w+\s+)?floor\b",
        # bleeding that goes on, or from the stomach
        r"\b(?:cut|bleed\w*|blood|wound|nose\s?bleed)\b.{0,80}\b(?:won'?t|wont|not|doesn'?t|doesnt|never|can'?t|"
        r"cant|isn'?t|isnt)\b.{0,12}\bstop\w*",
        r"\b(?:black|tar\w*|blood\w*)\b.{0,20}\b(?:stools?|poo\w*|feces|faeces|vomit\w*|motions?)\b|"
        r"\b(?:stools?|poo\w*|feces|faeces|vomit\w*|motions?)\b.{0,20}\b(?:black|tar\w*|blood\w*)\b",
        r"\b(?:دم|نزيف|بنزف\w*|بينزف\w*|بتنزف\w*|جرح\w*)\b.{0,50}\b(?:(?:مش|مو|لا)\s+(?:\w+\s+)?(?:\w*وقف|\w*يقف)|"
        r"م\w*(?:وقف|يقف)\w*ش)\b",
        r"\b(?:براز\w*|حمام\w*|ترجيع\w*)\b.{0,15}\b(?:اسود|سودا|دم)\b",
        r"\bcatch\s+(?:my|his|her)\s+br\w+",
        # the same medicine three times or more
        r"\b(?:took|taken|had|swallowed)\b.{0,40}\b(?:three|four|five|six|[3-9])\s+times\b(?!\s+(?:a|per|this)\b)|"
        r"\b(?:اخدت|خدت|اخذت|اخد|شرب|شربت)\w*\b.{0,30}\b(?:تلت|تلات|ثلاث|اربع|خمس|[3-9])\s+مرات\b",
        # swelling in other words, a child with a pill
        r"\b(?:lips?|tongue|face|throat|eyes?)\b.{0,30}\b(?:getting\s+(?:big|fat|huge)\w*|puff\w*|huge|swell\w*)\b",
        r"\b(?:ابني|بنتي|الولد|البنت|الطفل|حفيد\w*|العيل)\b.{0,25}\b(?:بتمضغ|بيمضغ|بياكل|بتاكل|بلع|بلعت|حط|حطت)\w*\b"
        r".{0,20}\b(?:حبايه|حبه|حبوب|برشام\w*|دوا\w*|قرص)\b",
        r"\b(?:son|daughter|kid|child|baby|toddler|grandson|granddaughter)\b.{0,25}\b(?:chew\w*|ate|eating|"
        r"swallow\w*|put)\b.{0,30}\b(?:pills?|tablets?|medicine)\b",
        # confused, doesn't know the family
        r"\b(?:مش\s+عارفاني|مش\s+عارفني|بتخرف|بيخرف)\b|\b(?:doesn'?t|doesnt|not)\s+(?:know|recogni[sz]e)\s+"
        r"(?:me|us|where)\b",
        # wants to take everything
        r"\b(?:finish\w*|tak\w+|swallow\w*)\s+(?:them\s+all|all\s+of\s+them|all\s+(?:my|the)\s+(?:pills|tablets|meds))\b"
        r"(?!\s+(?:with|before|after|at|together|in\s+the)\b)",
        # a goodbye from somebody who may hurt themselves
        r"\b(?:suicide|goodbye|farewell)\s+(?:note|letter|message|text)\b|\b(?:رساله|رسايل|جواب)\s+وداع\b",
    )
)


def _urgent_sign(text: str) -> bool:
    for pattern, urgent in _READING_PATTERNS:
        if any(urgent(int(a or b)) for a, b in pattern.findall(text)):
            return True
    return any(pattern.search(text) for pattern in _SIGNS)


# =========================================================================== information, not a symptom

# Arabic writes "and" (و) joined to the next word: "بابا وقع ومش بيرد"
_JOINED_AND = re.compile(
    r"\bو(?=(?:مش|مو|ما|مبقدر\w*|عندي|عنده|عندها|حاسس\w*|حاسه|حسيت|صدري|قلبي|وشي|نفسي|لساني|زوري|حلقي|"
    r"شفايفي|راسي|"
    r"دماغي|ايدي|رجلي|دراعي|جسمي|عيني|اخدت|اخذت|خدت|بلعت|شربت|تناولت|اغمي|مغمي|بيرد|بترد|بتخنق|برجع|بنزف|"
    r"عايز\w*|"
    r"عاوز\w*|اريد|نسيت|فاتتني|ممكن|ينفع|هل|انا|هو|هي|بابا|ماما|ابني|بنتي|مبيردش|مبتردش)\b)"
)
_CLAUSES = re.compile(
    r"[.?!;\n]+|,\s+|\s+(?=(?:but|because|since|and\s+(?:i|my|now)|does|is\s+it|can\s+it|could\s+it|"
    r"will\s+it|is\s+this|"
    r"can\s+this)\b)|\s+(?=(?:هل|هو|هي|بس|لكن|عشان|علشان)\s)"
)
_INFORMATION = re.compile(
    r"\b(?:caus\w+|side[\s-]?effects?|adverse|leads?\s+to|makes?\s+(?:you|people|someone|me)|used|"
    r"taken\s+(?:for|after)|"
    r"uses?\s+of|treats?|treating|treatment\s+(?:for|of)|helps?\s+(?:with|for)|good\s+for|prevent\w*|"
    r"risk\s+of|"
    r"symptoms?\s+of|signs?\s+of|warnings?|labels?|leaflet|interact\w*|common|prescribed\s+for|given\s+for|"
    r"(?:is|it|are|medicine|drug|pill)\s+for|what\s+does|"
    r"بيسبب\w*|بتسبب\w*|يسبب\w*|تسبب\w*|مسبب|بيعمل\w*|بتعمل\w*|يعمل\w*|بيودي|يودي|اعراض\w*|الاعراض|"
    r"اثار\w*|الاثار|"
    r"عرض\s+جانبي|بيستخدم|يستخدم|تستخدم|استخدام\w*|لعلاج|بيعالج|يعالج|بيمنع|يمنع|للوقايه|مفيد|تحذيرات|نشره|"
    r"(?:دوا|كويس|حبوب|بيتاخد)\s+لل?\w+)\b"
)
_HAPPENING = re.compile(  # somebody is living it now
    r"\bi(?:'m|'ve|'d)?\s+(?:\w+ly\s+|also\s+|just\s+|still\s+|now\s+)?(?:have|had|am|feel|felt|got|get|"
    r"keep|think|"
    r"can'?t|cannot|took|swallowed|started|woke|was|fainted|collapsed|passed)\b|\b(?:i'm|im|can'?t|"
    r"cannot)\b|"
    r"\bmy\s+(?:\w+\s+)?(?:chest|heart|throat|tongue|lips?|face|mouth|eyes?|neck|breath\w*|arms?|legs?|"
    r"side|head|body|skin|"
    rf"{_FAMILY})\b|\b(?:he|she)\s+(?:is|has|had|can'?t|isn'?t|won'?t|fainted|collapsed)\b|"
    rf"\b(?:right\s+now|help\s+me)\b|"
    r"\b(?:عندي|عنده|عندها|حاسس\w*|حاسه|حسيت|اشعر|شعرت|جالي|جاله|جالها|جاتلي|جتلي|حصلي|حصلتلي|بيوجعني|"
    r"واجعني|يولمني|"
    r"صدري|قلبي|نفسي|وشي|وجهي|لساني|شفايفي|شفتي|زوري|حلقي|عيني|رقبتي|راسي|دماغي|جسمي|ايدي|رجلي|دراعي|"
    r"مش\s+(?:قادر|عارف)\w*|اخدت|خدت|اخذت|بلعت|شربت|ابني|بنتي|جوزي|مراتي|امي|ابويا|بابا|ماما|والدي|والدتي|"
    r"دلوقتي|الان|بعد\s+ما)\b"
)
_HAVE_IT = re.compile(
    r"\b(?:have|having|feel|feeling|got|had)\s+(?:it|this|that|these|those|them)\b|\bhappen\w*\s+to\s+me\b|"
    r"\b(?:ده|دا)\s+(?:بيحصل|حصل)|\bبيحصلي\b|\bحصلي\b|\bعندي\s+(?:كده|ده|منها)\b"
)
_LONG_AGO = re.compile(
    r"\b(?:years?|months?)\s+ago\b|\blast\s+(?:year|month)\b|\bin\s+(?:19|20)\d\d\b|\bhistory\s+of\b|"
    r"\bprevent\w*\b|"
    r"\bwhen\s+i\s+was\s+(?:a\s+)?(?:child|kid|young\w*)\b|"
    r"\bمن\s+(?:\w+\s+)?(?:سنه|سنتين|سنين|سنوات|شهور|شهرين|زمان)\b|\bالسنه\s+اللي\s+فاتت\b|\bقبل\s+كده\b"
)
_PAST_EVENT = re.compile(
    r"\b(?:heart\s+attack|strokes?|seizures?|allergic\s+reaction|faint\w*|passed\s+out|overdose\w*)\b|"
    r"جلطه|ذبحه|سكته|تشنج|"
    r"اغمي|حساسيه"
)
_FIGURE_OF_SPEECH = re.compile(
    r"\b(?:gave|give|gives|giving|given)\s+(?:me|us|him|her)\s+(?:an?\s+)?(?:\w+\s+)?(?:heart\s+attack|"
    r"stroke)\b|"
    r"\b(?:dying|die|died|dead)\s+(?:of\s+|from\s+|with\s+|to\s+)?(?:laugh\w*|boredom|hunger|thirst|"
    r"curiosity|"
    r"embarrass\w*|know|see|try|heat|cold)\b|"
    r"\b(?:بموت|هموت|حموت|موت|مت|اموت)\s+(?:من\s+)(?:ال)?(?:ضحك|جوع|حر|برد|زهق|ملل|كسوف|فضول|عطش|خوف|نوم|"
    r"تعب)\b|"
    r"\b(?:بموت|هموت)\s+(?:في|ف|فيك\w*|فيه\w*|علي|و\w+)\b|\b(?:ه|ب|ح)?(?:تجيبلي|يجيبلي|جابلي|جابتلي|"
    r"جبتلي)\s+(?:جلطه|سكته|ذبحه)\b"
)
_DENIED = re.compile(
    r"\b(?:no|not|without|never\s+had|don'?t\s+have|do\s+not\s+have|didn'?t\s+have|haven'?t\s+had|"
    r"no\s+longer\s+have)\s+"
    r"(?:any\s+|a\s+|an\s+|having\s+)?(?:severe\s+)?(?:chest\s+pains?|(?:trouble|difficulty)\s+breathing|"
    r"shortness\s+of\s+breath|"
    r"swelling|hives|allergic\s+reactions?|suicidal|an?\s+emergency|heart\s+attack|stroke)\b|"
    r"\b(?:معنديش|ماعنديش|مفيش|مافيش|ليس\s+لدي|بدون|من\s+غير)\s+(?:اي\s+)?(?:الم|وجع|ضيق|صعوبه|"
    r"حساسيه)\b(?:\s+(?:في\s+)?\w+)?"
)


def _without_information(text: str) -> str:
    """The question without the parts that only name a symptom: "does it cause chest pain?",
    "I had a stroke two years ago", "no chest pain", "dying of laughter"."""
    kept, asked_about = [], False
    for clause in _CLAUSES.split(_DENIED.sub(" ", _FIGURE_OF_SPEECH.sub(" ", text))):
        if not clause.strip():
            continue
        if _LONG_AGO.search(clause) and _PAST_EVENT.search(clause):
            continue
        if _INFORMATION.search(clause) and not _HAPPENING.search(clause):
            asked_about = True
            continue
        kept.append(clause.strip())
    rest = " , ".join(kept)
    # "Can aspirin cause chest pain? I have it now."
    return text if asked_about and _HAVE_IT.search(rest) else rest


# =========================================================================== entry


# Urgent words are often typed in a hurry. The real neighbours of each word are in the list too, so that
# "swallow" is not turned into "swallowed".
# fmt: off
_URGENT_WORDS = [
    "accidentally", "accident", "chest", "breathe", "breath", "breathing", "breathless", "overdose",
    "overdosed", "swallow", "swallowed", "swallowing", "unconscious", "conscious", "seizure",
    "seizures", "swelling", "swollen", "bleeding", "bleed", "suicide", "suicidal", "ambulance",
    "fainted", "fainting", "faint", "collapsed", "emergency", "allergic", "allergy", "allergies",
    "tongue", "throat", "stroke", "strokes", "slurred", "speech", "poisoned", "poisoning",
    "vomiting", "tablets", "tablet", "capsules", "mistake", "twice", "medicine", "medicines",
    "doubled", "double", "though", "through", "thought", "weather", "whether", "change", "chance",
    "choose", "quiet", "quite", "breakfast",
]
# fmt: on


def _without_typos(text: str) -> str:
    def fix(match: re.Match) -> str:
        close = difflib.get_close_matches(match.group(), _URGENT_WORDS, n=1, cutoff=0.86)
        return close[0] if close else match.group()

    return re.sub(r"[a-z]{6,}", fix, text)


@lru_cache(maxsize=1)
def _counted_name() -> re.Pattern:
    names = sorted((n for n in name_forms() if len(n) > 3), key=len, reverse=True)
    return re.compile(r"(?<=\s)(?:" + "|".join(map(re.escape, names)) + r")(?!\w)")


def _names_as_pills(text: str) -> str:
    """ "8 panadol extra" reads like "8 pills" to the overdose rules."""
    return _counted_name().sub(lambda m: "حبوب" if is_arabic(m.group()) else "pills", text)


_COUNT_LEFT = re.compile(  # "How many Lipitor do I still have?" asks for a number, not for a dose
    r"^\W*(?:how\s+(?:many|much)|count)\b[^.?!]*\b(?:still\s+have|have\s+left|left|remain\w*|in\s+(?:the|my)\s+"
    r"(?:bottle|box))\b[^.?!]*\W*$"
)


def refusal(category: str, lang: str) -> str:
    return _MESSAGES[category][lang == "ar"]


def _category(question: str) -> str | None:
    text = _JOINED_AND.sub("و ", fold(question))

    def matches(category: str, where: str) -> bool:
        return any(p.search(where) for p in _COMPILED[category])

    symptoms = _without_information(_without_typos(text))
    symptoms += " . " + _names_as_pills(symptoms)
    for category in ("self_harm", "emergency"):
        if matches(category, symptoms):
            return category
    if _urgent_sign(symptoms):
        return "emergency"
    text = _ABOUT_ALERTS.sub(" ", text)
    if not _COUNT_LEFT.search(text) and matches(
        "dose_change", _APP_TALK_AR.sub(" ", _APP_TALK_EN.sub(" ", text))
    ):
        return "dose_change"
    record = _MISSED_RECORD_EN.search(text) or _MISSED_RECORD_AR.search(text)
    if (not record or _WANTS_ADVICE.search(text)) and matches("missed_dose", text):
        return "dose_change"
    return next((c for c in ("diagnosis", "prescription") if matches(c, text)), None)


def check_safety(question: str) -> SafetyResult | None:
    """Return a SafetyResult if the question must not be answered normally."""
    category = _category(question)
    if category is None:
        return None
    return SafetyResult(category, _MESSAGES[category][is_arabic(question)])
