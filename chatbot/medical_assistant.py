"""One guarded entry point for CLI, Streamlit and backend integration."""

from __future__ import annotations

import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

import patient_database as pdb
import rag_pipeline as rp
from clear_presentation import split_sentences
from errors import InvalidQuestionError, MediAssistError
from language_support import canonical_arabic
from patient_database import PatientSession, load_session
from question_router import (
    CLARIFY,
    GENERAL,
    INTERACTION,
    LABEL_INFO,
    MIXED,
    PATIENT,
    PRESCRIBED_VS_LABEL,
    QuestionRouter,
    RouteDecision,
    route_label,
)
from safety import check_safety
from smart_answers import GENERAL as GENERAL_PATTERNS
from smart_answers import _escape, normalize, parse, profile_answer, valid_generic

__all__ = ["MediAssistant", "AssistantResponse", "route_label", "ERROR"]
ERROR = "error"
CLARIFY_TEXT = "Please tell me the exact medication name and what you want to know."
MAX_KB_LOOKUPS = 6
LABEL_QUESTION = {
    "side_effects": "What are the side effects of {}?",
    "warnings": "What are the warnings for {}?",
    "contraindications": "What are the contraindications of {}?",
    "indications": "What is {} used for?",
    "interactions": "What are the drug interactions of {}?",
    "dosage": "What is the label dosage of {}?",
}
ARABIC = re.compile(r"[\u0600-\u06ff]")


@dataclass
class AssistantResponse:
    answer: str
    route: str
    status: str
    mode: str | None = None
    sources: list[rp.Source] = field(default_factory=list)
    used_patient_db: bool = False
    used_knowledge_base: bool = False
    steps: list[str] = field(default_factory=list)  # what was consulted, in order
    fix: str | None = None  # for errors: how to fix them
    decision: RouteDecision | None = None
    preview: str | None = None


def _literal(name, question):
    return (
        re.search(r"(?<![a-z0-9-])" + re.escape(name.lower()) + r"(?![a-z0-9-])", question.lower())
        is not None
    )


def _pair(question):
    q = normalize(question)
    patterns = (
        r"(?:can|could|may) i take (.+?) (?:with|and) (?:my )?(.+)",
        r"(?:does|do) (.+?) interact with (?:my )?(.+)",
        r"(?:what are the |what about )?(?:drug )?interactions between (.+?) and (.+)",
        r"what do the drug labels say about interactions between (.+?) and (.+)",
    )
    for pattern in patterns:
        m = re.fullmatch(pattern, q)
        if m:
            a, b = (x.removeprefix("my ").strip() for x in m.groups())
            if valid_generic(a) and valid_generic(b) and a != b:
                return [a, b]
    return []


class MediAssistant:
    def __init__(
        self,
        patient_session: PatientSession | None = None,
        rag: rp.RAGPipeline | None = None,
        router: QuestionRouter | None = None,
        rag_factory: Callable[[], rp.RAGPipeline] = rp.RAGPipeline,
    ):
        self.patient = patient_session if patient_session is not None else load_session()
        self._rag = rag
        self._rag_lock = threading.Lock()
        self._rag_factory = rag_factory
        self.router = router or QuestionRouter(rag.catalog if rag is not None else None)

    @property
    def rag(self):
        with self._rag_lock:
            if self._rag is None:
                # Exact stored label lookup does not require a model call. The
                # embedding and intent model remain available when running.
                self._rag = self._rag_factory()
                self.router = QuestionRouter(self._rag.catalog)
        return self._rag

    def warm_up(self):
        try:
            rag = self.rag
            rag.store.embeddings.embed_query("warm up")
            rag.llm.invoke("Reply with the single word: ready")
            return True
        except Exception:
            return False

    def _patient(self, q):
        r = self.patient.answer(q)
        return AssistantResponse(r.answer, PATIENT, r.status, used_patient_db=True, steps=["patient_db"])

    def _general(self, q):
        r = self.rag.answer(q, allow_dynamic=True)
        return AssistantResponse(
            r.answer,
            GENERAL,
            r.status,
            sources=r.sources,
            used_knowledge_base=True,
            steps=["knowledge_base"],
            preview=r.preview,
        )

    def ask(self, question):
        try:
            q = rp.validate_question(question)
        except InvalidQuestionError as exc:
            return AssistantResponse(exc.message, "invalid", ERROR)
        safety = check_safety(q)
        if safety:
            return AssistantResponse(safety.message, "safety", rp.SAFETY_REFUSAL)
        # Check privacy before ANY routing, source access or model call.
        if self.patient.names_another_patient(q) or pdb.mentions_third_party(q):
            return AssistantResponse(
                self.patient.privacy_message(q),
                PATIENT,
                pdb.PRIVACY_REFUSAL,
                used_patient_db=True,
                steps=["privacy_check"],
            )
        try:
            if pdb.record_topic(q):
                return self._patient(q)
            if ARABIC.search(q):
                translated = canonical_arabic(q)
                if translated is None:
                    return AssistantResponse(
                        "من فضلك اكتب اسم الدواء بالإنجليزية وسؤالك بشكل واضح. لا يمكنني تخمين اسم الدواء.",
                        CLARIFY,
                        "clarify",
                    )
                q = translated
                safety = check_safety(q)
                if safety:
                    return AssistantResponse(safety.message, "safety", rp.SAFETY_REFUSAL)
            contextual = profile_answer(self, q)
            if contextual is not None:
                return contextual
            # Route by intent, but never use typo correction or brand aliases
            # from the legacy router as a clinical identity decision.
            d = self.router.route(q)
            pair = _pair(q)
            if d.route == MIXED or pair:
                return self._mixed(q, d, pair)
            if d.route == PATIENT:
                # Profile-wide queries may use the deterministic database.
                # A named medication must have a literal, unique match.
                mentioned = [m for m in self.patient.patient.medications if _literal(m.key, q)]
                if d.drugs and not mentioned:
                    return AssistantResponse(
                        "That exact medication is not recorded in your profile. Please check its name.",
                        PATIENT,
                        pdb.NOT_IN_PROFILE,
                        used_patient_db=True,
                        steps=["patient_db"],
                    )
                if d.drugs and any(not _literal(n, q) for n in d.drugs):
                    return AssistantResponse(CLARIFY_TEXT, CLARIFY, "clarify")
                # Do not show the entire profile for an unknown named request.
                if (
                    not d.drugs
                    and not d.all_patient_meds
                    and not any(k in d.patient_intents for k in ("profile", "count"))
                ):
                    return AssistantResponse(CLARIFY_TEXT, CLARIFY, "clarify")
                return self._patient(q)
            if parse(q, GENERAL_PATTERNS) or d.route == GENERAL:
                return self._general(q)
            return AssistantResponse(CLARIFY_TEXT, CLARIFY, "clarify")
        except MediAssistError as exc:
            return AssistantResponse(exc.message, GENERAL, ERROR, fix=exc.fix)

    def _mixed(self, q, d, pair):
        """Show source material, not a decision on whether to combine products."""
        personal = d.route == MIXED
        interaction = bool(pair) or d.mode == INTERACTION
        mode = INTERACTION if interaction else LABEL_INFO
        names = [n for n in d.drugs if valid_generic(n) and _literal(n, q)]
        # Never silently substitute a fuzzy match from the router.
        if any(not _literal(n, q) for n in d.drugs) and not pair:
            return AssistantResponse(
                "Please confirm the exact medication name before I look up its label.", CLARIFY, "clarify"
            )
        recorded = {m.key: m for m in self.patient.patient.medications}
        own = [n for n in d.patient_refs if _literal(n, q)]
        if d.mode == PRESCRIBED_VS_LABEL:
            # Directly named prescription questions are handled by profile_answer.
            # No generic dose may be offered as a personal prescription.
            return AssistantResponse(
                (
                    "Please ask for your recorded dose or schedule using the exact name, e.g. 'What is my "
                    "prescribed dose of metformin?'."
                ),
                PATIENT,
                pdb.DATA_MISSING,
                used_patient_db=True,
                steps=["patient_db"],
            )
        targets = list(dict.fromkeys(pair + names))
        notes = []
        if personal:
            for n in own:
                if n not in recorded:
                    notes.append(
                        f"**{_escape(n.title())}** is not in your medication profile. I will not assume "
                        f"it was prescribed."
                    )
            if d.all_patient_meds or interaction or not targets:
                targets = list(dict.fromkeys(targets + list(recorded)))
            if not recorded:
                notes.append("Your profile has no medications recorded.")
        if not targets:
            return AssistantResponse(CLARIFY_TEXT, CLARIFY, "clarify")
        if len(targets) > MAX_KB_LOOKUPS:
            return AssistantResponse(
                "Please ask about up to six named medications at a time.", CLARIFY, "clarify"
            )
        if interaction:
            caution = (
                "I cannot decide whether these medications are safe to combine. These are general label "
                "sections; missing information does not mean there is no interaction. Ask a pharmacist to "
                "review the exact products."
            )
        else:
            caution = "This is general label information, not a personal medical assessment."
        header = []
        if personal:
            header = [
                "**From your "
                + ("demo profile (fictional)" if self.patient.is_sample_data else "recorded profile")
                + "**",
                "Recorded medications: "
                + (", ".join(_escape(m.name) for m in recorded.values()) or "None recorded"),
            ]
        blocks = header + notes + [caution]
        previews = blocks.copy()
        sources = []
        steps = ["patient_db"] if personal else []
        answered = False
        intents = (
            ["interactions"]
            if interaction
            else [k for k in d.section_intents if k in LABEL_QUESTION and k != "dosage"]
        )
        if not intents:
            intents = ["indications"]
        # Multiple topics would obscure the answer and defeat lookup cap.
        if len(targets) * len(intents) > MAX_KB_LOOKUPS:
            return AssistantResponse(
                "Please ask about one type of medication information at a time.", CLARIFY, "clarify"
            )
        for name in targets:
            for topic in intents:
                query = LABEL_QUESTION[topic].format(name)
                try:
                    r = self.rag.answer(query, restrict_to=[name], allow_dynamic=True)
                except MediAssistError:
                    blocks.append(f"**{_escape(name.title())}:** Source currently unavailable.")
                    previews.append(f"**{_escape(name.title())}:** Source unavailable.")
                    continue
                steps.append("knowledge_base:" + name)
                sources.extend(s for s in r.sources if s not in sources)
                answered |= r.status == rp.ANSWERED
                blocks.append(r.answer)
                if interaction:
                    # A direct name occurrence is not sufficient for concluding
                    # that two medicines interact. Show each label, no yes/no.
                    # A literal complete source sentence that names another drug
                    # is useful evidence but never proves safety or causality.
                    matches = []
                    if r.status == rp.ANSWERED:
                        for sentence in split_sentences(r.answer):
                            if (
                                any(other != name and _literal(other, sentence) for other in targets)
                                and len(sentence) <= 650
                                and "Requested:" not in sentence
                            ):
                                matches.append(sentence)
                        matches = list(dict.fromkeys(matches))[:2]
                    if matches:
                        previews.append(
                            f"**{_escape(name.title())} — selected label text:**\n\n" + "\n\n".join(matches)
                        )
                    elif r.status == rp.ANSWERED:
                        previews.append(
                            f"**{_escape(name.title())}:** No direct named mention located in the "
                            f"displayed section. This does not rule out an interaction."
                        )
                    else:
                        previews.append(
                            f"**{_escape(name.title())}:** "
                            + (
                                "See the linked product label for more information."
                                if r.sources
                                else "No matching interaction section verified."
                            )
                        )
                else:
                    previews.append(r.preview or r.answer)
        return AssistantResponse(
            "\n\n".join(blocks),
            MIXED if personal else GENERAL,
            rp.ANSWERED if answered else rp.NOT_FOUND,
            mode=mode if personal else None,
            sources=sources,
            used_patient_db=personal,
            used_knowledge_base=bool(steps and any(x.startswith("knowledge_base") for x in steps)),
            steps=steps,
            decision=d,
            preview="\n\n".join(previews),
        )
