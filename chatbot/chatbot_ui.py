"""
chatbot_ui.py
MediAssist web interface (Streamlit).

Run (from the project folder):
    streamlit run chatbot_ui.py

The UI only displays things: every answer comes from medical_assistant.MediAssistant,
which routes questions to the FDA drug-label knowledge base (RAG), the patient
database, or both, with the safety and privacy rules applied.
"""

from __future__ import annotations

import base64
import html
import threading
from datetime import datetime

import config
import streamlit as st
from errors import MediAssistError, PatientDataError
from health import list_ollama_models, load_manifest
from patient_database import PatientSession, load_session
from question_router import CLARIFY, GENERAL, MIXED, PATIENT, route_label

# The AI stack (LangChain + ChromaDB, ~15 s to import) is imported lazily in
# get_assistant(), so the dashboard is drawn first and the user is not left
# looking at a blank page while it loads.

APP_TITLE = "MediAssist"
USER_AVATAR = "🧑"

SUGGESTIONS = {
    "💊 Drug information": [
        "What is Metformin used for?",
        "What are the side effects of Ibuprofen?",
        "What are the warnings for Atorvastatin?",
        "What are the contraindications of Aspirin?",
        "What does the drug label say about Amoxicillin interactions?",
    ],
    "📋 My medications": [
        "What medications am I taking?",
        "What is my medication schedule?",
        "What is my prescribed dosage?",
        "How many medications are in my profile?",
    ],
    "🩺 My health record": [
        "What medical conditions do I have?",
        "What is my medical history?",
        "What are my allergies?",
        "Why am I taking Metformin?",
    ],
    "🔀 Combined checks": [
        "Can I take ibuprofen with my metformin?",
        "What are the side effects of my medications?",
        "How often should I take metformin?",
    ],
}

# Spinner text while the assistant works, by route.
LOADING_TEXT = {
    GENERAL: "Searching the FDA drug labels and writing an answer…",
    PATIENT: "Reading your patient profile…",
    MIXED: "Reading your profile, then checking the FDA drug labels…",
    CLARIFY: "Thinking…",
}

st.set_page_config(
    page_title=f"{APP_TITLE} · AI Medication Assistant",
    page_icon=str(config.LOGO_PATH) if config.LOGO_PATH.exists() else "💊",
    layout="wide",
    initial_sidebar_state="expanded",
)

# --------------------------------------------------------------------------- styling

st.markdown(
    """
    <style>
    :root { --ma-blue:#1F77D0; --ma-deep:#0E4E8F; --ma-soft:#EAF4FD; --ma-line:#D6E6F5; --ma-text:#10263F; }
    html, body, [class*="css"] { font-family: "Inter", "Segoe UI", system-ui, -apple-system, sans-serif; }
    .block-container { padding-top: 1.6rem; max-width: 1080px; }
    [data-testid="stSidebar"] { background: linear-gradient(180deg,#F5FAFF 0%,#EAF4FD 100%);
                                border-right: 1px solid var(--ma-line); }
    .stChatMessage p, .stChatMessage li { unicode-bidi: plaintext; }   /* Arabic + English */
    /* Sub-headings inside answers (e.g. "Ibuprofen + Metformin"): compact, no anchor icon */
    .stChatMessage h1, .stChatMessage h2, .stChatMessage h3, .stChatMessage h4 {
        font-size: 1rem !important; color: var(--ma-deep); margin: .9rem 0 .25rem !important;
        padding: .3rem .6rem !important; background: var(--ma-soft); border-radius: 8px; }
    .stChatMessage [data-testid="stHeaderActionElements"] { display: none; }
    .stChatMessage blockquote { border-left: 3px solid var(--ma-blue); background: #F7FBFF;
        margin: .4rem 0; padding: .35rem .8rem; color: #36506B; }

    .ma-hero { display:flex; align-items:center; gap:1rem; padding:1.1rem 1.4rem; border-radius:18px;
               background: linear-gradient(120deg,#FFFFFF 0%,#EAF4FD 55%,#D9ECFC 100%);
               border:1px solid var(--ma-line); margin-bottom:.8rem; }
    .ma-hero img { width:58px; height:58px; border-radius:14px; box-shadow:0 4px 14px rgba(31,119,208,.25); }
    .ma-hero h1 { margin:0; font-size:1.75rem; color:var(--ma-deep); letter-spacing:-.01em; }
    .ma-hero p { margin:.15rem 0 0; color:#47617D; font-size:.95rem; }
    .ma-pill { display:inline-block; margin-left:.4rem; padding:2px 10px; border-radius:999px;
        font-size:.72rem;
               font-weight:600; background:#FFFFFF; color:var(--ma-blue); border:1px solid var(--ma-line);
               vertical-align:middle; }

    .ma-disclaimer { background:#F4F9FE; border:1px solid var(--ma-line);
        border-left:4px solid var(--ma-blue);
                     border-radius:10px; padding:.55rem .9rem; font-size:.84rem; color:#36506B;
        margin-bottom:1rem; }

    .ma-card { background:#FFFFFF; border:1px solid var(--ma-line); border-radius:14px; padding:1rem 1.1rem;
               min-height:150px; box-shadow:0 1px 3px rgba(16,38,63,.04); }
    .ma-card h4 { margin:0 0 .35rem; color:var(--ma-deep); font-size:1rem; }
    .ma-card p { margin:0; color:#4A6380; font-size:.86rem; line-height:1.45; }
    .ma-welcome { margin:.2rem 0 1rem; color:#36506B; }

    .ma-badge { display:inline-block; padding:3px 11px; border-radius:999px; font-size:.74rem;
        font-weight:600;
                margin-bottom:.45rem; border:1px solid transparent; }
    .ma-b-general { background:#EAF4FD; color:#0E4E8F; border-color:#CFE3F7; }
    .ma-b-patient { background:#E9F7F1; color:#126B47; border-color:#C9EBDC; }
    .ma-b-mixed   { background:#F0EDFD; color:#4B3BA8; border-color:#DCD5FA; }
    .ma-b-safety  { background:#FFF4E5; color:#8A4B00; border-color:#FBDDB4; }
    .ma-b-privacy { background:#F3F4F6; color:#374151; border-color:#E2E5EA; }
    .ma-b-error   { background:#FDECEC; color:#9B1C1C; border-color:#F7CFCF; }
    .ma-b-nomatch { background:#F5F7FA; color:#4A5568; border-color:#DDE3EA; }

    .ma-side-brand { display:flex; align-items:center; gap:.6rem; margin-bottom:.4rem; }
    .ma-side-brand img { width:36px; height:36px; border-radius:9px; }
    .ma-side-brand b { font-size:1.15rem; color:var(--ma-deep); }
    .ma-patient { background:#FFFFFF; border:1px solid var(--ma-line); border-radius:14px;
        padding:.8rem .9rem; }
    .ma-patient .name { font-weight:700; font-size:1.05rem; color:var(--ma-text); }
    .ma-patient .meta { color:#5B728C; font-size:.82rem; }
    .ma-sample { display:inline-block; font-size:.66rem; font-weight:700; letter-spacing:.04em;
        padding:1px 8px;
                 border-radius:999px; background:#FFF4E5; color:#8A4B00; border:1px solid #FBDDB4; }
    .ma-med { background:#FFFFFF; border:1px solid var(--ma-line); border-radius:12px; padding:.55rem .75rem;
              margin-top:.45rem; }
    .ma-med .n { font-weight:650; color:var(--ma-text); }
    .ma-med .d { font-size:.8rem; color:#5B728C; }
    .ma-time { display:flex; gap:.6rem; align-items:baseline; font-size:.84rem; padding:.2rem 0; }
    .ma-time b { color:var(--ma-blue); min-width:68px; }
    .ma-status { font-size:.82rem; color:#36506B; padding:.12rem 0; }
    .ma-dot { display:inline-block; width:8px; height:8px; border-radius:50%; margin-right:6px; }
    .ma-ok { background:#22A06B; } .ma-bad { background:#D93025; } .ma-warn { background:#E5A100; }
    .ma-src { font-size:.83rem; padding:.25rem 0; border-bottom:1px dashed var(--ma-line); }
    .ma-src:last-child { border-bottom:none; }
    .ma-footer { text-align:center; color:#7A8EA5; font-size:.78rem; margin-top:1.4rem; }
    </style>
    """,
    unsafe_allow_html=True,
)


def logo_data_uri() -> str:
    if not config.LOGO_PATH.exists():
        return ""
    return "data:image/png;base64," + base64.b64encode(config.LOGO_PATH.read_bytes()).decode()


LOGO = logo_data_uri()
ASSISTANT_AVATAR = str(config.LOGO_PATH) if config.LOGO_PATH.exists() else "💊"

# --------------------------------------------------------------------------- resources


@st.cache_resource(show_spinner=False)
def get_patient_session() -> PatientSession:
    """The sample patient's profile (fast: plain JSON, no AI libraries)."""
    session = load_session()
    if not session.is_sample_data:
        raise PatientDataError(
            "The public demo only supports fictional sample records. Use the authenticated backend "
            "adapter for real patient data."
        )
    return session


@st.cache_resource(show_spinner="Loading the AI components (first start only)…")
def get_assistant():
    """One assistant per app process; models are warmed up in the background."""
    from medical_assistant import MediAssistant  # heavy import, deliberately late

    assistant = MediAssistant(patient_session=get_patient_session())
    threading.Thread(target=assistant.warm_up, name="mediassist-warm-up", daemon=True).start()
    return assistant


@st.cache_data(ttl=30, show_spinner=False)
def ollama_status() -> tuple[str, str]:
    """('ok' | 'warn' | 'bad', message) for the sidebar."""
    try:
        models = list_ollama_models(timeout=2)
    except MediAssistError:
        return "bad", "Ollama is not running"
    missing = [m for m in (config.LLM_MODEL, config.EMBED_MODEL) if m not in models]
    if missing:
        return "warn", f"Missing model: {', '.join(missing)}"
    return "ok", f"Ollama ready · {config.LLM_MODEL}"


@st.cache_data(ttl=60, show_spinner=False)
def knowledge_base_status() -> tuple[str, str]:
    manifest = load_manifest()
    if not manifest:
        return "bad", "Knowledge base not built"
    ok = sum(1 for d in manifest["drugs"].values() if d["status"] == "ok")
    built = manifest.get("generated_at", "")[:10]
    return "ok", f"{ok} drugs · {manifest['total_chunks']} chunks · built {built}"


# --------------------------------------------------------------------------- display helpers


def badge_for(msg: dict) -> tuple[str, str]:
    """(css class, label) describing where an answer came from."""
    kind, label = route_label(msg.get("route"), msg.get("status"), msg.get("mode"))
    return ("privacy" if kind == "info" else kind), label


def response_to_message(resp) -> dict:
    return {
        "role": "assistant",
        "content": resp.answer,
        "preview": getattr(resp, "preview", None),
        "route": resp.route,
        "status": resp.status,
        "mode": resp.mode,
        "fix": resp.fix,
        "sources": [
            {
                "title": s.title,
                "drug": s.drug,
                "section": s.section,
                "url": s.url,
                "label_type": s.label_type,
                "relevance": s.relevance,
            }
            for s in resp.sources
        ],
    }


def render_sources(sources: list[dict]) -> None:
    for s in sources:
        label = "OTC Drug Facts" if s.get("label_type") == "OTC" else "Prescription label"
        st.markdown(f"**[{s['drug'].title()} · {s['section']}]({s['url']})**")
        if s.get("relevance", 0) < 0:
            st.caption(f"{label} · OpenFDA · Exact generic-name lookup")
        else:
            st.caption(f"{label} · OpenFDA drug label · relevance {s.get('relevance', 0):.2f}")


def render_message(msg: dict) -> None:
    is_user = msg["role"] == "user"
    with st.chat_message(msg["role"], avatar=USER_AVATAR if is_user else ASSISTANT_AVATAR):
        if not is_user:
            css, label = badge_for(msg)
            st.markdown(f"<span class='ma-badge ma-b-{css}'>{label}</span>", unsafe_allow_html=True)
        if msg.get("status") == "error":
            st.error(msg["content"], icon="⛔")
            if msg.get("fix"):
                st.caption("How to fix it:")
                st.code(msg["fix"], language="bash")
        else:
            if not is_user and msg.get("preview"):
                st.markdown(msg["preview"])
                with st.expander("Read source details"):
                    st.markdown(msg["content"])
            else:
                st.markdown(msg["content"])
        if msg.get("sources"):
            with st.expander(f"📚 Sources ({len(msg['sources'])})"):
                render_sources(msg["sources"])


def set_pending(question: str) -> None:
    st.session_state.pending = question


def render_suggestions(key_prefix: str) -> None:
    cols = st.columns(len(SUGGESTIONS))
    for col, (group, questions) in zip(cols, SUGGESTIONS.items(), strict=False):
        with col:
            st.markdown(f"**{group}**")
            for i, q in enumerate(questions):
                st.button(
                    q, key=f"{key_prefix}-{group}-{i}", on_click=set_pending, args=(q,), width="stretch"
                )


# --------------------------------------------------------------------------- start-up


def show_startup_error(exc: MediAssistError) -> None:
    st.error(f"MediAssist could not start: {exc.message}", icon="⛔")
    if exc.fix:
        st.code(exc.fix, language="bash")
    st.stop()


try:
    profile = get_patient_session().profile()
except MediAssistError as exc:  # e.g. the patient data file is missing or invalid
    show_startup_error(exc)
if "messages" not in st.session_state:
    st.session_state.messages = []

# --------------------------------------------------------------------------- sidebar

with st.sidebar:
    st.markdown(
        f"<div class='ma-side-brand'><img src='{LOGO}'/><b>{APP_TITLE}</b></div>", unsafe_allow_html=True
    )
    st.caption("AI medication assistant · educational demo")

    st.markdown("#### 👤 Patient profile")
    sample = "<span class='ma-sample'>SAMPLE DATA</span>" if profile["is_sample_data"] else ""
    age = f"{profile['age']} years" if profile["age"] is not None else "age not recorded"
    st.markdown(
        f"<div class='ma-patient'><div class='name'>{html.escape(profile['name'])} {sample}</div>"
        f"<div class='meta'>{age} · ID {html.escape(profile['patient_id'])}</div></div>",
        unsafe_allow_html=True,
    )

    st.markdown("#### 💊 Current medications")
    if not profile["medications"]:
        st.info("No medications recorded.")
    for m in profile["medications"]:
        details = " · ".join(x for x in (m["dose"], m["frequency"]) if x) or "details not recorded"
        st.markdown(
            f"<div class='ma-med'><div class='n'>{html.escape(m['name'])}</div>"
            f"<div class='d'>{html.escape(details)}</div></div>",
            unsafe_allow_html=True,
        )

    slots = sorted(
        (datetime.strptime(t, "%I:%M %p"), t, m["name"], m["dose"] or "")
        for m in profile["medications"]
        for t in m["times"]
    )
    if slots:
        st.markdown("#### 🕒 Daily schedule")
        st.markdown(
            "".join(
                f"<div class='ma-time'><b>{t}</b><span>{html.escape(name)} {html.escape(dose)}</span></div>"
                for _, t, name, dose in slots
            ),
            unsafe_allow_html=True,
        )
    if profile["is_sample_data"]:
        st.caption("Fictional sample profile, not a real patient record.")

    st.divider()
    st.markdown("#### ⚙️ System status")
    for state, text in (ollama_status(), knowledge_base_status()):
        st.markdown(
            f"<div class='ma-status'><span class='ma-dot ma-{state}'></span>{html.escape(text)}</div>",
            unsafe_allow_html=True,
        )

    last_sources = next(
        (
            m["sources"]
            for m in reversed(st.session_state.messages)
            if m["role"] == "assistant" and m.get("sources")
        ),
        [],
    )
    st.markdown("#### 📚 Medical sources")
    if last_sources:
        st.caption("Sources used for the latest answer:")
        st.markdown(
            "".join(
                f"<div class='ma-src'><a href='{html.escape(s['url'])}' target='_blank'>"
                f"{html.escape(s['drug'].title())} · {html.escape(s['section'])}</a></div>"
                for s in last_sources
            ),
            unsafe_allow_html=True,
        )
    else:
        st.caption("Sources appear here after a drug-label answer. Labels come from the OpenFDA API.")

    st.divider()
    if st.button("🗑️ Clear chat", width="stretch", type="secondary", disabled=not st.session_state.messages):
        st.session_state.messages = []
        st.session_state.pop("pending", None)
        st.rerun()
    st.caption(f"⚕️ {config.DISCLAIMER}")

# --------------------------------------------------------------------------- main area

st.markdown(
    f"""
    <div class="ma-hero">
      <img src="{LOGO}" alt="MediAssist logo"/>
      <div>
        <h1>{APP_TITLE} <span class="ma-pill">AI medication assistant</span></h1>
        <p>Answers from official FDA drug labels and your medication profile · runs locally with
           Llama 3.2 on Ollama</p>
      </div>
    </div>
    <div class="ma-disclaimer">⚕️ <b>Educational demo, not medical advice.</b> MediAssist explains drug-label
      information and your recorded medications. It does not diagnose, prescribe, or change doses.
      Always consult your doctor or pharmacist.</div>
    """,
    unsafe_allow_html=True,
)

if not st.session_state.messages:
    first_name = html.escape(profile["name"])
    st.markdown(
        f"<div class='ma-welcome'>👋 <b>Welcome, {first_name}.</b> Ask about any medication in "
        "the knowledge base, or about your own medications and schedule.</div>",
        unsafe_allow_html=True,
    )
    c1, c2, c3 = st.columns(3)
    for col, (title, body) in zip(
        (c1, c2, c3),
        (
            (
                "📚 Drug information",
                "Uses, side effects, warnings, contraindications and interactions, "
                "grounded in FDA labels with sources.",
            ),
            (
                "📋 Your medications",
                "Your medication list, schedule and prescribed doses, straight from "
                "your profile. Nothing is invented.",
            ),
            (
                "🔀 Combined checks",
                "Checks a drug against the medications actually in your profile, using the FDA labels.",
            ),
        ),
        strict=False,
    ):
        col.markdown(f"<div class='ma-card'><h4>{title}</h4><p>{body}</p></div>", unsafe_allow_html=True)
    st.write("")
    st.markdown("##### 💡 Try asking")
    render_suggestions("welcome")
else:
    with st.expander("💡 Suggested questions"):
        render_suggestions("chat")

try:
    assistant = get_assistant()
except MediAssistError as exc:
    show_startup_error(exc)

for message in st.session_state.messages:
    render_message(message)

prompt = st.chat_input("Ask about a medication or your own medications…")
if st.session_state.get("pending"):
    prompt = st.session_state.pop("pending")

if prompt:
    user_msg = {"role": "user", "content": prompt}
    st.session_state.messages.append(user_msg)
    render_message(user_msg)

    route = assistant.router.route(prompt).route
    with st.spinner(LOADING_TEXT.get(route, "Thinking…")):
        try:
            reply = response_to_message(assistant.ask(prompt))
        except Exception as exc:  # last-resort guard: never show a raw traceback
            reply = {
                "role": "assistant",
                "content": f"Unexpected error: {exc}",
                "route": route,
                "status": "error",
                "mode": None,
                "fix": None,
                "sources": [],
            }
    st.session_state.messages.append(reply)
    st.rerun()  # redraw so the sidebar "Medical sources" shows the latest answer

st.markdown(
    "<div class='ma-footer'>MediAssist · educational demonstration · drug data from OpenFDA · "
    "sample patient data</div>",
    unsafe_allow_html=True,
)
