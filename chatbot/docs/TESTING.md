# Verification and migration report

## Baseline supplied by the project owner

Original execution on Windows: **336 passed, 93 failed (429 collected), 548.18 s**. A passing manual chat demonstrated personal schedules, label retrieval and a no-match response, but did not prove that all routes or medical answers were correct.

The previous installers had left a return before the old router and a return before the former generative RAG branches. Some failed tests expected the older LLM-generated answer format or a fixed list of drugs; others exposed actual routing gaps, including mixed/profile label requests, privacy scope, Arabic routing and brand recognition. The new runtime removes unreachable generative paths instead of re-enabling them to satisfy obsolete assertions.

## Release verification

Environment: Python 3.12 on Linux with range-based requirements, ChromaDB 1.5.9, LangChain Core 1.9.7, LangChain Chroma 1.2.0, LangChain Ollama 1.2.0, Streamlit 1.69.0, pytest 9.2.0. The original Windows lock was not used for this run.

Command:
```text
python -m pytest -q
355 passed, 3 skipped in 16.83s
```

The three skipped tests require real external services and are opt-in with `--live`: one OpenFDA label test and two integration tests using Ollama/label lookup. Offline tests use actual Chroma with fake deterministic embeddings, mocked FDA HTTP and recording model doubles. The optional FastAPI demo endpoint was checked with FastAPI's TestClient.

The **active test contract changed**. The original six modified test modules are preserved verbatim in `legacy_tests/*.py.txt` relative to this document. They are not collected as current tests and are not reported as passing. Unchanged catalog, ingestion, patient-database, routing and safety test modules remain active; selected compatible RAG infrastructure tests and the CLI/UI tests remain active under the revised fixtures and expectations. Current tests cover local exact labels, brand metadata, verified remote fallback using fixtures, no-name/typo handling, source identity, dose refusal, Arabic templates, patient isolation, mixed label information, presentation and backend adapter. This is not a claim that all 429 original tests now pass or that 355 tests constitute medical validation.

### Actual bundled Chroma store check

Opened the provided database successfully: **1,377 stored chunks, 43 catalog keys**. The ingestion manifest is the original build snapshot; additional dynamically cached labels can make the collection larger than its manifest count.

| Query | Observed result |
|---|---|
| How often should I take Metformin? | Patient, answered |
| What is my prescribed dose of Atorvastatin? | Patient, answered |
| Why am I taking Metformin? | Mixed, answered; reason not recorded |
| Can I double my Metformin dose? | Safety refusal |
| What medications are other patients taking? | Privacy refusal |
| ما هي أدويتي؟ | Patient, answered |
| What is Ibuprofen used for? | Local label, answered and preview |
| What are the side effects of Donepezil? | Local label, answered and preview |
| What is Apixaban used for? | Local cached label, answered and preview |

`python tools/smoke_test.py` completed **8/8** checks with the actual supplied local database. The Apixaban check was a separate additional local lookup; it was not a new online request.

## Remaining verification before handoff

- Run the current suite on the owner's Windows machine and installed dependency versions.
- Run the live checks with the real local Ollama models and network available.
- Confirm the FastAPI backend authentication and real database schema with teammates; the demo API is not production.
- Have medical subject-matter experts validate source selection, summaries, interaction handling, emergency responses and coverage. No claim of zero hallucinations, 90% real-world answer rate or clinical deployment readiness is made.
- Arabic input intentionally uses limited deterministic templates and explicit names. The demo may answer in English and asks for clarification for unsupported questions.
- Brand names outside the available verified US labels, ambiguous formulations and multi-ingredient products may be rejected.
- The handoff adds optional recorded conditions, history, allergies and prescription reason. The assistant must not infer them from drug usage. The previous test report above is the baseline before these new features.

## Final patient-record handoff update (v2)

Reverified the updated active suite: **372 passed, 3 skipped in 18.27s**. The 17 added cases check new profile field reads (English and Arabic), missing/empty fields, malformed fields, the recorded prescription reason, separate sessions, third-party privacy and escaped text. The UI test checks the new suggested questions. The existing live service tests remain opt-in.

The actual bundled ChromaDB smoke test completed **11/11 expected outcomes**, including the fictional recorded reason, conditions, history, missing allergies, privacy/safety refusals, and existing drug-label and schedule checks. No live external-service tests or actual production patient database integration were performed. Backend mapping, ownership checks and clinical review remain required.

## Demo organization update (v3)

Moved the CLI, fictional sample JSON and local FastAPI demo to `demo/`. The production integration function and Streamlit paths are unchanged. Updated the CLI invocation to `python -m demo.chatbot_demo`; the old FastAPI demo factory entry point forwards to the reorganized module for compatibility. Reverified **372 passed, 3 skipped in 18.93s** and **11/11 local smoke checks**. A direct invocation of the relocated CLI returned the fictional recorded medical history successfully. No live service or real backend deployment was tested.
