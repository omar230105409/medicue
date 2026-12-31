"""
drug_catalog.py
Knows which drugs and label sections are in the knowledge base, and works out
which drug(s) and which label section(s) a question is asking about.

This is what lets the RAG pipeline:
  * search ONLY the documents of the drug the user named,
  * refuse drugs that are not in the knowledge base (never substitute),
  * notice when a drug's label has no section for what was asked.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

import config

# --------------------------------------------------------------------------- catalog


@dataclass
class DrugInfo:
    """One drug in the knowledge base and the label sections actually stored."""

    name: str  # canonical name, e.g. "metformin"
    generic_name: str = ""  # label generic name, e.g. "metformin hydrochloride"
    label_type: str = ""  # "Rx" or "OTC"
    source: str = ""  # DailyMed URL of the label
    sections: dict[str, str] = field(default_factory=dict)  # field -> readable title
    brands: tuple[str, ...] = ()


class DrugCatalog:
    """Index of drugs/sections present in the vector store."""

    def __init__(self, drugs: dict[str, DrugInfo]):
        self.drugs = drugs

    @classmethod
    def from_metadatas(cls, metadatas: list[dict]) -> DrugCatalog:
        drugs: dict[str, DrugInfo] = {}
        for meta in metadatas:
            name = meta.get("drug")
            if not name:
                continue
            info = drugs.setdefault(
                name,
                DrugInfo(
                    name=name,
                    generic_name=meta.get("generic_name", ""),
                    label_type=meta.get("label_type", ""),
                    source=meta.get("source", ""),
                    brands=tuple(b.strip().lower() for b in meta.get("brands", "").split(",") if b.strip()),
                ),
            )
            info.sections[meta.get("section_field", "")] = meta.get("section", "")
        return cls(drugs)

    @classmethod
    def from_names(cls, names: list[str]) -> DrugCatalog:
        """Names only (no section data). Lets the router recognise drug names even
        when the knowledge base cannot be opened (e.g. Ollama is down)."""
        return cls({n: DrugInfo(name=n) for n in names})

    @classmethod
    def from_store(cls, store) -> DrugCatalog:
        """Build from a LangChain Chroma store (reads metadata only)."""
        return cls.from_metadatas(store.get(include=["metadatas"])["metadatas"])

    @property
    def names(self) -> list[str]:
        return sorted(self.drugs)

    def __contains__(self, drug: str) -> bool:
        return drug in self.drugs

    def __len__(self) -> int:
        return len(self.drugs)

    def sections_for(self, drug: str) -> dict[str, str]:
        return self.drugs[drug].sections if drug in self.drugs else {}

    def name_variants(self) -> dict[str, str]:
        """Every way of writing a supported drug -> canonical name."""
        variants: dict[str, str] = {}
        for name, info in self.drugs.items():
            variants[name] = name
            if info.generic_name:
                variants[info.generic_name] = name
        for alias, target in config.DRUG_ALIASES.items():
            if target in self.drugs:
                variants[alias] = target
        return variants


# --------------------------------------------------------------------------- drug detection

# Words that can follow "side effects of ..." etc. but are not drug names.
_NON_DRUG_WORDS = {
    "it",
    "its",
    "this",
    "that",
    "these",
    "those",
    "them",
    "they",
    "my",
    "your",
    "our",
    "the",
    "a",
    "an",
    "any",
    "all",
    "some",
    "each",
    "both",
    "other",
    "another",
    "more",
    "medicine",
    "medicines",
    "medication",
    "medications",
    "drug",
    "drugs",
    "pill",
    "pills",
    "tablet",
    "tablets",
    "capsule",
    "capsules",
    "dose",
    "doses",
    "treatment",
    "treatments",
    "taking",
    "using",
    "me",
    "him",
    "her",
    "people",
    "patients",
    "children",
    "kids",
    "adults",
    "elderly",
    "women",
    "men",
    "pregnancy",
    "pregnant",
    "food",
    "foods",
    "alcohol",
    "grapefruit",
    "caffeine",
    "coffee",
    "smoking",
    "exercise",
    "kidney",
    "kidneys",
    "liver",
    "heart",
    "diabetes",
    "hypertension",
    "cholesterol",
    "pain",
    "fever",
    "infection",
    "infections",
    "asthma",
    "allergies",
    "allergy",
    "label",
    "labels",
    "fda",
    "prescription",
    "prescriptions",
    "long",
    "term",
    "high",
    "low",
    "too",
    "much",
    "overdose",
    "use",
    "usage",
    "side",
    "effect",
    "effects",
    "warning",
    "warnings",
    "interaction",
    "interactions",
    "reaction",
    "reactions",
    "dosage",
    "dosing",
    "contraindication",
    "contraindications",
    "precaution",
    "precautions",
    "risk",
    "risks",
    "stomach",
    "blood",
    "sugar",
    "pressure",
    "weight",
    "sleep",
    "skin",
    "eyes",
    "what",
    "which",
    "how",
    "when",
    "why",
    "who",
    "about",
    "say",
    "says",
    "does",
    "do",
    "is",
    "are",
    "was",
    "were",
    "be",
    "and",
    "or",
    "with",
    "for",
    "of",
    "on",
    "in",
    "to",
    "from",
    "regarding",
    "concerning",
    "list",
    "common",
    "serious",
    "possible",
    "known",
    "main",
    "major",
    "important",
    "general",
    "usual",
    "typical",
}

# Phrases that introduce a drug name, e.g. "side effects of <X>", "what is <X> used for".
_DRUG_SLOT_PATTERNS = [
    r"(?:side[\s-]?effects?|adverse\s+(?:effects?|reactions?)|warnings?|precautions?|"
    r"contraindications?|interactions?|dosage|dosing|doses?|uses?|indications?|risks?)"
    r"\s+(?:of|for|with)\s+(?P<x>[a-z][a-z\-]+)",
    r"what\s+(?:is|are)\s+(?P<x>[a-z][a-z\-]+)\s+(?:used|prescribed|taken|given|indicated)\s+for",
    r"what\s+does\s+(?P<x>[a-z][a-z\-]+)\s+(?:do|treat)",
    r"tell\s+me\s+about\s+(?P<x>[a-z][a-z\-]+)",
    r"(?:information|info)\s+(?:about|on)\s+(?P<x>[a-z][a-z\-]+)",
    r"(?P<x>[a-z][a-z\-]+)(?:'s)?\s+(?:side[\s-]?effects?|contraindications|interactions|dosage)",
]
_SUFFIX_EXCLUSIONS = {"cholesterol", "testosterone", "progesterone", "hormone", "cortisone"}


@dataclass
class DrugMention:
    """What a question says about drugs."""

    supported: list[str] = field(default_factory=list)  # canonical names in the KB
    unsupported: list[str] = field(default_factory=list)  # names we recognise but don't have
    classes: list[str] = field(default_factory=list)  # e.g. "statins"
    corrections: dict[str, str] = field(default_factory=dict)  # typo -> canonical

    @property
    def any_drug(self) -> bool:
        return bool(self.supported or self.unsupported)


def _normalise(text: str) -> str:
    text = text.lower().replace("\u2019", "'")
    return re.sub(r"[^a-z0-9'\-\s]", " ", text)


def _find_terms(text: str, terms: list[str]) -> list[tuple[str, tuple[int, int]]]:
    """Whole-word matches of terms in text, longest terms first, without overlaps."""
    found, taken = [], []
    for term in sorted(terms, key=len, reverse=True):
        for m in re.finditer(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", text):
            span = m.span()
            if not any(span[0] < e and s < span[1] for s, e in taken):
                taken.append(span)
                found.append((term, span))
    return found


def detect_drugs(question: str, catalog: DrugCatalog) -> DrugMention:
    """Identify supported drugs, unsupported drugs and drug classes in a question."""
    text = _normalise(question)
    mention = DrugMention()
    masked = list(text)

    def mask(span):
        # "_" keeps masked names as a barrier, so neighbouring words don't become adjacent.
        for i in range(*span):
            masked[i] = "_"

    def add(lst, value):
        if value not in lst:
            lst.append(value)

    # 1. Supported drugs (canonical, generic and brand names), in question order.
    variants = catalog.name_variants()
    for term, span in sorted(_find_terms(text, list(variants)), key=lambda f: f[1][0]):
        add(mention.supported, variants[term])
        mask(span)

    # 2. Known drugs that are not in the knowledge base.
    for term, span in _find_terms("".join(masked), sorted(config.UNSUPPORTED_DRUG_LEXICON)):
        add(mention.unsupported, term)
        mask(span)

    # 3. Drug classes ("statins", "antibiotics", ...).
    for term, span in _find_terms("".join(masked), sorted(config.DRUG_CLASS_TERMS)):
        add(mention.classes, term)
        mask(span)

    remaining = "".join(masked)
    tokens = re.findall(r"[a-z][a-z\-]+", remaining)

    # 4. Small typos of supported drugs ("metfromin" -> "metformin").
    single_word_variants = {v: c for v, c in variants.items() if " " not in v and len(v) >= 5}
    for token in tokens:
        if len(token) < 5 or token in _NON_DRUG_WORDS:
            continue
        close = difflib.get_close_matches(token, list(single_word_variants), n=1, cutoff=0.85)
        if close:
            canonical = single_word_variants[close[0]]
            add(mention.supported, canonical)
            mention.corrections[token] = canonical
            remaining = re.sub(rf"(?<![a-z]){re.escape(token)}(?![a-z])", "_", remaining)

    # 5. Unknown words that look like drug names (typical endings).
    for token in re.findall(r"[a-z][a-z\-]+", remaining):
        if (
            len(token) >= 7
            and token not in _SUFFIX_EXCLUSIONS
            and token not in _NON_DRUG_WORDS
            and token.endswith(config.DRUG_NAME_SUFFIXES)
        ):
            add(mention.unsupported, token)
            remaining = re.sub(rf"(?<![a-z]){re.escape(token)}(?![a-z])", "_", remaining)

    # 6. A word in a "drug slot" ("side effects of X") that we don't know at all.
    for pattern in _DRUG_SLOT_PATTERNS:
        for m in re.finditer(pattern, remaining):
            word = m.group("x").strip("-")
            if len(word) >= 4 and word not in _NON_DRUG_WORDS and not any(word in c for c in mention.classes):
                add(mention.unsupported, word)
    return mention


# --------------------------------------------------------------------------- section intent


@dataclass(frozen=True)
class SectionIntent:
    """A kind of information the user can ask for, mapped to label fields."""

    key: str
    title: str
    fields: tuple[str, ...]  # prescription-label fields that answer it
    otc_alternatives: tuple[str, ...]  # related OTC "Drug Facts" fields, if any
    patterns: tuple[str, ...]
    # Generic phrasings ("what is X for") that count only if no other section is asked
    # for: "What are the warnings for X?" is a warnings question, not a uses question.
    weak_patterns: tuple[str, ...] = ()


SECTION_INTENTS = (
    SectionIntent(
        "indications",
        "Indications and Usage",
        ("indications_and_usage",),
        ("purpose",),
        (
            r"\bused?\s+(?:for|to)\b",
            r"\bindicat",
            r"\btreats?\b",
            r"\bpurpose\b",
            r"\bwhat\s+does\s+[\w\-]+\s+do\b",
            r"\buses\b",
        ),
        weak_patterns=(r"\bwhat\s+(?:is|are)\s+[\w\s\-]+?\s+for\b",),
    ),
    SectionIntent(
        "side_effects",
        "Adverse Reactions (Side Effects)",
        ("adverse_reactions",),
        ("stop_use",),
        (r"side[\s-]?effects?", r"\badverse\b", r"\breactions?\b"),
    ),
    SectionIntent(
        "warnings",
        "Warnings and Precautions",
        ("boxed_warning", "warnings", "warnings_and_cautions", "precautions"),
        ("ask_doctor", "when_using", "stop_use"),
        (r"\bwarn", r"\bprecaution", r"\brisks?\b", r"\bdanger", r"\bboxed\b"),
    ),
    SectionIntent(
        "contraindications",
        "Contraindications",
        ("contraindications",),
        ("do_not_use",),
        (
            r"contraindicat",
            r"\bwho\s+should\s+not\b",
            r"\bshould\s+not\s+(?:take|use)\b",
            r"\bnot\s+be\s+(?:taken|used)\b",
        ),
    ),
    SectionIntent(
        "interactions",
        "Drug Interactions",
        ("drug_interactions",),
        ("ask_doctor_or_pharmacist",),
        (r"\binteract", r"\btogether\b", r"\bcombin", r"\bmix(?:ed|ing)?\b", r"\bwith\s+(?:other|another)\b"),
    ),
    SectionIntent(
        "dosage",
        "Dosage and Administration",
        ("dosage_and_administration",),
        (),
        (
            r"\bdos(?:e|es|age|ing)\b",
            r"\bhow\s+(?:much|many|often)\b",
            r"\bhow\s+to\s+take\b",
            r"\bhow\s+(?:should|do)\s+(?:i|you)\s+take\b",
            r"\badminist",
        ),
    ),
)
INTENTS_BY_KEY = {i.key: i for i in SECTION_INTENTS}


# A broad question about one drug and nothing else: "What is metformin?", "Tell me about
# Glucophage". Without a section to aim at, the search scored below the threshold, so
# these are answered from the drug's Indications and Usage section.
_BROAD_DRUG_QUESTION = re.compile(
    r"^\s*(?:what\s+is|what's|whats|tell\s+me\s+(?:more\s+)?about|"
    r"(?:give\s+me\s+)?(?:info|information)\s+(?:about|on)|what\s+do\s+you\s+know\s+about|"
    r"describe|explain)\s+"
    r"(?!(?:my|your|our|his|her|their)\b)(?:the\s+)?(?:(?:drug|medication|medicine)\s+)?"
    r"[a-z0-9\-']+(?:\s+[a-z0-9\-']+)?\s*$"
)


def is_broad_drug_question(question: str, mention: DrugMention | None) -> bool:
    """True for "What is metformin?" / "Tell me about Glucophage": one drug, nothing else."""
    return bool(
        mention
        and len(mention.supported) == 1
        and not mention.unsupported
        and _BROAD_DRUG_QUESTION.match(_normalise(question))
    )


def detect_section_intents(question: str, mention: DrugMention | None = None) -> list[SectionIntent]:
    """Which label sections the question asks about ([] = no specific section)."""
    text = _normalise(question)
    intents = [i for i in SECTION_INTENTS if any(re.search(p, text) for p in i.patterns)]
    if not intents:
        intents = [i for i in SECTION_INTENTS if any(re.search(p, text) for p in i.weak_patterns)]
    # "Can I take ibuprofen with warfarin?" -> an interaction question, but only when
    # nothing else was asked ("side effects of A and B" stays a side-effects question).
    if (
        not intents
        and mention
        and len(mention.supported) + len(mention.unsupported) >= 2
        and re.search(r"\b(?:with|and|plus|together)\b", text)
    ):
        intents.append(INTENTS_BY_KEY["interactions"])
    if not intents and is_broad_drug_question(question, mention):
        intents.append(INTENTS_BY_KEY["indications"])
    return intents


@dataclass
class SectionPlan:
    """For one drug: which fields to search and what is missing from its label."""

    drug: str
    fields: list[str] = field(default_factory=list)  # fields to restrict the search to
    missing: list[SectionIntent] = field(default_factory=list)  # asked for, not on the label
    substitutes: dict[str, list[str]] = field(default_factory=dict)  # intent -> OTC titles used

    @property
    def answerable(self) -> bool:
        return bool(self.fields)


def plan_sections(drug: str, intents: list[SectionIntent], catalog: DrugCatalog) -> SectionPlan:
    """Decide which stored sections can answer the requested intents for a drug.

    If the label lacks the requested section, a related OTC section is used when
    the label has one (e.g. aspirin "Do Not Use" for a contraindications question);
    otherwise the intent is reported as missing.
    """
    available = catalog.sections_for(drug)
    plan = SectionPlan(drug=drug)
    if not intents:  # no particular section asked -> search the whole label
        plan.fields = list(available)
        return plan
    for intent in intents:
        primary = [f for f in intent.fields if f in available]
        if primary:
            plan.fields += [f for f in primary if f not in plan.fields]
            continue
        plan.missing.append(intent)
        alternates = [f for f in intent.otc_alternatives if f in available]
        if alternates:
            plan.fields += [f for f in alternates if f not in plan.fields]
            plan.substitutes[intent.key] = [available[f] for f in alternates]
    return plan
