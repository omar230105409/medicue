# Backend integration (FastAPI)

## MediCue server

```python
from medicue_entry import reply

reply("When is my next dose?", medicines=["Glucophage 500 mg", "Concor 5 mg"])
# {"kind": "own_data", "intent": "next_dose", "medicine": None, "answer": None, "language": "en", "sources": []}
```

| kind | intent | answer |
|---|---|---|
| `emergency` | `emergency` or `self_harm` | call 123; self-harm has its own gentle text |
| `refusal` | `dose_change`, `diagnosis`, `prescription` | ask the doctor or pharmacist |
| `own_data` | `next_dose`, `taken_today`, `missed`, `pills_left`, `my_medicines` | `None`: the server answers from its database |
| `medicine_info` | the topic, for example `effects` | short text and its sources |
| `help` | the topic, for example `add_medicine` | how to use the app, greetings |
| `unknown` | `None` | says that it doesn't know |

- `medicine` for `own_data`: the recorded name if one fits, a brand such as `glucophage` if two strengths fit, the name as asked
  if it is not recorded, or `None` for all medicines.
- `language` is `ar` if the question has Arabic letters. The answer is in the same language.
- `reply` does not raise, does not write anything and does not log the question. The only thing it can send out is a medicine
  name (to openFDA), with a limit of 7 seconds.
- Packages: only `requests`, and only for that lookup. Files: `chatbot/` and `db/seed_catalog.json`.

## Older interface

## Responsibilities

MediAssist provides a Python service boundary, not authentication, clinical validation or a production database. The backend team owns authentication, patient ownership/consent, prescription database access, validation, rate limiting, access control, audit policy and protected deployment. The caller must not trust a user-supplied patient ID.

### Trusted Python interface

Import `answer_for_session` from `backend_api.py` and pass a fresh validated `PatientSession` created from the authenticated user's database record. A shared RAGPipeline may be initialized for public drug-label lookups only.

```python
from backend_api import answer_for_session
from patient_database import PatientDatabase
from rag_pipeline import RAGPipeline

# Initialize once (public labels only).
rag = RAGPipeline()

def answer_authenticated_question(question: str, trusted_patient_record: dict):
    # The real backend obtains this record after authentication and ownership checks.
    db = PatientDatabase.from_dict({
        "is_sample_data": False,
        "patients": [trusted_patient_record],
    })
    session = db.session(trusted_patient_record["patient_id"])
    return answer_for_session(question, session=session, rag=rag)
```

Example record shape (fictional):
```json
{
  "patient_id": "DEMO-001",
  "name": "Example Patient",
  "age": 65,
  "medical_conditions": ["Condition recorded by patient or clinician"],
  "medical_history": ["History entry"],
  "allergies": null,
  "medications": [
    {"name":"ExampleDrug","dose":"as recorded","frequency":"as recorded","times":["08:00"],"instructions":"as recorded","reason":"reason as recorded"}
  ]
}
```

Replace fields with validated data from the backend, not model output. The optional fields above are a proposed adapter contract, not the production database schema. Map the real schema to it after agreeing with the backend team. The three clinical lists accept strings or null (not recorded); an empty list does not prove absence of illness or allergy. The optional medication reason is returned as recorded, never inferred from a diagnosis or a drug label. Patient-report and clinician verification may differ: the backend must preserve provenance, and chatbot output treats all these values as recorded, not independently verified. No new clinical database or database migration is required in the AI component. Personal record reads do not call the LLM, Chroma or OpenFDA.

Example questions: “What medical conditions do I have?”, “What is my medical history?”, “What are my allergies?”, “Why am I taking Metformin?”. The backend must supply fresh, authorized data from the patient's own record; the chatbot does not register patients or update their health records.

`answer_for_session` returns `answer` (short UI text), `details` (full answer/source excerpts), `status`, `route`, `mode`, `sources` (drug/section/URL/label type), `used_patient_db`, `used_knowledge_base`, and `fix`.

### Local demo API (fictional record only)

Install optional API packages:
```powershell
python -m pip install "fastapi>=0.115,<1.0" "uvicorn>=0.30,<1.0"
python -m uvicorn demo.demo_api:create_demo_app --factory --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000/docs for Swagger UI. POST `/chat` with:
```json
{"question":"What is my medication schedule?"}
```

GET `/health` indicates that the sample API is running, not that the model is clinically validated or every external service is healthy. The demo rejects extra fields such as patient_id and refuses non-fictional data. Do not expose the sample endpoint on a public network or connect it to production records.

### Deployment checklist

- Authenticate and authorize every request; derive the patient from the authenticated principal.
- Reconstruct the patient's session from current prescription data; never cache that session across users.
- Share only the public drug-label retrieval pipeline.
- Do not log private question contents or patient records by default. Restrict external lookups to medication-name queries and do not enter personal identifiers into lookup queries.
- Restrict model, Chroma and backend services to an appropriately protected environment.
- Treat returned label sections as untrusted informational material, not individualized clinical instructions.
- Add integration, security, privacy, concurrency and clinical-review tests with the real backend before any actual patient use.
