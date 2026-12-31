"""
question_router.py
Decides which part of MediAssist answers a question.

Routes
------
GENERAL  -> FDA drug-label knowledge base (RAG).
            "What is metformin used for?", "Can I take ibuprofen with warfarin?"
PATIENT  -> patient database only.
            "What medications am I taking?", "What is my metformin dose?"
MIXED    -> both: the patient's recorded medications first, then the FDA labels.
            INTERACTION         "Can I take ibuprofen with my metformin?"
            LABEL_INFO          "What are the side effects of my medications?"
            PRESCRIBED_VS_LABEL "How often should I take metformin?" (ambiguous: show
                                 the recorded prescription AND the label, clearly separated)
CLARIFY  -> too vague to answer ("Is it safe?"): ask the user to be specific.

The router is rule based. It looks at several signals, not single keywords:
named drugs (with brand names and typos), first-person wording, possessive references
to the patient's own medications ("my metformin", "the pills I take"), section
intents (side effects, interactions...), patient intents (list, schedule, dose...)
and phrasing that separates "what do I take" from "what should I take".

Rule 4 of Phase 5: a drug the user mentions is never assumed to be prescribed. The
router only records that the user *referred* to it as theirs; the assistant then
checks it against the patient's actual record.

The router never reads patient data, so routing cannot leak another patient's record.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import config
from drug_catalog import DrugCatalog, detect_drugs, detect_section_intents
from patient_database import detect_patient_intents, mentions_third_party

GENERAL, PATIENT, MIXED, CLARIFY = "general", "patient", "mixed", "clarify"
INTERACTION, LABEL_INFO, PRESCRIBED_VS_LABEL = "interaction", "label_info", "prescribed_vs_label"

_FIRST_PERSON = re.compile(
    r"\b(?:i|me|my|mine|myself|i'm|im|i've|i'd)\b|(?:دوائي|أدويتي|ادويتي|جرعتي|علاجي|مواعيدي)"
)
_ALL_MY_MEDS = [
    r"\bmy\s+(?:current\s+|other\s+|daily\s+|regular\s+|prescribed\s+|usual\s+)?"
    r"(?:medications?|medicines?|meds|drugs|pills|prescriptions?|tablets)\b",
    r"\b(?:the\s+)?(?:medications?|medicines?|meds|drugs|pills|tablets)\s+(?:that\s+|which\s+)?"
    r"i(?:'m|\s+am)?\s+(?:currently\s+)?(?:take|taking|on|prescribed|use|using)\b",
    r"\bwhat\s+i(?:'m|\s+am)\s+(?:currently\s+)?(?:taking|on)\b",
    r"\bany\s+of\s+my\b",
    r"أدويتي|ادويتي|دوائي|علاجي",
]
_INTERACTION_CUE = [
    r"\binteract",
    r"\btogether\b",
    r"\bcombin",
    r"\bmix(?:ed|ing)?\b",
    r"\balong\s*(?:side)?\s+with\b",
    r"\bwith\s+my\b",
    r"\b(?:take|use|have)\s+[\w\-]+(?:\s+[\w\-]+)?\s+(?:with|and|plus)\b",
]
# "Is ibuprofen safe for me?", "Can I take ibuprofen?" -> check against the patient's medications
_PERSONAL_SAFETY = [
    r"\b(?:safe|ok|okay|alright|fine|good)\b[\w\s']{0,25}\bfor\s+me\b",
    r"\bfor\s+me\s+to\s+(?:take|use)\b",
    r"\b(?:can|could|may)\s+i\s+(?:safely\s+)?(?:take|use|have)\b",
    r"\bis\s+it\s+(?:safe|ok|okay)\s+(?:for\s+me\s+)?to\s+(?:take|use)\b",
]
# Asking what the patient currently does ("do I take") vs asking for guidance ("should I take").
_REGIMEN = [
    r"\b(?:do|did)\s+i\s+(?:take|use|need)\b",
    r"\bam\s+i\s+(?:taking|on|prescribed|using)\b",
    r"\bi(?:'m|\s+am)\s+(?:taking|on|prescribed)\b",
    r"\bi\s+take\b",
    r"\bmy\s+(?:\w+\s+){0,2}(?:dose|doses|dosage|schedule|prescription|regimen)\b",
    r"\bwas\s+i\s+prescribed\b",
    r"\bprescribed\s+(?:to|for)\s+me\b",
]
_GUIDANCE = [
    r"\b(?:should|must|can|could|may)\s+i\s+take\b",
    r"\bdo\s+i\s+need\s+to\s+take\b",
    r"\bhow\s+(?:much|many|often)\s+[\w\s\-]{0,30}?should\b",
    r"\bis\s+it\s+ok\s+to\s+take\b",
]
_LABEL_WORDS = re.compile(r"\b(?:label|labels|fda|leaflet|package\s+insert)\b")
_SYMPTOM_POSSESSIVE = re.compile(
    r"\bmy\s+(?:head|stomach|back|chest|throat|leg|legs|arm|arms|skin|eye|eyes|tooth|teeth|ear|ears|"
    r"knee|knees|joints?|muscles?|heart|body|symptoms?|pain|cough|fever|rash|headache)\b"
)
_VAGUE = re.compile(
    r"^\s*(?:is\s+(?:it|this|that)|what\s+about|and|so|ok|okay|help|what\s+should\s+i\s+do)\b"
)
# A label topic with nothing else: "What are the warnings?", "What are its side effects?".
# Answering it would mean picking drugs at random, so the router asks which one is meant.
_TOPIC_ONLY = re.compile(
    r"^\s*(?:(?:what|which)\s+(?:are|is|were)|tell\s+me(?:\s+about)?|list|show(?:\s+me)?|give\s+me|any)?\s*"
    r"(?:the\s+|any\s+|its\s+|their\s+|some\s+)?(?:possible\s+|common\s+|main\s+|serious\s+|known\s+)?"
    r"(?:side[\s\-]+effects?|warnings?|contraindications?|(?:drug\s+)?interactions?|dosages?|doses?|"
    r"uses?|indications?|adverse\s+(?:reactions?|effects?)|precautions?|risks?)"
    r"(?:\s+(?:of\s+)?(?:it|this|that|them|this\s+(?:drug|medication|medicine)))?\s*[?.!]*\s*$"
)
_DOSE_OR_SCHEDULE = {"dosage", "schedule"}
_PREFIX_BLOCKERS = {
    "can",
    "could",
    "should",
    "may",
    "might",
    "would",
    "will",
    "to",
    "when",
    "if",
    "do",
    "does",
}


def _any(patterns, text: str) -> bool:
    return any(re.search(p, text) for p in patterns)


@dataclass
class RouteDecision:
    route: str
    reason: str
    mode: str | None = None  # for MIXED
    drugs: list[str] = field(default_factory=list)  # all drugs named (in KB or not)
    patient_refs: list[str] = field(default_factory=list)  # named AS the patient's ("my metformin")
    all_patient_meds: bool = False  # "my medications", "what I take"
    new_drugs: list[str] = field(default_factory=list)  # named drugs NOT referred to as theirs
    section_intents: list[str] = field(default_factory=list)  # label sections asked about
    patient_intents: list[str] = field(default_factory=list)  # list / schedule / dosage / count / profile


class QuestionRouter:
    """Rule-based router (deterministic, testable, no model call)."""

    def __init__(self, catalog: DrugCatalog | None = None):
        # Drug names come from the knowledge base when available, else from config,
        # so routing still works when the knowledge base is unavailable.
        self.catalog = catalog or DrugCatalog.from_names(config.DRUGS)

    # ------------------------------------------------------------------ helpers

    def _surface_forms(self, mention) -> dict[str, list[str]]:
        """How each detected drug may be written in the question."""
        forms: dict[str, list[str]] = {}
        for variant, canonical in self.catalog.name_variants().items():
            forms.setdefault(canonical, []).append(variant)
        for typo, canonical in mention.corrections.items():
            forms.setdefault(canonical, []).append(typo)
        for name in mention.unsupported:
            forms.setdefault(name, []).append(name)
        return forms

    def _patient_refs(self, text: str, drugs: list[str], forms: dict[str, list[str]]) -> list[str]:
        """Drugs the user refers to as their own ("my X", "I take X", "the X I'm on")."""
        refs = []
        for drug in drugs:
            for form in forms.get(drug, [drug]):
                f = re.escape(form)
                own = [
                    rf"\bmy\s+(?:current\s+|daily\s+|regular\s+|prescribed\s+|usual\s+)?{f}\b",
                    rf"\b{f}\s+(?:that\s+|which\s+)?i(?:'m|\s+am)?\s+(?:currently\s+)?(?:take|taking|on|use|using)\b",
                ]
                if _any(own, text):
                    refs.append(drug)
                    break
                # "I take metformin" / "I'm on metformin", but not "can I take metformin"
                for m in re.finditer(
                    rf"\bi(?:'m|\s+am)?\s+(?:currently\s+|also\s+|already\s+)?"
                    rf"(?:take|taking|on|use|using|prescribed)\s+{f}\b",
                    text,
                ):
                    before = text[: m.start()].split()
                    if not before or before[-1] not in _PREFIX_BLOCKERS:
                        refs.append(drug)
                        break
                if drug in refs:
                    break
        return refs

    # ------------------------------------------------------------------ routing

    def route(self, question: str) -> RouteDecision:
        text = question.lower().replace("\u2019", "'")
        mention = detect_drugs(question, self.catalog)
        drugs = mention.supported + [u for u in mention.unsupported if u not in mention.supported]
        section_intents = [i.key for i in detect_section_intents(question, mention)]
        patient_intents = detect_patient_intents(question)
        first_person = bool(_FIRST_PERSON.search(text))
        refs = self._patient_refs(text, drugs, self._surface_forms(mention))
        all_meds = _any(_ALL_MY_MEDS, text)
        new = [d for d in drugs if d not in refs]
        label_topic = bool(set(section_intents) - {"dosage"}) or bool(_LABEL_WORDS.search(text))
        interaction = "interactions" in section_intents or _any(_INTERACTION_CUE, text)

        def decide(route, reason, mode=None):
            return RouteDecision(
                route, reason, mode, drugs, refs, all_meds, new, section_intents, patient_intents
            )

        # Another person (other patient, relative): never answer from this profile.
        if mentions_third_party(question):
            if drugs or label_topic:
                return decide(GENERAL, "about another person; general label information only")
            return decide(PATIENT, "about another person; patient module refuses for privacy")

        # 1. The user refers to their own medication(s).
        if refs or all_meds:
            if new and (interaction or label_topic or _any(_PERSONAL_SAFETY, text)):
                return decide(MIXED, "new drug checked against the patient's medications", INTERACTION)
            if interaction:
                return decide(MIXED, "interactions among the patient's medications", INTERACTION)
            if label_topic:
                return decide(MIXED, "label information about the patient's medications", LABEL_INFO)
            return decide(PATIENT, "question about the patient's own medications")

        # 2. "Is ibuprofen safe for me?" / "Can I take ibuprofen?" (one drug, personal)
        if (
            first_person
            and len(drugs) == 1
            and _any(_PERSONAL_SAFETY, text)
            and not (_DOSE_OR_SCHEDULE & set(patient_intents))
        ):
            return decide(
                MIXED, "personal question about a drug: check against the patient's medications", INTERACTION
            )

        # 3. Dose/schedule of a named drug, in the first person.
        if first_person and drugs and _DOSE_OR_SCHEDULE & set(patient_intents) and not label_topic:
            if _any(_REGIMEN, text) and not _any(_GUIDANCE, text):
                return decide(PATIENT, "asks what the patient is prescribed")
            return decide(
                MIXED,
                "ambiguous dose/schedule question: show prescription and label separately",
                PRESCRIBED_VS_LABEL,
            )

        # 4. Profile questions with no drug named.
        if patient_intents and not drugs and not label_topic and (first_person or _ARABIC.search(text)):
            return decide(PATIENT, "question about the patient's profile")
        if (
            first_person
            and re.search(r"\bmy\s+\w+", text)
            and not drugs
            and not label_topic
            and not _SYMPTOM_POSSESSIVE.search(text)
        ):
            return decide(PATIENT, "asks for a personal detail (the patient module says if it is not stored)")

        # 5. Drug or label questions.
        if not drugs and not mention.classes and label_topic:
            # "What are my warnings?": a label topic about the user's own medicines, no drug named.
            if re.search(r"\bmy\b", text) and not _SYMPTOM_POSSESSIVE.search(text):
                return decide(MIXED, "label topic about the user's own medications", LABEL_INFO)
            if _TOPIC_ONLY.search(text):
                return decide(CLARIFY, "label topic but no medication named")
        if drugs or label_topic or mention.classes:
            return decide(GENERAL, "general medication question")

        # 6. Too vague to answer safely.
        if _VAGUE.search(text) and len(text.split()) <= 6:
            return decide(CLARIFY, "too vague: no drug, topic or profile detail")
        return decide(GENERAL, "no patient signal; the knowledge base decides if it can answer")


_ARABIC = re.compile(r"[\u0600-\u06FF]")


def route_label(route: str | None, status: str | None, mode: str | None = None) -> tuple[str, str]:
    """(kind, label) saying where an answer came from. Shared by the web UI and the CLI.

    kind is one of: general, patient, mixed, safety, privacy, error, info, nomatch.
    """
    if status == "error":
        return "error", "⛔ Something went wrong"
    if status == "safety_refusal":
        return "safety", "⚠️ Safety notice"
    if status == "privacy_refusal":
        return "privacy", "🔒 Privacy protected"
    if route == PATIENT:
        return "patient", "📋 Your patient profile"
    if route == MIXED:
        detail = {
            INTERACTION: "interaction check",
            LABEL_INFO: "your medications",
            PRESCRIBED_VS_LABEL: "prescription vs label",
        }.get(mode, "combined")
        return "mixed", f"🔀 Profile + FDA labels · {detail}"
    if route == CLARIFY:
        return "info", "❓ Needs more detail"
    if route == GENERAL and status in ("not_found", "unsupported_drug"):
        # Nothing was answered from the labels, so don't present it as an FDA-label answer.
        return "nomatch", "🔍 No match found"
    if route == GENERAL:
        return "general", "📚 FDA drug labels"
    return "info", "ℹ️ MediAssist"
