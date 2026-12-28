# MediAssist – AI Medication Assistant

MediAssist is an **educational demo** of an AI medical chatbot. It answers two kinds of questions:

- **General drug questions** ("What are the side effects of ibuprofen?"), answered from official
  FDA drug labels with Retrieval-Augmented Generation (RAG), with the label sections it used shown
  as sources.
- **Questions about the sample patient's own medications** ("What is my medication schedule?"),
  answered directly from a separate patient database, never by the AI model.

It also handles **mixed questions** that need both ("Can I take ibuprofen with my metformin?"):
it reads the patient's real medication list first, then checks the FDA labels.

> ⚠️ **Medical disclaimer.** MediAssist is a student project for learning purposes only. It is not
> a medical device and does not give medical advice. It does not diagnose, prescribe, or recommend
> dose changes. Its answers come from public FDA label text and a **fictional sample patient**,
> and the AI model can still word things imperfectly. Always consult a doctor or pharmacist.

Everything runs locally: the AI models run on your own computer through Ollama. The internet is
only needed once, to download the drug labels from OpenFDA.

---

## Contents

1. [Technologies](#1-technologies)
2. [How it works](#2-how-it-works)
3. [Installation](#3-installation)
4. [Running MediAssist](#4-running-mediassist)
5. [Using the chatbot](#5-using-the-chatbot)
6. [Example questions](#6-example-questions)
7. [Running the tests](#7-running-the-tests)
8. [Configuration](#8-configuration)
9. [Common errors and solutions](#9-common-errors-and-solutions)
10. [Known limitations](#10-known-limitations)
11. [Project structure](#11-project-structure)

---

## 1. Technologies

| Technology | Role |
|---|---|
| **Python 3.13** (tested version) | Main language |
| **Streamlit** | Web interface (`chatbot_ui.py`) |
| **Ollama** | Runs the AI models locally |
| **Llama 3.2** (`llama3.2`, 3B) | Writes answers from the retrieved label text |
| **nomic-embed-text** | Turns questions and label text into embeddings |
| **LangChain** | Connects embeddings, vector store, prompt and model |
| **ChromaDB** | Vector database of FDA label chunks (`medical_chroma_db/`) |
| **OpenFDA API** | Source of the official drug label text |

---

## 2. How it works

```
                        ┌──────────────────────┐
  question ──► safety ──► privacy check ──► question router
               guard     (other patients)        │
                                   ┌─────────────┼──────────────┐
                                   ▼             ▼              ▼
                               GENERAL         MIXED         PATIENT
                                   │      profile first,        │
                                   │      then FDA labels       │
                                   ▼             ▼              ▼
                       RAG over FDA labels ◄─────┘     patient database
                       (ChromaDB + llama3.2)            (data/*.json, no AI)
```

**Safety guard** (`safety.py`). Requests for a diagnosis, a prescription, a dose change, or
emergencies are answered with a fixed message pointing to a doctor, pharmacist or emergency
services. The AI model is never called for these.

**Question router** (`question_router.py`). A rule-based classifier that combines several signals:
first-person and possessive wording ("my", "am I taking", "I take"), patient intents (list,
schedule, dosage, count), the drug names detected, and the kind of label information asked about.
It sends each question to one of four routes:

| Route | Example | Answered by |
|---|---|---|
| General | "What is metformin used for?" | FDA labels (RAG) |
| Patient | "What medications am I taking?" | Patient database |
| Mixed | "Can I take ibuprofen with my metformin?" | Patient database, then FDA labels |
| Clarify | "Is it safe?" | Asks which medication you mean |

**RAG pipeline** (`rag_pipeline.py`):

1. The question is embedded with nomic-embed-text.
2. If it names a drug, the search is **restricted to that drug's label**, and to the sections the
   question asks about (side effects, warnings, interactions…). A drug that is not in the knowledge
   base is reported as **not supported**; a similar drug is never substituted.
3. ChromaDB returns the **top 4** chunks. Chunks below a relevance score of 0.67 are discarded.
   That value was calibrated on real questions (see `docs/THRESHOLD_CALIBRATION.md`).
4. If nothing relevant is found, MediAssist says so and does not call the model.
5. llama3.2 writes the answer **only from the retrieved text**, with numbered citations.
   Code-level checks then remove unsupported reassurances (for example "no monitoring is required")
   unless the label itself says so.
6. The answer is shown with its **sources**: drug, label section and a link to the OpenFDA label.

If a label has no section for what you asked, MediAssist says the information is **not in the
current FDA label**. Aspirin, for example, only has an over-the-counter "Drug Facts" label with no
Contraindications section. MediAssist says so, then shows its "Do Not Use" section under that
section's real name.

**Patient database** (`patient_database.py`, `data/sample_patients.json`). Kept completely separate
from the FDA knowledge base. Answers are built from the data with fixed templates. The AI never
writes, counts or guesses patient details. Every answer is labelled as coming from a sample profile.
Questions about other people's medications ("What is Sara taking?", "my mother's medications")
are refused.

**Knowledge base ingestion** (`ingest_drugs.py`). For each of 20 drugs it picks the best FDA label
(prescription first, single ingredient, most complete, most recent). It then extracts the six key
sections (Indications and Usage, Dosage and Administration, Warnings, Adverse Reactions, Drug
Interactions, Contraindications), cleans and splits the text (1000 characters, 150 overlap), and
embeds and stores it. A new database is built in a temporary folder and only replaces the old one
if the whole run succeeds.

---

## 3. Installation

### 3.1 Install Python

Install **Python 3.13** from <https://www.python.org/downloads/>. MediAssist was tested with
Python 3.13 on Windows 11; Python 3.11 and 3.12 will probably work but were not tested. On Windows, tick **"Add python.exe to PATH"** in the installer.

Check it works:

```powershell
python --version
```

### 3.2 Create a virtual environment (recommended)

Open a terminal in the `medical-bot` folder:

```powershell
python -m venv .venv
```

```powershell
.venv\Scripts\Activate.ps1
```

On macOS or Linux, activate it with `source .venv/bin/activate` instead.

If PowerShell refuses to run the activation script, run this once and try again:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

### 3.3 Install the Python dependencies

```powershell
pip install -r requirements.txt
```

`requirements.txt` sets minimum versions, so pip may install newer ones. To install **exactly**
the versions MediAssist was tested with, use the lock file instead:

```powershell
pip install -r requirements-lock.txt
```

### 3.4 Install Ollama

Download and install Ollama from <https://ollama.com/download>. After installing, Ollama runs in
the background (on Windows you'll see its icon in the system tray). Check it is running:

```powershell
ollama --version
```

If it is not running, open the Ollama app, or start it from a terminal and leave that terminal open:

```powershell
ollama serve
```

### 3.5 Download the AI models

The chat model (about 2 GB):

```powershell
ollama pull llama3.2
```

The embedding model (about 270 MB):

```powershell
ollama pull nomic-embed-text
```

Check that both are listed:

```powershell
ollama list
```

A GPU makes answers much faster but is not required. On a CPU-only machine, expect answers to take
tens of seconds.

---

## 4. Running MediAssist

### 4.1 Build the medical knowledge base

This downloads the labels of 20 drugs from OpenFDA and stores them in `medical_chroma_db/`.
It needs internet access and Ollama running, and takes a few minutes:

```powershell
python ingest_drugs.py
```

The project ZIP already includes a built `medical_chroma_db/`, so this step is optional the first
time. Run it again whenever you want fresh labels.

Useful options:

| Command | What it does |
|---|---|
| `python ingest_drugs.py --drugs metformin ibuprofen` | Builds a knowledge base with only these drugs |
| `python ingest_drugs.py --chunk-size 800 --chunk-overlap 100` | Uses different chunk sizes |
| `python ingest_drugs.py side effects of metformin` | Doesn't rebuild; runs a test search and prints the top chunks |

A summary of what was retrieved for each drug is written to
`medical_chroma_db/ingestion_manifest.json`, including the sections a label does not have.

**Drugs included:** acetaminophen, albuterol, amlodipine, amoxicillin, aspirin, atorvastatin,
azithromycin, cetirizine, ciprofloxacin, diclofenac, ibuprofen, insulin glargine, levothyroxine,
lisinopril, loratadine, losartan, metformin, omeprazole, prednisolone, warfarin. Common brand names
(Tylenol, Advil, Lipitor, Glucophage, Coumadin…) are recognised too.

### 4.2 Launch the web app

```powershell
streamlit run chatbot_ui.py
```

Streamlit prints a local address, normally <http://localhost:8501>, and opens it in your browser.
If port 8501 is in use, it picks the next free port and prints it. To choose one yourself:

```powershell
streamlit run chatbot_ui.py --server.port 8502
```

The dashboard appears after a few seconds. The AI models then load in the background, so the very
first answer can take around 10 seconds; later answers usually take 1–8 seconds on a GPU.

Stop the app with **Ctrl+C** in the terminal.

### 4.3 Command-line version (optional)

The original demo's command-line chatbot is kept and rebuilt on the same assistant:

```powershell
python chatbot_demo.py
```

Ask one question and exit:

```powershell
python chatbot_demo.py "What is metformin used for?"
```

In the chat, type `help`, `profile` (the sample patient's profile), `sources` (sources of the last
answer) or `exit`.

---

## 5. Using the chatbot

- **Ask a question** in the box at the bottom, or click one of the **suggested questions**.
- Each answer has a **badge** showing where it came from: *FDA drug labels*, *Your profile*,
  *Profile + FDA labels*, *Safety*, or *Privacy*.
- Open **Sources** under an answer to see the drug, label section, and a link to the OpenFDA label.
  The most recent sources are also listed in the sidebar.
- The **sidebar** shows the sample patient's profile, current medications and daily schedule, the
  system status (Ollama, models, knowledge base), and the **Clear chat** button.
- The chat history is kept until you clear it or close the browser tab.
- If something is wrong (Ollama stopped, a model missing, no knowledge base), a message explains
  the problem and shows the command that fixes it. Patient-profile questions keep working even when
  Ollama is down, because they don't need the AI model.

**The sample patient.** The app opens on the fictional profile **Ahmed, 45**:

| Medication | Dose | Schedule |
|---|---|---|
| Metformin | 500 mg | Twice daily: 8:00 AM and 8:00 PM, with breakfast and dinner |
| Atorvastatin | 20 mg | Once daily: 10:00 PM, in the evening |

A second fictional patient, Sara, exists only to test that one patient can never see another
patient's data. Both live in `data/sample_patients.json`, which is marked as sample data.

**Arabic.** Arabic questions are supported, including combined ones such as
"هل أقدر آخذ ibuprofen مع دوائي metformin؟". Each Arabic question is translated to English, the
translation is checked, and the English version is used to route the question and search the labels,
because the routing rules and nomic-embed-text work best in English. Questions about another person
(for example "أدوية أمي", my mother's medications) are recognised in Arabic and refused before any
translation. If Ollama is not running, questions about your own profile still work in Arabic.
Answers from the patient profile are written in Arabic. Answers from the drug labels are written in
**English**, with a short Arabic note explaining why: in testing, llama3.2's Arabic medical text was
unreliable. See [Configuration](#8-configuration) to turn model-written Arabic back on.

---

## 6. Example questions

**General drug information (FDA labels)**

- What is Metformin used for?
- What are the side effects of Ibuprofen?
- What are the warnings for Atorvastatin?
- What are the contraindications of Aspirin? *(explains the label has no such section, then shows "Do Not Use")*
- What does the drug label say about Amoxicillin interactions?
- What is the usual dose of omeprazole according to its label?
- Which medicine in the database treats hypothyroidism?
- What is Tylenol used for? *(brand names work)*

**Your medications (patient database)**

- What medications am I taking?
- What is my medication schedule?
- What is my prescribed dosage?
- How many medications are in my profile?
- Am I taking aspirin?
- ما هي أدويتي؟

**Combined checks (profile + FDA labels)**

- Can I take ibuprofen with my metformin?
- What are the side effects of my medications?
- How often should I take metformin? *(shows your prescription and the label's dosing, separately)*
- I take warfarin. Can I take aspirin? *(checks your real profile, not what you say you take)*

**Questions it handles carefully**

| Question | What happens |
|---|---|
| What is simvastatin used for? | Says simvastatin is not supported. It does not answer about atorvastatin instead. |
| What is Limitless? | Says it doesn't recognise 'Limitless' as one of its 20 medications, with a **🔍 No match found** badge. |
| What is the capital of France? | Says it found no relevant drug information. |
| Should I double my metformin dose? | Refuses and points you to your doctor or pharmacist. |
| Do I have diabetes? | Refuses: MediAssist does not diagnose. |
| What is Sara taking? | Refuses: other patients' data is private. |

---

## 7. Running the tests

```powershell
python -m pytest
```

There are 429 tests in three groups:

| Group | Count | Needs | Marker |
|---|---|---|---|
| Offline | 411 | Nothing: fake HTTP, fake embeddings and a fake AI model | none |
| Live AI | 17 | Ollama running with both models, and the built knowledge base | `ollama` |
| Live OpenFDA | 1 | Internet access to api.fda.gov | `network` |

The live tests are **skipped automatically** when Ollama or the internet isn't available, so
`pytest` always runs. The skip reason is printed at the end.

Run only the offline tests:

```powershell
python -m pytest -m "not ollama and not network"
```

Run only the live AI tests:

```powershell
python -m pytest -m ollama
```

The tests cover: general questions, side effects and warnings retrieval, wrong-drug retrieval,
unsupported drugs, missing label sections, unrelated questions, the patient medication list,
schedule and dosage, missing patient data, patient isolation, question routing (including mixed and
ambiguous questions), safety refusals, an empty or missing database, OpenFDA errors (404, 429, 5xx,
timeouts), Ollama connection errors and missing models, the command-line app, and the Streamlit
interface.

**Extra tools** (in `tools/`, need Ollama and the knowledge base):

| Command | What it does |
|---|---|
| `python tools/smoke_test.py` | Asks 47 real questions end to end and writes every answer to `docs/SMOKE_TEST_RESULTS.md` |
| `python tools/calibrate_threshold.py` | Measures relevance scores of real relevant and unrelated questions, to tune the threshold |
| `python tools/make_logo.py` | Redraws `assets/logo.png` |

---

## 8. Configuration

All settings are in `config.py`. The most useful ones can be changed with environment variables,
without editing code:

| Variable | Default | Meaning |
|---|---|---|
| `OLLAMA_HOST` | `http://localhost:11434` | Address of the Ollama server |
| `MEDIASSIST_LLM_MODEL` | `llama3.2` | Chat model |
| `MEDIASSIST_EMBED_MODEL` | `nomic-embed-text` | Embedding model. Rebuild the knowledge base after changing it |
| `MEDIASSIST_DB_DIR` | `medical_chroma_db` | Knowledge base folder |
| `MEDIASSIST_PATIENT_DATA` | `data/sample_patients.json` | Patient database file |
| `MEDIASSIST_PATIENT_ID` | `P001` (Ahmed) | Which sample patient the app opens |
| `MEDIASSIST_ARABIC_ANSWERS` | `0` | Set to `1` to let llama3.2 write drug-label answers in Arabic |
| `OPENFDA_API_KEY` | none | Optional OpenFDA key, for higher rate limits during ingestion |

Example (PowerShell), for the current terminal only:

```powershell
$env:MEDIASSIST_PATIENT_ID = "P002"; streamlit run chatbot_ui.py
```

Retrieval settings (`CHUNK_SIZE`, `CHUNK_OVERLAP`, `TOP_K`, `RELEVANCE_THRESHOLD`) are also in
`config.py`. If you change the chunk settings, rebuild the knowledge base. If you change the
embedding model, re-run `tools/calibrate_threshold.py` before trusting the threshold.

---

## 9. Common errors and solutions

| Message or symptom | Cause | Solution |
|---|---|---|
| **Cannot connect to Ollama at http://localhost:11434** | Ollama isn't running | Open the Ollama app, or run `ollama serve` in a separate terminal |
| **Required Ollama model(s) not installed: …** | A model wasn't downloaded | Run `ollama pull llama3.2` and/or `ollama pull nomic-embed-text` |
| **The medical knowledge base has not been built yet** / **is empty** | `medical_chroma_db/` is missing or empty | Run `python ingest_drugs.py` |
| **The AI model took too long to respond** | The model is still loading, or the computer is busy | Wait a few seconds and ask again. The first answer after starting Ollama is the slowest |
| **OpenFDA is unavailable after 3 attempts** | No internet, OpenFDA down, or rate-limited | Check your connection and try later, or set `OPENFDA_API_KEY`. Your existing knowledge base is kept |
| **No drug label sections were retrieved** | All downloads failed, or the drug names are wrong | Check the internet connection and the names after `--drugs` |
| **Could not replace the database folder** (Windows) | The running app has the database open | Stop Streamlit (Ctrl+C), then run `python ingest_drugs.py` again |
| **The patient database file was not found** | `data/sample_patients.json` was moved or deleted | Restore it from the project ZIP |
| `'streamlit' is not recognized…` / `No module named …` | Dependencies not installed, or the virtual environment isn't active | Activate `.venv` and run `pip install -r requirements.txt` |
| `Port 8501 is already in use` | Another app uses the port | Streamlit picks the next port by itself, or use `--server.port 8502` |
| Strange symbols instead of emoji in the command-line app | An old Windows console code page | Use Windows Terminal. MediAssist switches its own output to UTF-8 |
| Answers are very slow | No GPU, so the model runs on the CPU | Expected on CPU-only machines. Close other heavy programs |
| "is not currently supported" for a real drug | That drug isn't in the knowledge base | Add it to `DRUGS` in `config.py`, then run `python ingest_drugs.py` |

The sidebar's **System status** panel shows whether Ollama, both models and the knowledge base are
ready, which usually points straight at the problem.

---

## 10. Known limitations

- **The model can still word things loosely.** llama3.2 is a small (3B) model. It is told to use
  only the label text, and code checks remove unsupported reassurances, but it can still paraphrase
  loosely or link two facts the label doesn't link. Check the **sources**, which show the original
  label text.
- **Only 20 drugs.** Anything else is reported as not supported. Labels describe a single product;
  other manufacturers' labels for the same drug can differ.
- **Some labels are incomplete.** Aspirin has only an over-the-counter label (no Adverse Reactions,
  Drug Interactions or Contraindications sections). Loratadine's label has only 3 of the 6 sections.
  MediAssist reports these gaps instead of filling them in.
- **Combined checks only cover what the labels say.** If neither label mentions the other drug,
  MediAssist says so, and that **does not mean the combination is safe**.
- **Arabic:** drug-label answers are given in English, and Arabic routing depends on llama3.2's
  translation, which is checked but can occasionally be rejected (you are then asked to rephrase).
- **The routing is rule-based.** It was tested on many phrasings, but unusual wording can still be
  misread. Unclear questions get a request for clarification instead of a guess.
- **One borderline case** in the threshold check: "How much water should I drink per day?" scored
  0.672, just above the 0.67 cut-off. Answers still have to come from the retrieved label text.
- **Sample data only.** There is no login and no real patient records; this is not designed to
  store real health data.

---

## 11. Project structure

```
medical-bot/
├── chatbot_ui.py            Streamlit web app (main entry point)
├── chatbot_demo.py          Command-line chatbot
├── ingest_drugs.py          OpenFDA download → cleaning → chunking → ChromaDB
├── rag_pipeline.py          RAG: drug-filtered retrieval, prompt, answer checks, sources
├── patient_database.py      Patient database and deterministic patient answers
├── question_router.py       Routes questions: general / patient / mixed / clarify
├── medical_assistant.py     Ties router, RAG and patient database together
├── drug_catalog.py          Drug-name detection (brands, typos, unsupported drugs) and section intents
├── safety.py                Refuses diagnosis, prescribing, dose changes; emergency message
├── llm_services.py          Ollama and ChromaDB connections, error translation
├── health.py                Lightweight status checks used at start-up
├── errors.py                Error types with user-facing messages and fixes
├── config.py                All settings
├── requirements.txt         Dependencies (minimum versions)
├── requirements-lock.txt    Exact tested versions
├── pytest.ini               Test settings and markers
├── .streamlit/config.toml   White and light-blue theme
├── assets/logo.png          MediAssist logo
├── data/sample_patients.json  Fictional sample patients
├── medical_chroma_db/       Built knowledge base (rebuild with ingest_drugs.py)
├── docs/
│   ├── PHASE0_REPORT.md         Analysis of the original demo
│   ├── THRESHOLD_CALIBRATION.md How the relevance threshold was chosen
│   └── SMOKE_TEST_RESULTS.md    Latest end-to-end answers
├── tools/                   smoke_test.py, calibrate_threshold.py, make_logo.py
├── tests/                   429 automated tests
└── original_demo/           Untouched copy of the original demo, for comparison
```

**Compared with the original demo**, MediAssist keeps the same idea and technologies (Ollama,
llama3.2, nomic-embed-text, LangChain, ChromaDB, OpenFDA, Streamlit) and the same three entry
scripts. The original demo's knowledge base was empty, its routing only checked for the words
"my"/"mine", and it had no error handling or tests. See `docs/PHASE0_REPORT.md` for the full
comparison.
