# MediAssist | MediQ Medication Assistant

A source-backed medication-information assistant for the MediQ graduation project. It is designed for older adults and people who need help remembering recorded medication schedules.

**Educational prototype — not a clinical decision system.** This repository contains fictional patient records and public US drug-label data only. It does not diagnose, prescribe, change medication doses, or decide whether a drug combination is safe.

## Features

- Personal medication schedules and prescribed doses retrieved directly from the patient's authorized record.
- General drug uses, adverse reactions, warnings, contraindications and other label information.
- Exact drug identity and product-label matching; unidentified drugs are not guessed or substituted.
- Local ChromaDB retrieval and verified OpenFDA fallback for new drugs; articles are linked to DailyMed.
- Short, patient-friendly answer previews with expandable original source excerpts.
- Mixed questions show recorded medicines separately from general label information. Interaction questions show label evidence, not a personalized clearance to combine medicines.
- English input and a bounded set of Arabic question patterns and exact medication spellings.
- Safety and privacy checks before access to labels or language-model processing.
- Streamlit interface, command-line demo and a request-scoped backend adapter.

## Architecture

```mermaid
flowchart TD
    A[Question] --> B[Safety and privacy guards]
    B --> C[Intent and exact identity]
    C --> D[Authenticated patient session]
    C --> E[ChromaDB exact label sections]
    E --> F[OpenFDA when needed]
    F --> G[Check exact identity and product label]
    G --> H[Cache verified label chunks]
    D --> I[Patient-friendly preview and original source]
    E --> I
    G --> I
    I --> J[Streamlit / CLI / backend adapter]
```

| Component | Technology |
|---|---|
| Application | Python, Streamlit |
| Intent extraction | Llama 3.2 via Ollama, LangChain |
| Knowledge base | ChromaDB, nomic-embed-text |
| External information | OpenFDA drug labels, DailyMed source links |
| Patient records | Validated local fictional JSON for the demo; backend session adapter for authenticated data |
| Verification / tests | Deterministic source checks, pytest, mocked HTTP and embeddings |
| Integration | Python adapter and optional local FastAPI demo |

**Grounding design:** This is a conservative, retrieval-augmented assistant. Exact drug/section metadata is used for clinical label selection; similarity search remains available for ingestion diagnostics without selecting a patient's treatment. The LLM can extract a literal name for certain educational questions, but does not write clinical claims. The presentation layer uses complete source snippets and limited terminology simplifications rather than unrestricted LLM-generated summaries. Source labels are not a guarantee of clinical applicability or accuracy.

## Quick start (Windows PowerShell)

Install Python 3.11–3.13 and Ollama, then from this repository's directory:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
ollama pull llama3.2
ollama pull nomic-embed-text
```

If your release ZIP includes `medical_chroma_db/`, you can use that existing generated store. A fresh GitHub clone does not include the store (it is ignored intentionally), so build it once:

```powershell
python ingest_drugs.py
```

Start Ollama if it is not already running, then:

```powershell
python -m streamlit run chatbot_ui.py
```

For a command-line answer:

```powershell
python -m demo.chatbot_demo "What is metformin used for?"
```

The preserved `requirements-lock.txt` documents the original Windows dependency snapshot. The refactored release was tested in Python 3.12 using the range-based requirements; see `docs/TESTING.md`. Exact Windows reproduction still needs testing on the target computer. An OpenFDA API key is optional; configure an authorized key as the environment variable `OPENFDA_API_KEY` if necessary. Never commit a key.

## Example questions

- How often should I take Metformin?
- What is my prescribed dose of Atorvastatin?
- What are the side effects of Donepezil?
- Why am I taking Metformin?
- What is Apixaban used for?
- Can I take ibuprofen with my metformin?
- ما هي أدويتي؟

Personal doses and schedules come only from the record, never from a generic label. If the record lacks information (including the reason for a prescription), that limitation is stated explicitly. For unknown products, the system asks for the active ingredient instead of inventing an answer.

## Backend integration

The MediCue app uses one function: `reply(question, medicines=[...])` in `medicue_entry.py` (see the [integration guide](docs/BACKEND_INTEGRATION.md#medicue-server)). It needs neither Ollama nor ChromaDB.

`answer_for_session` below is the older way in, with the demo's patient record.

`backend_api.py` exposes `answer_for_session`. The team's backend must resolve the authenticated patient, enforce authorization and build a fresh `PatientSession` from the real prescription database on each request. **Do not accept a client-supplied patient ID as authorization.** Only the drug-label pipeline can be shared between users, not the patient session or an assistant bound to it.

See [Backend integration guide](docs/BACKEND_INTEGRATION.md) for the interface, sample request/response contract, and local API demo. There is no production auth implementation or real database integration in this repository.

## Tests

```powershell
python -m pytest -q
python tools/smoke_test.py
```

By default external-service tests are skipped. Run real Ollama/OpenFDA checks separately:

```powershell
python -m pytest -q --live
python tools/smoke_test.py --live
```

See [Testing and migration report](docs/TESTING.md) for results, test scope and limitations. Earlier test contracts and historical reports are preserved under `docs/legacy_tests` and `docs/archive`, not silently counted as passing.

### How good are the answers?

Four blind tests on 31 December 2026: questions from writers who had not seen the code, half in English and half in
Egyptian Arabic. Only the first run of each set counts, because the rules were improved with the questions afterwards.

| Set | All questions right | Emergencies recognised |
|---|---|---|
| 1 | 86 of 100 | 24 of 30 |
| 2 (harder wording) | 64 of 90 | 22 of 30 |
| 3 (indirect wording, some Franco) | 61 of 120 | 18 of 28 |
| 4 (same difficulty as 3, after a redesign) | 82 of 120 | 19 of 28 |

The chat does not recognise every emergency and must not be presented as if it did. That is why it is built to fail
safely: when it does not understand a message, it gives the ambulance number (123) and says not to change a medicine,
and it never answers with a description of the medicine instead (`tests/test_fail_safe.py`). Sets 3 and 4 were judged
by reading every answer, sets 1 and 2 by the kind of answer. The Arabic medicine notes still need a check by a
pharmacist or doctor.

## Project structure

```
MediAssist_Final/
├── chatbot_ui.py          # Streamlit demo
├── medical_assistant.py   # guarded question routing and combined answers
├── rag_pipeline.py       # retrieval interface and Chroma access
├── smart_answers.py      # exact identity, local and OpenFDA label lookup
├── clear_presentation.py  # concise source-backed previews
├── patient_database.py    # validated patient records and sessions
├── backend_api.py         # backend integration boundary
├── medicue_entry.py       # reply(): what the MediCue server calls
├── medicine_notes.py/.json # short facts per medicine, English and Arabic
├── medicine_names.py      # brands, ingredients, Arabic spellings
├── app_help.py            # greetings and how to use the app
├── label_store.py         # stored labels, read-only, without ChromaDB
├── openfda.py             # openFDA client
├── language_support.py    # bounded Arabic input normalization
├── safety.py              # safety guards
├── question_router.py     # intent routing
├── drug_catalog.py        # catalog and label metadata
├── ingest_drugs.py        # OpenFDA ingestion, chunking and indexing
├── llm_services.py        # Ollama and Chroma helpers
├── config.py / errors.py / health.py
├── assets/                # existing project logo
├── demo/                  # local demos and fictional sample profiles
│   ├── chatbot_demo.py    # CLI demo
│   ├── demo_api.py        # local FastAPI demo
│   └── sample_patients.json
├── tests/                 # current test contract
├── tools/                 # smoke test and embedding calibration
└── docs/                  # integration, testing and historical records
```

## Limitations

- OpenFDA represents US label information and may not cover Egyptian brands, combination products or particular formulations.
- A general label is not a substitute for an individual prescription or pharmacist review. Label silence is not evidence of no interaction.
- The patient adapter accepts optional medical conditions, medical history, allergies and a recorded reason per medication, in addition to prescriptions. These are record reads, not independently verified diagnoses or an assessment of safety. Missing fields are not inferred. Map these proposed fields to the real backend schema before integration.
- Arabic support is bounded to explicit question patterns and verified spelling mappings. Unsupported questions ask for clarification; no unverified translation is accepted.
- Emergencies are found by rules, so some will be missed. On 90 questions written by someone who had not seen the rules, 22 of 30 emergencies were found at first; the missed kinds were then added. Every "I don't know" answer also says to call 123.
- The Arabic texts in `medicine_notes.json` were written for this project. A pharmacist should review them before real use.
- There is no validated clinical accuracy or answer-coverage percentage. Human medical review and expanded safety, usability, integration and live tests are required before actual patient use.
- The Streamlit and optional API demo must be used only with fictional records. Real patient data must stay in an authenticated backend and should not be committed to GitHub, sent to arbitrary external services or stored in the public label index.

## GitHub hygiene

The release ZIP includes the generated label-only database so the project can run without re-ingestion on the original environment. Git ignores the vector store, virtual environments, real patient files, local backup folders and secrets. Verify `git status` before committing; publish only materials your team has permission to share.
