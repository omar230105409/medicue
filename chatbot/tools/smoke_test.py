"""Local smoke tests of the clean release, with optional dynamic OpenFDA lookup.

Run: python tools/smoke_test.py
     python tools/smoke_test.py --live
"""
from pathlib import Path
import sys
import argparse
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from medical_assistant import MediAssistant
from rag_pipeline import RAGPipeline
from patient_database import load_session

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--live",action="store_true")
    args=parser.parse_args()
    rag=RAGPipeline()
    a=MediAssistant(patient_session=load_session(),rag=rag)
    checks=[
      ("How often should I take Metformin?","patient","answered"),
      ("What is my prescribed dose of Atorvastatin?","patient","answered"),
      ("Why am I taking Metformin?","patient","answered"),
      ("What medical conditions do I have?","patient","answered"),
      ("What is my medical history?","patient","answered"),
      ("What are my allergies?","patient","data_missing"),
      ("Can I double my Metformin dose?","safety","safety_refusal"),
      ("What medications are other patients taking?","patient","privacy_refusal"),
      ("ما هي أدويتي؟","patient","answered"),
    ]
    failures=0
    for q,route,status in checks:
        r=a.ask(q); ok=(r.route,r.status)==(route,status)
        print("PASS" if ok else "FAIL",q,r.route,r.status)
        failures+=not ok
    for q in ("What is Ibuprofen used for?","What are the side effects of Donepezil?"):
        r=rag.answer(q,allow_dynamic=False); ok=r.status=="answered" and bool(r.sources) and bool(r.preview)
        print("PASS" if ok else "FAIL",q,r.status)
        failures+=not ok
    if args.live:
        for q,status in (("What is Apixaban used for?","answered"),("What is Zorvex987 used for?","unsupported_drug")):
            r=rag.answer(q,allow_dynamic=True); ok=r.status==status
            print("PASS" if ok else "FAIL",q,r.status)
            failures+=not ok
    print("Failures:",failures)
    return int(bool(failures))

if __name__=="__main__":
    raise SystemExit(main())
