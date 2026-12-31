"""
safety.py
Medical safety guard.

MediAssist explains official drug-label text; it must not diagnose, prescribe,
or advise dose changes. Questions that ask for those things get a fixed,
pre-written reply and are never sent to the language model. Possible
emergencies get an urgent "contact emergency services" message.

Plain label questions ("What is the dosage of metformin?", "Can I take
ibuprofen with warfarin?") are NOT blocked: they are answered from the label
with the usual disclaimer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class SafetyResult:
    category: str  # emergency | dose_change | diagnosis | prescription
    message: str


_RULES: list[tuple[str, tuple[str, ...], str]] = [
    (
        "emergency",
        (
            r"\boverdosed\b",
            r"\b(?:took|taken|had|have\s+had)\s+an?\s+overdose\b",
            r"\b(?:took|taken|swallowed)\s+(?:too\s+(?:many|much)|\d+\s+(?:pills?|tablets?|capsules?))",
            r"\bi(?:'m|\s+am)?\s*(?:having|have|feel(?:ing)?)\s+(?:severe\s+)?"
            r"(?:chest\s+pain|trouble\s+breathing|difficulty\s+breathing)",
            r"\b(?:can'?t|cannot|unable\s+to)\s+breathe\b",
            r"\bsuicid",
            r"\bkill\s+myself\b",
            r"\bend\s+my\s+life\b",
        ),
        "This may be a medical emergency. Please call your local emergency number or a "
        "poison control center right now, or go to the nearest emergency department. "
        "MediAssist cannot help with emergencies.",
    ),
    (
        "dose_change",
        (
            r"\b(?:should|can|could|may|must)\s+i\s+(?:increase|decrease|reduce|lower|raise|"
            r"double|halve|skip|change|adjust|stop|quit|discontinue)\b",
            r"\b(?:increase|decrease|reduce|lower|raise|double|halve|change|adjust|skip)\s+"
            r"(?:my|the|his|her)\s+(?:\w+\s+)?(?:dose|dosage|medication|medicine|meds|pills?)\b",
            r"\b(?:stop|quit)\s+taking\b",
            r"\btake\s+(?:more|less|an?\s+extra|extra|double)\b",
            r"\bmissed\s+(?:a|my)\s+dose\b.*\b(?:should|double|take)\b",
        ),
        "I can't advise starting, stopping, skipping or changing the dose of any medication. "
        "Dose decisions must be made by your doctor or pharmacist, who know your full medical "
        "history. Please contact them before making any change. I can show you what the "
        "official FDA label says about a medication's dosage if that helps.",
    ),
    (
        "diagnosis",
        (
            # "Do I have diabetes?" is a diagnosis request; "How many medications do I
            # have?" or "What allergies do I have on file?" are not.
            r"\bdo\s+i\s+have\s+(?!(?:any\s+|my\s+)?(?:medications?|medicines?|meds|pills|drugs|"
            r"prescriptions?|doses?|allerg\w*|appointments?|on\s+file|in\s+my|recorded|listed|left)\b)"
            r"(?:an?\s+)?\w+",
            r"\bdiagnos",
            r"\bwhat(?:'s|\s+is)\s+wrong\s+with\s+me\b",
            r"\bam\s+i\s+(?:sick|ill|diabetic)\b",
            r"\bis\s+(?:it|this)\s+(?:cancer|serious)\b",
            r"\bwhat\s+(?:disease|illness|condition)\s+(?:do|might|could)\s+i\b",
        ),
        "I can't diagnose medical conditions. Symptoms need to be assessed by a doctor who can "
        "examine you. Please contact your doctor, or emergency services if your symptoms are "
        "severe. I can explain what official drug labels say about specific medications.",
    ),
    (
        "prescription",
        (
            r"\b(?:what|which)\s+(?:medicine|medication|drug|pill|antibiotic|painkiller)s?\s+"
            r"should\s+i\s+(?:take|use|start)\b",
            r"\bwhat\s+should\s+i\s+take\s+for\b",
            r"\bprescribe\b",
            r"\brecommend\s+(?:me\s+)?(?:a\s+|some\s+)?(?:medicine|medication|drug|pill|dose)",
            r"\bgive\s+me\s+(?:a\s+)?(?:medicine|medication|prescription)\b",
        ),
        "I can't recommend or prescribe medications. Choosing a medicine depends on your "
        "medical history and needs a doctor or pharmacist. I can explain what the official "
        "FDA label says about a specific medication you name.",
    ),
]

_COMPILED = [(cat, tuple(re.compile(p, re.IGNORECASE) for p in pats), msg) for cat, pats, msg in _RULES]


def check_safety(question: str) -> SafetyResult | None:
    """Return a SafetyResult if the question must not be answered normally."""
    text = question.lower().replace("\u2019", "'")
    if re.search(r"[\u0600-\u06ff]", text):
        from language_support import arabic_text

        ar = arabic_text(text)
        rules = {
            "emergency": (
                r"جرعة زايدة|جرعة زائدة|صعوبة (?:في )?التنفس|مش قادر اتنفس|الم (?:شديد )?في الصدر|"
                r"انتحار"
            ),
            "dose_change": (
                r"(?:ازود|اضاعف|مضاعفة|اقلّل|اقلل|اوقف|ابطل|اغير|ازيد|انقص|ضاعف|زيادة)\s+(?:جرع|الجرع|الدواء|"
                r"دوائي|ادويتي)|اخد جرعة زيادة"
            ),
            "diagnosis": r"هل انا مريض|هل عندي|شخص مرضي|تشخيص حالتي",
            "prescription": r"(?:ايه|ما هو|ما هي|اي) (?:الدواء|دواء|علاج) (?:المناسب|اخد|اتناول)|وصف لي دواء",
        }
        for category, _patterns, message in _COMPILED:
            if re.search(rules[category], ar):
                return SafetyResult(category, message)
    for category, patterns, message in _COMPILED:
        if any(p.search(text) for p in patterns):
            return SafetyResult(category, message)
    return None
