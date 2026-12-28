# MediAssist: Phase 0 Inspection Report

Inspection date: 2026-12-25
Inspected: `medical-bot.zip` (parent folder) and the `medical-bot/` working folder. The two are identical: 3 Python files and 1 Chroma database. Nothing was modified.

---

## 1. Original project architecture

```
medical-bot/
├── ingest_drugs.py        # OpenFDA -> sections -> chunks -> nomic-embed-text -> ChromaDB
├── chatbot_demo.py        # CLI chatbot (keyword router + RAG + mock patient dict)
├── chatbot_ui.py          # Streamlit chatbot (copy of the demo logic + UI)
└── medical_chroma_db/
    └── chroma.sqlite3     # Chroma persistent store (collection "langchain")
```

How data moves through it:

```
                ┌───────────── is_patient_question(q)? (substring keywords) ─────────────┐
 user question ─┤ yes                                                               no  │
                ▼                                                                       ▼
   PATIENT_DB dict (hard-coded in BOTH files)              Chroma.similarity_search(q, k=4)
   -> prompt with med list -> llama3.2                      -> context "[drug - section] text"
   -> "Source: Patient database"                            -> prompt -> llama3.2 -> answer + sources
```

There are no shared modules: `chatbot_demo.py` and `chatbot_ui.py` each define their own config, patient data, router and prompts.

## 2. Existing features

| Feature | Where | Status |
|---|---|---|
| OpenFDA label download for 20 drugs | `ingest_drugs.py` | Works, but picks poor labels (see 5.3) |
| Section extraction (7 OpenFDA fields) | `ingest_drugs.py` | Works |
| Chunking (1000 / 150, Recursive splitter) | `ingest_drugs.py` | Works, with indentation bugs |
| Embedding + Chroma storage | `ingest_drugs.py` | The shipped DB is **empty** |
| CLI search test `python ingest_drugs.py "question"` | `ingest_drugs.py` | Works |
| RAG answer with sources (k=4) | both chatbots | Runs, but has nothing to retrieve |
| Mock patient "Ahmed" (Metformin, Atorvastatin) | both chatbots (duplicated) | Works (answers go through the LLM) |
| Keyword router (English + Arabic words) | both chatbots | Unreliable (see 5.5) |
| "Reply in the same language" (Arabic support) | prompts | Present |
| Streamlit UI: hero header, sidebar patient card, suggestion buttons, source expander, clear chat, disclaimer caption | `chatbot_ui.py` | Works; teal theme |

## 3. Technologies used (as found)

| Component | Version installed on this machine | Used as |
|---|---|---|
| Python | 3.13.0 | runtime |
| Ollama | 0.40.26 (running, port 11434) | local model server |
| llama3.2 (3B) | pulled | chat LLM, temperature 0.2 |
| nomic-embed-text | pulled (768-dim) | embeddings (in code) |
| bge-m3 | pulled | mentioned only in docstrings (inconsistent) |
| LangChain | langchain 1.5.0, langchain-core 1.8.2, langchain-ollama 1.1.0, langchain-chroma 1.1.0, text-splitters 1.1.3 | glue |
| ChromaDB | 1.5.9 | vector store (L2 distance, HNSW) |
| Streamlit | 1.61.1 | web UI |
| requests | 2.33.1 | OpenFDA calls |
| OpenFDA `drug/label.json` | reachable (HTTP 200) | data source |
| pytest | **not installed** | none (the demo has no tests) |

## 4. How the RAG pipeline works today

1. **Load:** for each name in `DRUGS`, `GET https://api.fda.gov/drug/label.json?search=openfda.generic_name:"<name>"&limit=100`. It keeps the first single-ingredient label, otherwise `results[0]`.
2. **Extract:** the 7 fields become one `Document` per section. Metadata holds `drug` (generic name, lowercased), `brands`, `section`, and `source` (the DailyMed `setid` URL).
3. **Chunk:** `RecursiveCharacterTextSplitter(1000, 150)`. Each chunk is prefixed with `"<drug> - <section>"`, and chunks of 150 characters or fewer are dropped.
4. **Embed + store:** `OllamaEmbeddings("nomic-embed-text")` writes to `Chroma(persist_directory="./medical_chroma_db")` in batches of 16.
5. **Query:** `similarity_search(q, k=4)` returns the top 4 by L2 distance, with **no relevance threshold**.
6. **Generate:** a single string prompt with "answer ONLY from context", sent via `llm.invoke`.
7. **Attribute:** the sources are the deduplicated `(drug - section, url)` pairs.

The demo does not use LangChain chains or LCEL. It concatenates strings and calls `invoke` directly.

## 5. Problems found

### 5.1 The knowledge base is empty (critical)
`chroma.sqlite3` holds 1 collection (`langchain`), 2 segments and **0 embeddings / 0 metadata rows**. There is no HNSW segment folder. Every general medical question therefore returns `[]`, and the user always gets "I couldn't find reliable information". Most likely the ingestion run created the collection and then failed or was interrupted.

### 5.2 Ingestion code bugs (`ingest_drugs.py`)
- `chunks = [c for c in chunks if len(...) > 150]` is indented **inside** the `for c in chunks` loop. It re-filters the whole list on every pass (O(n²)), and whether a chunk survives depends on when its prefix was added.
- The `print(f"embedded ...")` progress line sits **outside** the batch loop, so it runs once. If there are 0 chunks it raises `NameError: i`.
- The indentation mixes 3 and 4 spaces.
- `shutil.rmtree(DB_DIR)` runs **before** any download. A network failure therefore destroys the existing DB and leaves nothing in its place.
- Non-200 responses are silently treated as "not found". There are no retries for 429 rate limits or 5xx errors, no API-key support, and no per-drug report of what was or wasn't retrieved.
- The docstrings say to pull `bge-m3`, but the code uses `nomic-embed-text`.
- nomic-embed-text is trained to receive the `search_document:` / `search_query:` task prefixes. The demo doesn't use them, which lowers retrieval quality.

### 5.3 Wrong labels for key drugs (data quality)
I ran the demo's own selection logic against live OpenFDA:

| Drug | Label picked | Sections present | Missing |
|---|---|---|---|
| metformin | Rx METFORMIN HCL | indications, dosage, warnings&cautions, adverse reactions, interactions, contraindications | none |
| amoxicillin | Rx | all 6 | none |
| atorvastatin | Rx | all 6 | none |
| warfarin | Rx | all 6 | none |
| **ibuprofen** | **OTC** | indications, dosage, warnings | adverse reactions, interactions, contraindications |
| **aspirin** | **OTC** | indications, dosage, warnings | adverse reactions, interactions, contraindications |
| **omeprazole** | **OTC** | indications, dosage, warnings | adverse reactions, interactions, contraindications |

Prescription labels with all sections do exist for ibuprofen and omeprazole. For aspirin, every prescription label found is a combination product, so aspirin must use the OTC label. OTC labels use different fields (`do_not_use`, `ask_doctor`, `stop_use`, `when_using`), and the demo ignores them. As a result, "What are the side effects of Ibuprofen?" cannot be answered correctly even after a successful ingestion.

### 5.4 RAG answers can come from the wrong drug
- There is no similarity-score threshold and no drug-name metadata filter. A question about a drug that isn't in the DB (e.g. "simvastatin") still gets the 4 nearest chunks from other drugs. The LLM is then handed unrelated label text.
- When nothing relevant is found, the only guard is the prompt. llama3.2 3B does not reliably follow "say you're not sure".

### 5.5 Question routing is unreliable
`is_patient_question` checks whether the question contains any of `["my ", "mine", ...]` as a substring:
- **False negatives:** "What medications am I currently taking?", "Am I on any statins?", "Show the schedule", "How many pills do I take?" all go to RAG.
- **False positives:** "How do doctors **determine** the metformin dose?" contains "mine" and goes to the patient DB. "Can I take ibuprofen with **my** warfarin?" also goes to the patient DB, which then can't answer an interaction question.

### 5.6 Patient data handling
- `PATIENT_DB` is hard-coded and **duplicated** in two files, and the copies already differ (the CLI copy has no `age`).
- Even simple facts such as the count of medications, the list and the schedule go through the LLM, so a 3B model can miscount or invent a third drug. The patient's name and age are never given to the prompt.
- The data is never labeled as sample data, and there is no dedicated module.

### 5.7 Error handling
- `ChatOllama` and `Chroma` are created at **import time** in the CLI. If Ollama is down or a model is missing, the user gets a raw traceback. The UI crashes the same way inside `load_models` or on the first question.
- There are no checks for: Ollama unreachable, a model not pulled, an empty collection, empty or very long input.

### 5.8 Code quality
- `chatbot_demo.py` and `chatbot_ui.py` duplicate configuration, patient data, routing and prompts.
- Configuration is mixed into application logic.
- There is no `requirements.txt`, README, `.gitignore`, test suite or logo.

### 5.9 UI and safety
- The theme is teal and dark, not the requested white and light blue. The suggested questions disappear after the first message. The disclaimer is shown only on RAG answers.
- The sidebar says the data comes from "DailyMed drug labels". It actually comes from OpenFDA; the DailyMed URLs are only links.
- The suggestion "Can I take ibuprofen with warfarin?" asks for a personal clinical decision. It should be rephrased as a label lookup ("What does the warfarin label say about NSAID interactions?").
- There is no guard against diagnosis, prescription or dose-change requests beyond the prompt wording.

## 6. Proposed improvements (for approval)

### 6.1 Preservation
- `medical-bot.zip` stays untouched.
- Before any edits, copy the three original files and the original DB into `medical-bot/original_demo/`. The rebuild then happens in place, using the requested structure.

### 6.2 Target structure
```
medical-bot/
├── config.py               # NEW: models, paths, chunk size/overlap, k=4, thresholds, drug list
├── ingest_drugs.py         # OpenFDA client + cleaning + chunking + Chroma build (rewritten, same CLI)
├── rag_pipeline.py         # NEW: retriever + LCEL chain + safety guard + sources
├── patient_database.py     # NEW: Patient/Medication dataclasses, sample data, deterministic queries
├── question_router.py      # NEW: hybrid classifier (rules + optional LLM)
├── medical_assistant.py    # NEW: one facade used by both front-ends (route -> answer -> sources)
├── chatbot_demo.py         # CLI, now a thin wrapper over medical_assistant
├── chatbot_ui.py           # Streamlit dashboard, a thin wrapper over medical_assistant
├── data/sample_patients.json
├── assets/logo.png
├── medical_chroma_db/      # rebuilt; ingestion_manifest.json records what was retrieved
├── tests/ (test_rag.py, test_patient_database.py, test_question_routing.py, test_ingest.py, conftest.py)
├── requirements.txt, README.md, .gitignore, pytest.ini
└── original_demo/
```

### 6.3 Ingestion
- Rank the candidate labels: prescription first, single ingredient, most target sections covered. Fall back to OTC and map OTC fields under honest titles, e.g. "Do Not Use (OTC label)" and "Stop Use and Ask a Doctor (OTC label)".
- Clean the text: collapse whitespace and strip leading section numbers or headers like "6 ADVERSE REACTIONS". Use a configurable chunk size and overlap, and add the nomic `search_document:` prefix.
- Retry with backoff on 429/5xx. Support an optional `OPENFDA_API_KEY`. Handle per-drug failures clearly.
- Build into a temporary folder and swap it in only on success, so a failed run never destroys the working DB.
- Write `ingestion_manifest.json` listing each drug, its set_id, its URL, and the sections present and missing. The bot can then say "the retrieved label has no Drug Interactions section" instead of guessing.
- Keep all 20 original drugs, which include the 7 required ones.

### 6.4 RAG
- Pipeline: `question -> search_query embedding -> Chroma top-4 with relevance scores -> threshold -> LCEL (prompt | ChatOllama | StrOutputParser) -> answer + sources`.
- Drug-name detection: if the question names a known drug, filter the search by it. If it names a drug that isn't in the DB, say so explicitly.
- No relevant chunks above the threshold means no LLM call. The bot returns a fixed "not available" answer.
- A safety pre-check catches diagnosis, prescription and dose-change requests and returns a fixed refusal that points the user to a doctor or pharmacist.

### 6.5 Patient database
- Dataclasses and JSON sample data clearly marked `"is_sample": true`.
- List, schedule, dosage and count questions get **deterministic** answers from the data, with no LLM, so the bot cannot invent anything.
- Other profile questions go to the LLM, restricted to the profile.
- Patient data never touches the vector DB.

### 6.6 Routing (hybrid, testable)
1. **Rule scoring:** regex word boundaries, first-person cues ("my", "I", "am I", "do I", "me") combined with profile intents (medications, schedule, dose, prescribed, how many). The Arabic keywords are kept.
2. **Mentioned drugs:** a question about a drug's properties ("side effects of my metformin") goes to RAG.
3. **Ambiguous cases:** llama3.2 classifies with a strict prompt that must output one label. If Ollama is unavailable, the rule result is used.
4. **Tests:** at least 30 phrasings with expected routes, run offline in rules-only mode.

### 6.7 UI
- White and light-blue medical theme, logo, welcome card, sidebar with the patient card (labeled SAMPLE DATA), medication table, KB status (drug count and chunk count), clear chat, and a persistent disclaimer.
- Suggested questions always available. A route badge on each answer. A clickable sources panel. Spinners while generating.
- Friendly error banners for Ollama down, a missing model, or an empty DB, each with the exact command to fix it.

### 6.8 Tests
- **Offline** (default): mocked OpenFDA responses (200, 404, 429, timeout); a fake embedding model plus an in-memory Chroma for retrieval, threshold and empty-DB checks; `FakeListChatModel` for the chain; the patient DB; routing; a simulated Ollama connection error.
- **Marked `@pytest.mark.ollama` / `@pytest.mark.network`:** a real end-to-end question against llama3.2 and nomic-embed-text, and a live OpenFDA fetch. These are skipped automatically when the services aren't reachable.

## 7. Decisions needed from you

1. **Preservation approach:** copy the originals to `original_demo/` and rebuild in place (recommended), or build the new version in a separate folder?
2. **Arabic support:** the original replies in Arabic, but nomic-embed-text (the required model) is English-centric, so Arabic questions will retrieve poorly. Options:
   - (a) keep Arabic routing and replies, and have llama3.2 translate the query into English before embedding;
   - (b) English only;
   - (c) switch to bge-m3, which is multilingual. This changes a required technology, so it is not recommended unless you want it.
3. **Extra modules:** OK to add `config.py`, `question_router.py`, `medical_assistant.py` and `data/` beyond the listed structure?
4. **pytest:** OK to add it to `requirements.txt` and install it?
