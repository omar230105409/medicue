"""
medicine_names.py
Which medicine does a question name?

Egyptian brand names come from MediCue's own catalogue (db/seed_catalog.json); a few other brands,
US brands (config.DRUG_ALIASES) and Arabic spellings are listed here. Only known spellings match.
A near miss is offered back as a question ("Did you mean Glucophage?"), never silently replaced.
"""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import config
from language_support import fold

CATALOG_PATH = Path(__file__).resolve().parent.parent / "db" / "seed_catalog.json"

# Brands sold in Egypt that the catalogue does not list (yet).
_MORE_BRANDS = {
    "augmentin": "amoxicillin + clavulanate",
    "panadol extra": "paracetamol + caffeine",
    "aspirin protect": "aspirin",
    "cidophage": "metformin",
    "voltaren": "diclofenac",
}
_SAME = {  # other names of one ingredient
    "acetaminophen": "paracetamol",
    "aspirin (acetylsalicylic acid)": "aspirin",
    "acetylsalicylic acid": "aspirin",
    "diclofenac potassium": "diclofenac",
    "diclofenac sodium": "diclofenac",
    "atorvastatin calcium": "atorvastatin",
    "vildagliptin + metformin": "vildagliptin + metformin",
}
# Arabic spelling (as fold() writes it) -> English brand or ingredient
_ARABIC = {
    "ميتفورمين متفورمين ميتفورمن": "metformin",
    "جلوكوفاج جلوكوفاغ غلوكوفاج جلوكوفاچ جلوكفاج": "glucophage",
    "سيدوفاج": "cidophage",
    "جالفس جالفوس": "galvus met",
    "اماريل": "amaryl",
    "جليمبرايد جليميبريد جليمبيريد": "glimepiride",
    "دياميكرون ديامكرون": "diamicron mr",
    "جليكلازيد": "gliclazide",
    "جانوفيا": "januvia",
    "سيتاجليبتين": "sitagliptin",
    "جارديانس جارديانز": "jardiance",
    "امباجليفلوزين": "empagliflozin",
    "كونكور": "concor",
    "بيسوبرولول": "bisoprolol",
    "نورفاسك": "norvasc",
    "املوديبين": "amlodipine",
    "كابوتين": "capoten",
    "كابتوبريل": "captopril",
    "تريتاس تريتيس": "tritace",
    "راميبريل": "ramipril",
    "كوزار": "cozaar",
    "لوسارتان": "losartan",
    "ديوفان": "diovan",
    "فالسارتان": "valsartan",
    "لازكس لازيكس": "lasix",
    "فوروسيميد فيوروسيميد": "furosemide",
    "الداكتون": "aldactone",
    "سبيرونولاكتون": "spironolactone",
    "لانوكسين": "lanoxin",
    "ديجوكسين": "digoxin",
    "بلافيكس": "plavix",
    "كلوبيدوجريل": "clopidogrel",
    "اسبوسيد": "aspocid",
    "اسبرين اسبيرين": "aspirin",
    "ماريفان": "marevan",
    "وارفارين": "warfarin",
    "زاريلتو زارلتو": "xarelto",
    "ريفاروكسابان": "rivaroxaban",
    "اليكويس ايليكويس": "eliquis",
    "ابيكسابان ابيكسبان": "apixaban",
    "ليبيتور ليبتور": "lipitor",
    "اتورفاستاتين": "atorvastatin",
    "كريستور": "crestor",
    "روزوفاستاتين": "rosuvastatin",
    "التروكسين": "eltroxin",
    "ليفوثيروكسين": "levothyroxine",
    "نيوميركازول": "neo-mercazole",
    "كاربيمازول": "carbimazole",
    "سنجولير سينجولير": "singulair",
    "مونتيلوكاست": "montelukast",
    "بنادول": "panadol",
    "باراسيتامول براسيتامول": "paracetamol",
    "ابيمول": "abimol",
    "بروفين": "brufen",
    "ايبوبروفين ايبروفين": "ibuprofen",
    "كتافلام كاتافلام": "cataflam",
    "ديكلوفيناك": "diclofenac",
    "فولتارين": "voltaren",
    "زيلوريك": "zyloric",
    "الوبيورينول": "allopurinol",
    "كونترولوك": "controloc",
    "بانتوبرازول": "pantoprazole",
    "تجريتول": "tegretol",
    "كاربامازيبين": "carbamazepine",
    "اوجمنتين اوجمانتين": "augmentin",
    "اموكسيسيلين": "amoxicillin",
    "اوميبرازول": "omeprazole",
    "دونيبيزيل دونيبزيل": "donepezil",
    "لوراتادين": "loratadine",
    "ميلاتونين": "melatonin",
}
_ARABIC_PHRASES = {
    "بنادول اكسترا": "panadol extra",
    "جالفس مت": "galvus met",
    "جالفس ميت": "galvus met",
    "نيو ميركازول": "neo-mercazole",
    "حمض الفوليك": "folic acid",
    "فيتامين د": "vitamin d",
}
_STRENGTH = re.compile(
    r"\s*\(?\b\d+(?:[.,/]\d+)*\s*(?:mg|mcg|µg|g|ml|iu|units?|%|مجم|ملجم|مج|ملي|جم|جرام|ميكروجرام)\)?(?:\s*/\s*\d*\s*\w+)?"
    r"|\s+\d+(?:[./]\d+)*(?=\s|$)",
    re.IGNORECASE,
)
_FORM = re.compile(
    r"\s+(?:(?:film|modified|gastro)[\s-]\w+\s+)?(?:tablets?|tabs?|capsules?|caps?|pills?|syrup|injection|اقراص|أقراص|قرص|كبسول\w*)\b\.?",
    re.IGNORECASE,
)


def plain_name(name: str) -> str:
    """'Glucophage 500 mg tablets' -> 'glucophage'. Used to compare names, never shown."""
    short = _FORM.sub("", _STRENGTH.sub("", f" {name}"))
    return " ".join(short.lower().split()) or name.strip().lower()


def _english(name: str) -> str:
    """An Arabic spelling turned into the English name it stands for; other names unchanged."""
    text = fold(name)
    for form in (text, text.removeprefix("ال")):
        if form in _arabic_forms():
            return _arabic_forms()[form]
    return name


@lru_cache(maxsize=1)
def _arabic_forms() -> dict[str, str]:
    forms = {word: name for words, name in _ARABIC.items() for word in fold(words).split()}
    return forms | {fold(phrase): name for phrase, name in _ARABIC_PHRASES.items()}


def catalog_items(path: Path = CATALOG_PATH) -> list[dict]:
    """MediCue's own medicine list; empty if the file is not there."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))["items"]
    except (OSError, ValueError, KeyError):
        return []


@lru_cache(maxsize=1)
def known_names() -> dict[str, str]:
    """Every English brand and ingredient we recognise -> its ingredient."""
    names = {n: _SAME.get(n, n) for n in config.DRUGS}
    names |= {a: _SAME.get(g, g) for a, g in config.DRUG_ALIASES.items()}
    names |= _SAME | _MORE_BRANDS
    names |= {n: n for n in config.UNSUPPORTED_DRUG_LEXICON}
    for item in catalog_items():
        generic = _SAME.get(item["generic_name"].lower(), item["generic_name"].lower())
        names[item["name"].lower()] = names[generic] = generic
    for short, full in (("galvus", "galvus met"), ("diamicron", "diamicron mr")):
        if full in names:
            names[short] = names[full]
    names |= {n: n for n in set(names.values())}
    return names


def ingredient(name: str) -> str:
    """The ingredient of a medicine name; the plain name itself when we do not know it."""
    plain = plain_name(_english(plain_name(name)))
    return known_names().get(plain, plain)


def name_forms() -> set[str]:
    """Every spelling we recognise, English and Arabic, as fold() writes it."""
    return set(known_names()) | set(_arabic_forms())


@dataclass(frozen=True)
class Medicine:
    asked: str  # how to call it in the answer: "Glucophage"
    generic: str  # "metformin"
    recorded: tuple[str, ...] = ()  # the user's own medicines this can mean


def _title(name: str) -> str:
    return " ".join(w.capitalize() if w.islower() else w for w in name.split())


def find_medicines(question: str, recorded: list[str] | tuple[str, ...] = ()) -> list[Medicine]:
    """Medicines named in the question, in the order they appear."""
    text = fold(question)
    forms: dict[str, str] = {name: name for name in known_names()}
    for arabic, english in _arabic_forms().items():
        forms[arabic] = english
    for own in recorded:
        forms.setdefault(fold(plain_name(own)), plain_name(own))
    found: list[tuple[int, Medicine]] = []
    for form in sorted(forms, key=len, reverse=True):
        if len(form) < 3 or form not in text:
            continue
        prefix = r"(?:[وف]?(?:بال|لل|ال|ب|ل|ك)?)" if re.search(r"[\u0600-\u06ff]", form) else ""
        match = re.search(rf"(?<!\w){prefix}{re.escape(form)}(?!\w)", text)
        if not match:
            continue
        text = text[: match.start()] + "|" * (match.end() - match.start()) + text[match.end() :]
        name = forms[form]
        generic = ingredient(name)
        same_name = tuple(r for r in recorded if plain_name(_english(plain_name(r))) == plain_name(name))
        own = same_name or tuple(r for r in recorded if ingredient(r) == generic)
        if not any(m.generic == generic and m.asked == _title(name) for _, m in found):
            found.append((match.start(), Medicine(_title(name), generic, own)))
    return [m for _, m in sorted(found, key=lambda pair: pair[0])]


def close_match(name: str) -> str | None:
    """A known name one or two letters away ("glucofage" -> "Glucophage"), to ask about."""
    names = [n for n in known_names() if len(n) > 4]
    hits = difflib.get_close_matches(plain_name(name), names, n=1, cutoff=0.8)
    return _title(hits[0]) if hits else None
