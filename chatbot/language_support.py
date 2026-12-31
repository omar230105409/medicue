"""Conservative Arabic intent/name normalization (not free-form translation).
Only exact spellings from a small explicit dictionary are accepted.
"""

import re
import unicodedata


def arabic_text(q):
    q = "".join(c for c in unicodedata.normalize("NFKC", q) if not unicodedata.combining(c))
    return " ".join(q.lower().translate(str.maketrans("أإآىـ", "اااي ")).strip(" ؟?!.").split())


_ARABIC = re.compile(r"[\u0600-\u06ff]")
_FOLD = str.maketrans("أإآٱىةؤئگچڤپ٠١٢٣٤٥٦٧٨٩", "اااايهويججفب0123456789", "ـء")


def is_arabic(q):
    """Should this question be answered in Arabic?"""
    return _ARABIC.search(q) is not None


def fold(q):
    """One spelling for matching: lower case, no diacritics, one form of alef, yaa and taa marbuta,
    western digits, no punctuation except apostrophes, no letter written three times or more."""
    q = "".join(c for c in unicodedata.normalize("NFKC", q) if not unicodedata.combining(c))
    q = q.lower().replace("\u2019", "'").replace("\u2018", "'").replace("`", "'").translate(_FOLD)
    q = re.sub(r"(\D)\1{2,}", r"\1\1", q)
    return " ".join(re.sub(r"[^\w\s'.,?!;:%/+-]|_", " ", q.translate({0x061F: "?", 0x060C: ","})).split())


ARABIC_NAMES = {
    "ميتفورمين": "metformin",
    "الميتفورمين": "metformin",
    "متفورمين": "metformin",
    "جلوكوفاج": "glucophage",
    "ايبوبروفين": "ibuprofen",
    "الايبوبروفين": "ibuprofen",
    "ايبروفين": "ibuprofen",
    "اسبرين": "aspirin",
    "الاسبرين": "aspirin",
    "وارفارين": "warfarin",
    "الوارفارين": "warfarin",
    "اتورفاستاتين": "atorvastatin",
    "الاتورفاستاتين": "atorvastatin",
    "دونيبيزيل": "donepezil",
    "دونيبزيل": "donepezil",
    "الوميبرازول": "omeprazole",
    "اوميبرازول": "omeprazole",
    "املوديبين": "amlodipine",
    "الاملوديبين": "amlodipine",
    "الوبيورينول": "allopurinol",
    "ابيكسبان": "apixaban",
    "ابيكسابان": "apixaban",
    "لوراتادين": "loratadine",
}


def _drug(s):
    s = s.strip()
    return (
        ARABIC_NAMES.get(s)
        or ARABIC_NAMES.get("ال" + s)
        or (s if re.fullmatch(r"[a-z][a-z0-9-]*(?: [a-z0-9-]+){0,2}", s) else None)
    )


def canonical_arabic(q):
    q = arabic_text(q)
    exact = {
        "ما هي ادويتي": "What medications am I taking?",
        "ما هي مواعيد ادويتي": "What is my medication schedule?",
        "ما هي الاعراض الجانبيه لادويتي": "What are the side effects of my medications?",
        "ما هي الاعراض الجانبية لادويتي": "What are the side effects of my medications?",
        "ما هي تحذيرات ادويتي": "What are the warnings for my medications?",
        "هل تتفاعل ادويتي مع بعضها": "Do my medications interact with each other?",
        "كم عدد ادويتي": "How many medications are in my profile?",
    }
    if q in exact:
        return exact[q]
    specs = (
        (
            r"(?:ما هي|ما هى|ايه) (?:الاعراض|الاثار) الجانبي(?:ة|ه) (?:لل|ل)?(.+)",
            "What are the side effects of {}?",
        ),
        (r"(?:ما هي|ايه) (?:استخدامات|دواعي استعمال) (.+)", "What is {} used for?"),
        (r"(?:ما هو|ما هي|ايه هو) (.+)", "What is {} used for?"),
        (r"(?:كيف يعمل|كيف يعمل دواء) (.+)", "How does {} work?"),
        (r"(?:ما هي|ايه) تحذيرات (.+)", "What are the warnings for {}?"),
        (r"كم مرة (?:يجب ان |مفروض |لازم )?(?:اخذ|اخد|اتناول) (.+)", "How often should I take {}?"),
        (r"متى (?:يجب ان )?(?:اخذ|اخد|اتناول) (.+)", "When should I take {}?"),
        (r"ما هي جرعتي (?:من|ل) (.+)", "What is my prescribed dose of {}?"),
        (r"لماذا (?:اخذ|اخد|اتناول) (.+)", "Why am I taking {}?"),
    )
    for pattern, fmt in specs:
        m = re.fullmatch(pattern, q)
        if m:
            name = _drug(m[1])
            return fmt.format(name) if name else None
    m = re.fullmatch(r"هل يمكنني تناول (.+?) مع (.+)", q)
    if m:
        a, b = map(_drug, m.groups())
        if a and b:
            return f"Can I take {a} with {b}?"
    return None
