"""
patient_database.py
The patient-specific side of MediAssist.

Design rules
------------
* Separate storage: patient profiles live in demo/sample_patients.json and are
  never written to, or searched through, the FDA drug-label vector database.
* No AI in this path: every patient answer is built by code directly from the
  stored record, so the language model can never invent a medication, dose or
  time. Anything not recorded is reported as "not recorded", never guessed.
* Prescribed vs general: answers are labelled as the patient's prescription as
  recorded in their profile, distinct from general FDA label information.
* Isolation: a PatientSession holds exactly one patient's record. Questions about
  other patients are refused without revealing whether such a patient exists.
* Sample data: the bundled profiles are fictional and are always labelled as such.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import config
from errors import PatientDataError
from medicine_names import plain_name
from safety import check_safety

_TIME = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_ARABIC = re.compile(r"[\u0600-\u06FF]")

# Response statuses
ANSWERED = "answered"
DATA_MISSING = "data_missing"  # the requested detail is not recorded
NOT_IN_PROFILE = "not_in_profile"  # asked about a drug the patient is not prescribed
PRIVACY_REFUSAL = "privacy_refusal"  # asked about another patient
UNSUPPORTED_REQUEST = "unsupported_request"  # patient question we hold no data for
SAFETY_REFUSAL = "safety_refusal"

SOURCE_LABEL = "Patient database (sample profile, not a real patient record)"


# =========================================================================== data model


@dataclass(frozen=True)
class Medication:
    name: str
    dose: str | None = None
    frequency: str | None = None
    times: tuple[str, ...] = ()
    instructions: str | None = None
    reason: str | None = None

    @property
    def key(self) -> str:
        """The name without its strength: "Glucophage 500 mg" is asked about as "Glucophage"."""
        return plain_name(self.name)


@dataclass(frozen=True)
class Patient:
    patient_id: str
    name: str
    age: int | None = None
    medications: tuple[Medication, ...] = ()
    medical_conditions: tuple[str, ...] | None = None
    medical_history: tuple[str, ...] | None = None
    allergies: tuple[str, ...] | None = None


def _optional_str(value, where: str) -> str | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str):
        raise PatientDataError(f"Invalid patient data: {where} must be text.")
    return value.strip()


def _optional_entries(value, where: str) -> tuple[str, ...] | None:
    """Missing differs from an explicitly empty recorded list."""
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > 100:
        raise PatientDataError(f"Invalid patient data: {where} must be a list of up to 100 text entries.")
    entries = []
    for item in value:
        item = _optional_str(item, where)
        if not item or len(item) > 1000:
            raise PatientDataError(f"Invalid patient data: {where} contains an empty or oversized entry.")
        entries.append(item)
    return tuple(entries)


def _parse_medication(raw: dict, where: str) -> Medication:
    if not isinstance(raw, dict):
        raise PatientDataError(f"Invalid patient data: {where} must be an object.")
    name = _optional_str(raw.get("name"), f"{where}.name")
    if not name:
        raise PatientDataError(f"Invalid patient data: {where} has no medication name.")
    times = raw.get("times") or []
    if not isinstance(times, list) or not all(isinstance(t, str) and _TIME.match(t) for t in times):
        raise PatientDataError(f"Invalid patient data: {where}.times must be a list of HH:MM times.")
    return Medication(
        name=name,
        dose=_optional_str(raw.get("dose"), f"{where}.dose"),
        frequency=_optional_str(raw.get("frequency"), f"{where}.frequency"),
        times=tuple(sorted(times)),
        instructions=_optional_str(raw.get("instructions"), f"{where}.instructions"),
        reason=_optional_str(raw.get("reason"), f"{where}.reason"),
    )


def _parse_patient(raw: dict, index: int) -> Patient:
    where = f"patients[{index}]"
    if not isinstance(raw, dict):
        raise PatientDataError(f"Invalid patient data: {where} must be an object.")
    pid = _optional_str(raw.get("patient_id"), f"{where}.patient_id")
    name = _optional_str(raw.get("name"), f"{where}.name")
    if not pid or not name:
        raise PatientDataError(f"Invalid patient data: {where} needs a patient_id and a name.")
    age = raw.get("age")
    if age is not None and (not isinstance(age, int) or isinstance(age, bool) or not 0 <= age <= 130):
        raise PatientDataError(f"Invalid patient data: {where}.age must be a whole number 0-130.")
    meds = raw.get("medications") or []
    if not isinstance(meds, list):
        raise PatientDataError(f"Invalid patient data: {where}.medications must be a list.")
    return Patient(
        pid,
        name,
        age,
        tuple(_parse_medication(m, f"{where}.medications[{i}]") for i, m in enumerate(meds)),
        medical_conditions=_optional_entries(raw.get("medical_conditions"), f"{where}.medical_conditions"),
        medical_history=_optional_entries(raw.get("medical_history"), f"{where}.medical_history"),
        allergies=_optional_entries(raw.get("allergies"), f"{where}.allergies"),
    )


# =========================================================================== database


class PatientDatabase:
    """All stored profiles. Only ever hands out ONE patient's record at a time."""

    def __init__(self, patients: dict[str, Patient], is_sample_data: bool = True):
        self._patients = patients
        self.is_sample_data = is_sample_data

    @classmethod
    def from_dict(cls, data: dict) -> PatientDatabase:
        if not isinstance(data, dict) or not isinstance(data.get("patients"), list):
            raise PatientDataError("Invalid patient data: expected an object with a 'patients' list.")
        patients: dict[str, Patient] = {}
        for i, raw in enumerate(data["patients"]):
            patient = _parse_patient(raw, i)
            if patient.patient_id in patients:
                raise PatientDataError(f"Invalid patient data: duplicate patient_id at patients[{i}].")
            patients[patient.patient_id] = patient
        return cls(patients, is_sample_data=bool(data.get("is_sample_data", False)))

    @classmethod
    def load(cls, path: Path | str = config.PATIENT_DATA_PATH) -> PatientDatabase:
        path = Path(path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise PatientDataError(
                "The patient database file was not found.",
                fix=f"Restore {path.name} in the demo/ folder (see README).",
            ) from exc
        except (OSError, ValueError) as exc:
            raise PatientDataError(
                f"The patient database file could not be read ({exc.__class__.__name__}).",
                fix=f"Check that {path.name} is valid JSON.",
            ) from exc
        return cls.from_dict(data)

    def __len__(self) -> int:
        return len(self._patients)

    def session(self, patient_id: str = config.DEFAULT_PATIENT_ID) -> PatientSession:
        """A session bound to one patient. Other records never leave this class."""
        patient = self._patients.get(patient_id)
        if patient is None:
            # Deliberately does not list which patient IDs exist.
            raise PatientDataError("The requested patient profile was not found.")
        other_names = [p.name.lower() for pid, p in self._patients.items() if pid != patient_id]
        other_ids = [pid.lower() for pid in self._patients if pid != patient_id]

        def mentions_other_patient(question: str) -> bool:
            text = question.lower()
            return any(re.search(rf"(?<![\w]){re.escape(n)}(?![\w])", text) for n in other_names + other_ids)

        return PatientSession(patient, mentions_other_patient, self.is_sample_data)


# =========================================================================== question answering

_EN, _AR = "en", "ar"

# Intent patterns (English + Arabic, as in the original demo).
_INTENTS: dict[str, tuple[str, ...]] = {
    "count": (
        r"\bhow\s+many\s+(?:different\s+)?(?:medications?|medicines?|meds|drugs|pills|prescriptions?)\b",
        r"\bnumber\s+of\s+(?:medications?|medicines?|meds|drugs)\b",
        r"كم\s+دواء",
        r"عدد\s+(?:ال)?أدوي",
    ),
    "schedule": (
        r"\bschedule\b",
        r"\bwhen\s+(?:do|should|must)\s+i\s+take\b",
        r"\bwhat\s+time",
        r"\btimes?\b",
        r"\bhow\s+often\b",
        r"\btiming\b",
        r"\broutine\b",
        r"مواعيد",
        r"ميعاد",
        r"موعد",
        r"جدول",
        r"متى",
    ),
    "dosage": (
        r"\bdos(?:e|es|age|ing)\b",
        r"\bhow\s+much\b",
        r"\bprescribed\b",
        r"\bstrength\b",
        r"\bmg\b",
        r"جرع",
    ),
    "list": (
        r"\b(?:what|which)\s+(?:medications?|medicines?|meds|drugs|pills)\b",
        r"\bmy\s+(?:current\s+)?(?:medications?|medicines?|meds|drugs|pills|prescriptions?)\b",
        r"\bwhat\s+(?:am\s+i|do\s+i)\s+(?:currently\s+)?(?:taking|take|on)\b",
        r"\bmedication\s+(?:list|profile)\b",
        r"\bam\s+i\s+(?:taking|on|prescribed)\b",
        r"دوائي",
        r"أدويتي",
        r"ادويتي",
        r"علاجي",
    ),
    "profile": (
        r"\bmy\s+(?:age|name|details|personal\s+information|info)\b",
        r"\b(?:show|view|see|open|display)\s+(?:me\s+)?my\s+profile\b",
        r"^\s*my\s+profile\W*$",
        r"\bhow\s+old\s+am\s+i\b",
        r"\bwho\s+am\s+i\b",
        r"عمري",
        r"اسمي",
        r"ملفي",
    ),
}
_OTHER_PATIENTS = (
    r"\b(?:other|another|all|every|any)\s+(?:patients?|people|users?|persons?)\b",
    r"\bsomeone\s+else\b",
    r"\beveryone\b",
    r"\b(?:his|her|their)\s+(?:medications?|medicines?|meds|doses?|dosages?|schedule|prescriptions?|profile)\b",
    r"\bpatient\s+(?:id\s+)?p?\d+\b",
    r"مريض\s+آخر",
    r"المرضى",
    # Relatives/friends are not this patient: never answer their questions with this profile.
    r"\bmy\s+(?:mother|mom|mum|father|dad|wife|husband|son|daughter|child|children|kids?|baby|"
    r"brother|sister|friend|parents?|grandmother|grandfather|grandma|grandpa|partner|neighbou?r)\b",
    # The same in Arabic: "أمي" (my mother), "لأبي" (for my father), "أدويته" (his medications).
    r"(?<![\u0621-\u064A\u0671-\u06D3])(?:[وفبل]|لل)?(?:أمي|امي|أمى|والدتي|والدي|أبي|ابي|أبوي|ابوي|زوجتي|زوجي|"
    r"ابني|إبني|ابنتي|بنتي|طفلي|أطفالي|اطفالي|أولادي|اولادي|أخي|اخي|أختي|اختي|صديقي|صديقتي|"
    r"جدي|جدتي|جارتي|جاري)(?![\u0621-\u064A\u0671-\u06D3])",
    r"(?<![\u0621-\u064A\u0671-\u06D3])(?:[وفبل])?(?:أدويته|ادويته|أدويتها|ادويتها|أدويتهم|ادويتهم|دوائه|دوائها|"
    r"جرعته|جرعتها)(?![\u0621-\u064A\u0671-\u06D3])",
)

_TEXT = {
    _EN: {
        "list_head": "**Your current medications** (from your patient profile):",
        "count": "You have **{n}** medication{s} in your profile: {names}.",
        "schedule_head": "**Your medication schedule** (from your patient profile):",
        "dosage_head": "**Your prescribed dosage{s}** (as recorded in your patient profile):",
        "profile": "**Your profile:** {name}, age {age}.",
        "no_meds": "Your profile has no medications recorded.",
        "not_recorded": "not recorded in your profile",
        "time_missing": "{med}: time not recorded in your profile",
        "dose_note": (
            "_This is the dose recorded in your profile, not general drug-label "
            "information. Never change a dose without talking to your doctor or pharmacist._"
        ),
        "not_in_profile": (
            "**{drugs}** {verb} not in your medication profile, so there is no "
            "prescribed {what} on record for {it}."
        ),
        "not_in_profile_short": "**{drugs}** {verb} not in your medication profile.",
        "general_hint": (
            'For general FDA label information, ask for example: "What is the dosage of {drug}?"'
        ),
        "missing": (
            "Your profile does not record {what} for {meds}, so this information is "
            "unavailable. Please check with your doctor or pharmacist."
        ),
        "privacy": (
            "For privacy, I can only share information from your own patient profile. "
            "I can't provide details about any other patient."
        ),
        "unsupported": (
            "Your patient profile doesn't contain that information, so I can't answer it. "
            "I can tell you about your medication list, schedule, prescribed dosages, the "
            "number of medications in your profile, and your name and age."
        ),
        "profile_no_age": "**Your profile:** {name}, age not recorded.",
    },
    _AR: {
        "list_head": "**أدويتك الحالية** (من ملفك الطبي):",
        "count": "لديك **{n}** من الأدوية في ملفك: {names}.",
        "schedule_head": "**جدول مواعيد أدويتك** (من ملفك الطبي):",
        "dosage_head": "**الجرعات الموصوفة لك** (كما هي مسجلة في ملفك الطبي):",
        "profile": "**ملفك:** {name}، العمر {age}.",
        "no_meds": "لا توجد أدوية مسجلة في ملفك.",
        "not_recorded": "غير مسجل في ملفك",
        "time_missing": "{med}: الموعد غير مسجل في ملفك",
        "dose_note": (
            "_هذه هي الجرعة المسجلة في ملفك، وليست معلومات عامة من نشرة الدواء. "
            "لا تغيّر أي جرعة دون استشارة طبيبك أو الصيدلي._"
        ),
        "not_in_profile": "**{drugs}** غير موجود في ملف أدويتك، لذلك لا توجد {what} موصوفة مسجلة.",
        "not_in_profile_short": "**{drugs}** غير موجود في ملف أدويتك.",
        "general_hint": 'للحصول على معلومات عامة من نشرة الدواء، اسأل مثلاً: "What is the dosage of {drug}?"',
        "missing": (
            "ملفك لا يسجل {what} لـ {meds}، لذلك هذه المعلومة غير متوفرة. يرجى مراجعة طبيبك أو الصيدلي."
        ),
        "privacy": (
            "حفاظاً على الخصوصية، يمكنني فقط مشاركة المعلومات من ملفك الطبي. لا يمكنني تقديم تفاصيل عن أي "
            "مريض آخر."
        ),
        "unsupported": (
            "ملفك الطبي لا يحتوي على هذه المعلومة. يمكنني إخبارك بقائمة أدويتك، ومواعيدها، "
            "والجرعات الموصوفة، وعدد الأدوية في ملفك، واسمك وعمرك."
        ),
        "profile_no_age": "**ملفك:** {name}، العمر غير مسجل.",
    },
}
_WHAT = {
    _EN: {"dosage": "dose", "schedule": "schedule", "list": "medication", "count": "medication"},
    _AR: {"dosage": "جرعة", "schedule": "مواعيد", "list": "أدوية", "count": "أدوية"},
}


@dataclass
class PatientResponse:
    answer: str
    status: str
    intents: list[str] = field(default_factory=list)
    medications: list[str] = field(default_factory=list)  # profile medications the answer covers
    source: str = SOURCE_LABEL


def format_time(hhmm: str) -> str:
    """'20:00' -> '8:00 PM'."""
    hour, minute = (int(x) for x in hhmm.split(":"))
    suffix = "AM" if hour < 12 else "PM"
    return f"{hour % 12 or 12}:{minute:02d} {suffix}"


def _ingredient(m: Medication) -> str:
    return config.DRUG_ALIASES.get(m.key, m.key)


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _word_in(term: str, text: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", text) is not None


# Exact profile reads; never interpret a personal treatment/safety question as a record lookup.
_RECORD_TOPICS = {
    "medical_conditions": (
        (
            r"(?:what (?:are|is) my|list my|show (?:me )?my|tell me (?:about )?my|my) (?:medical |health "
            r")?conditions?"
        ),
        r"what (?:medical |health )?(?:conditions|diseases) do i have",
        r"what diagnoses are recorded in my profile",
        r"(?:ما هي |ما |اعرض )?(?:حالتي الصحية|أمراضي|امراضي|الحالات الصحية المسجلة لدي)",
    ),
    "medical_history": (
        r"(?:what is my|list my|show (?:me )?my|tell me (?:about )?my|my) medical history",
        r"(?:ما هو |ما |اعرض )?(?:تاريخي المرضي|تاريخي الطبي)",
    ),
    "allergies": (
        (
            r"(?:what (?:are|is) my|list my|show (?:me )?my|tell me (?:about )?my|my) (?:recorded |drug |"
            r"medication )?allergies"
        ),
        r"(?:do i have any|what are my recorded) allergies",
        r"what am i allergic to",
        r"(?:ما هي |ما |اعرض )?(?:حساسيتي|الحساسية المسجلة لدي|أنواع الحساسية لدي|انواع الحساسية لدي)",
        r"هل لدي أي حساسية",
    ),
}


def record_topic(question: str) -> str | None:
    text = " ".join(question.lower().strip().rstrip("?.!؟").split())
    return next(
        (
            topic
            for topic, patterns in _RECORD_TOPICS.items()
            if any(re.fullmatch(pattern, text) for pattern in patterns)
        ),
        None,
    )


_PILLS_LEFT = re.compile(
    r"\bhow\s+many\b.*\b(?:pills?|tablets?|capsules?|doses?)\b.*\b(?:left|remain\w*|in\s+(?:my|the)\s+bottle)\b|"
    r"(?:كم|كام)\s+(?:حب|قرص|برشام).*(?:باقي|فاضل|متبقي)"
)


def detect_patient_intents(question: str) -> list[str]:
    """Patient-profile intents in a question: list, count, schedule, dosage, profile."""
    text = question.lower().replace("\u2019", "'")
    topic = record_topic(question)
    if topic:
        return [topic]
    found = [name for name, pats in _INTENTS.items() if any(re.search(p, text) for p in pats)]
    # "How many pills are left?" is about stock, which the profile does not hold: never answer it
    # with the number of medicines.
    if _PILLS_LEFT.search(text):
        found = [i for i in found if i not in ("count", "list")]
    # Avoid repeating information: count already names the medications, and the
    # schedule already shows each dose and time.
    if "count" in found:
        found = [i for i in found if i != "list"]
    if "schedule" in found:
        found = [i for i in found if i not in ("list", "dosage")]
    if "dosage" in found:
        found = [i for i in found if i != "list"]
    return found


def mentions_third_party(question: str) -> bool:
    """True if the question is about another person (other patients, relatives...)."""
    text = question.lower().replace("\u2019", "'")
    return any(re.search(p, text) for p in _OTHER_PATIENTS)


class PatientSession:
    """Answers questions about ONE patient, deterministically, from their record."""

    def __init__(
        self, patient: Patient, mentions_other_patient: Callable[[str], bool], is_sample_data: bool = True
    ):
        self.patient = patient
        self._mentions_other_patient = mentions_other_patient
        self.is_sample_data = is_sample_data

    # ------------------------------------------------------------------ display helpers

    def profile(self) -> dict:
        """The current patient's own data, for the UI sidebar."""
        p = self.patient
        return {
            "patient_id": p.patient_id,
            "name": p.name,
            "age": p.age,
            "is_sample_data": self.is_sample_data,
            "medical_conditions": None if p.medical_conditions is None else list(p.medical_conditions),
            "medical_history": None if p.medical_history is None else list(p.medical_history),
            "allergies": None if p.allergies is None else list(p.allergies),
            "medications": [
                {
                    "name": m.name,
                    "dose": m.dose,
                    "frequency": m.frequency,
                    "times": [format_time(t) for t in m.times],
                    "instructions": m.instructions,
                    "reason": m.reason,
                }
                for m in p.medications
            ],
        }

    @property
    def medication_count(self) -> int:
        return len(self.patient.medications)

    # ------------------------------------------------------------------ answering

    def answer(self, question: str) -> PatientResponse:
        q = (question or "").strip()
        lang = _AR if _ARABIC.search(q) else _EN
        t = _TEXT[lang]
        text = q.lower().replace("\u2019", "'")

        safety = check_safety(q)
        if safety:
            return PatientResponse(safety.message, SAFETY_REFUSAL)
        if self._mentions_other_patient(q) or mentions_third_party(q):
            return PatientResponse(t["privacy"], PRIVACY_REFUSAL)

        topic = record_topic(q)
        if topic:
            return self._record_answer(topic, lang)

        intents = detect_patient_intents(text)
        mentioned, foreign = self._mentioned_drugs(text)

        # A drug named in the question that the patient is not prescribed.
        if foreign and not mentioned:
            what_key = next((i for i in intents if i in ("dosage", "schedule")), "list")
            names = [f.title() for f in foreign]
            if what_key == "list":
                msg = t["not_in_profile_short"].format(
                    drugs=_join(names), verb="is" if len(names) == 1 else "are"
                )
            else:
                msg = t["not_in_profile"].format(
                    drugs=_join(names),
                    verb="is" if len(names) == 1 else "are",
                    what=_WHAT[lang][what_key],
                    it="it" if len(names) == 1 else "them",
                )
            if what_key == "dosage":
                msg += "\n\n" + t["general_hint"].format(drug=foreign[0])
            return PatientResponse(msg, NOT_IN_PROFILE, intents)

        if not intents:
            if mentioned:  # "Am I taking metformin?" / "metformin?" -> show that medication
                intents = ["dosage"]
            else:
                return PatientResponse(t["unsupported"], UNSUPPORTED_REQUEST)

        meds = [m for m in self.patient.medications if {m.key, _ingredient(m)} & set(mentioned)]
        meds = meds or list(self.patient.medications)

        # "Am I taking metformin?" -> a direct yes, with the recorded details.
        if mentioned and intents == ["list"] and re.search(r"\bam\s+i\s+(?:taking|on|prescribed)\b", text):
            details = "; ".join(
                f"**{m.name}**: " + (", ".join(x for x in (m.dose, m.frequency) if x) or t["not_recorded"])
                for m in meds
            )
            yes = (
                "نعم، هذا الدواء موجود في ملفك الطبي:"
                if lang == _AR
                else "Yes, this is in your medication profile:"
            )
            return PatientResponse(f"{yes} {details}", ANSWERED, intents, [m.name for m in meds])
        parts, statuses = [], []
        for intent in intents:
            part, status = getattr(self, f"_answer_{intent}")(meds, lang)
            parts.append(part)
            statuses.append(status)

        status = ANSWERED if ANSWERED in statuses else DATA_MISSING
        if any(i in intents for i in ("dosage", "schedule")) and status == ANSWERED:
            parts.append(t["dose_note"])
        return PatientResponse("\n\n".join(parts), status, intents, [m.name for m in meds])

    def _record_answer(self, topic: str, lang: str) -> PatientResponse:
        from smart_answers import _escape

        headings = {
            "medical_conditions": ("Recorded medical conditions", "الحالات الصحية المسجلة"),
            "medical_history": ("Recorded medical history", "التاريخ المرضي المسجل"),
            "allergies": ("Recorded allergies", "الحساسية المسجلة"),
        }
        title = headings[topic][lang == _AR]
        entries = getattr(self.patient, topic)
        if entries is None:
            body = (
                "This information is not recorded in your profile."
                if lang == _EN
                else "هذه المعلومات غير مسجلة في ملفك."
            )
            status = DATA_MISSING
        elif not entries:
            body = (
                "No entries are listed in your profile. This does not confirm that none exist."
                if lang == _EN
                else "لا توجد بيانات مدرجة في ملفك. هذا لا يؤكد عدم وجودها."
            )
            status = DATA_MISSING
        else:
            body = "\n".join("- " + _escape(" ".join(entry.split())) for entry in entries)
            status = ANSWERED
        note = (
            (
                "These are recorded details, which may be patient-reported and are not independently "
                "verified diagnoses."
            )
            if lang == _EN
            else "هذه بيانات مسجلة، قد يكون المريض قد أبلغ عنها، وليست تشخيصات مؤكدة من الشات بوت."
        )
        prefix = (
            ("Demo record (fictional) — " if lang == _EN else "ملف تجريبي وهمي — ")
            if self.is_sample_data
            else ""
        )
        return PatientResponse(
            f"**{prefix}{title}**\n\n{body}\n\n_{note}_",
            status,
            [topic],
            source=SOURCE_LABEL if self.is_sample_data else "Patient profile",
        )

    # ------------------------------------------------------------------ intent detection

    def names_another_patient(self, question: str) -> bool:
        """True if the question names another stored patient (by name or ID).
        Returns only yes/no: never which patient, or whether their record exists."""
        return self._mentions_other_patient(question)

    def privacy_message(self, question: str) -> str:
        return _TEXT[_AR if _ARABIC.search(question) else _EN]["privacy"]

    def find_medication(self, name: str) -> Medication | None:
        """The patient's recorded medication matching a drug name (or brand alias)."""
        key = config.DRUG_ALIASES.get(name.lower(), name.lower())
        return next((m for m in self.patient.medications if key in (m.key, _ingredient(m))), None)

    def _mentioned_drugs(self, text: str) -> tuple[list[str], list[str]]:
        """(profile medications named in the question, other drugs named in it)."""
        profile = {m.key for m in self.patient.medications}
        profile |= {_ingredient(m) for m in self.patient.medications}
        aliases = {a: g for a, g in config.DRUG_ALIASES.items()}
        mentioned, foreign = [], []
        known = set(config.DRUGS) | set(config.UNSUPPORTED_DRUG_LEXICON) | profile
        for term in sorted(known | set(aliases), key=len, reverse=True):
            if not _word_in(term, text):
                continue
            canonical = aliases.get(term, term)
            target = mentioned if canonical in profile else foreign
            if canonical not in mentioned and canonical not in foreign:
                target.append(canonical)
            text = re.sub(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", " ", text)
        return mentioned, foreign

    # ------------------------------------------------------------------ answer builders
    # Each returns (markdown, status). All values come straight from the record.

    def _no_meds(self, lang):
        return _TEXT[lang]["no_meds"], DATA_MISSING

    def _answer_list(self, meds, lang):
        if not meds:
            return self._no_meds(lang)
        t = _TEXT[lang]
        lines = [t["list_head"]]
        for m in meds:
            details = ", ".join(x for x in (m.dose, m.frequency) if x) or t["not_recorded"]
            lines.append(f"- **{m.name}**: {details}")
        return "\n".join(lines), ANSWERED

    def _answer_count(self, meds, lang):
        all_meds = self.patient.medications
        if not all_meds:
            return self._no_meds(lang)
        names = _join([m.name for m in all_meds])
        n = len(all_meds)
        return _TEXT[lang]["count"].format(n=n, s="" if n == 1 else "s", names=names), ANSWERED

    def _answer_schedule(self, meds, lang):
        if not meds:
            return self._no_meds(lang)
        t = _TEXT[lang]
        slots = sorted(((time, m) for m in meds for time in m.times), key=lambda slot: slot[0])
        untimed = [m for m in meds if not m.times]
        if not slots:
            return t["missing"].format(
                what=_WHAT[lang]["schedule"], meds=_join([m.name for m in meds])
            ), DATA_MISSING
        lines = [t["schedule_head"]]
        for time, m in slots:
            extra = " · ".join(x for x in (m.dose or t["not_recorded"], m.instructions) if x)
            lines.append(f"- **{format_time(time)}**: {m.name} ({extra})")
        lines += [f"- {t['time_missing'].format(med=m.name)}" for m in untimed]
        return "\n".join(lines), ANSWERED

    def _answer_dosage(self, meds, lang):
        if not meds:
            return self._no_meds(lang)
        t = _TEXT[lang]
        with_dose = [m for m in meds if m.dose]
        if not with_dose:
            return t["missing"].format(
                what=_WHAT[lang]["dosage"], meds=_join([m.name for m in meds])
            ), DATA_MISSING
        lines = [t["dosage_head"].format(s="" if len(meds) == 1 else "s")]
        for m in meds:
            if m.dose:
                freq = f", {m.frequency}" if m.frequency else ""
                lines.append(f"- **{m.name}**: {m.dose}{freq}")
            else:
                lines.append(f"- **{m.name}**: dose {t['not_recorded']}")
        return "\n".join(lines), ANSWERED

    def _answer_profile(self, meds, lang):
        t = _TEXT[lang]
        if self.patient.age is None:
            return t["profile_no_age"].format(name=self.patient.name), ANSWERED
        return t["profile"].format(name=self.patient.name, age=self.patient.age), ANSWERED


def load_session(
    patient_id: str = config.DEFAULT_PATIENT_ID, path: Path | str = config.PATIENT_DATA_PATH
) -> PatientSession:
    """Convenience: load the database and open the session for one patient."""
    return PatientDatabase.load(path).session(patient_id)
