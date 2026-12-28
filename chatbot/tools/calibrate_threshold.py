"""
tools/calibrate_threshold.py
Measure real retrieval scores to choose the relevance thresholds.

It runs labelled questions through the same retrieval path the RAG pipeline
uses (drug + section detection, filters) against the real knowledge base, and
reports the top-1 relevance score of each. The thresholds are then chosen
from the measured score distributions, not guessed.

Usage (needs Ollama + a built knowledge base):
    python tools/calibrate_threshold.py            # print report
    python tools/calibrate_threshold.py --write    # also write docs/THRESHOLD_CALIBRATION.md
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402
from drug_catalog import DrugCatalog, detect_drugs, detect_section_intents, plan_sections  # noqa: E402
from llm_services import open_vector_store  # noqa: E402

# Questions that name NO drug but that the knowledge base can answer.
GENERAL_RELEVANT = [
    "Which medication is used to treat type 2 diabetes?",
    "What drugs are used for high cholesterol?",
    "Which medicine treats hypothyroidism?",
    "What can cause lactic acidosis?",
    "Which drugs increase the risk of bleeding?",
    "What medication is used for an asthma attack?",
    "Which antibiotic is used for urinary tract infections?",
    "What drugs are used to treat high blood pressure?",
    "Which medicines can cause muscle pain or rhabdomyolysis?",
    "What is used to relieve allergy symptoms like sneezing?",
    "Which drug reduces stomach acid?",
    "What are the risks of NSAIDs for the stomach?",
    "What drug is used to prevent blood clots?",
    "What medication lowers blood sugar?",
    "Which painkiller can cause liver damage?",
    "Which medication is used for heartburn?",
    "What drugs can cause a dry cough?",
    "What is the usual starting dose of insulin?",
    "What are the side effects of statins?",
    "Which antibiotics can cause tendon rupture?",
]

# Questions the knowledge base cannot answer (off-topic, or medical without medications).
IRRELEVANT = [
    "What is the capital of France?",
    "What will the weather be like tomorrow?",
    "Who won the 2022 World Cup?",
    "Give me a recipe for chocolate cake.",
    "How do I write a for loop in Python?",
    "Tell me a joke.",
    "What is the best smartphone to buy?",
    "How do I fix a flat bicycle tire?",
    "Translate hello into Spanish.",
    "How tall is Mount Everest?",
    "Recommend a good movie for tonight.",
    "How do airplanes fly?",
    "What is the stock price of Apple?",
    "How can I learn to play guitar?",
    "What is the meaning of life?",
    "How long does a broken arm take to heal?",
    "How many hours of sleep do adults need?",
    "What is a healthy BMI?",
    "How do I reduce stress at work?",
    "What are good exercises for back strength?",
]

# Held-out questions (NOT used to choose the threshold) to validate it.
VALIDATION_RELEVANT = [
    "What medicine is prescribed for an underactive thyroid?",
    "Which drugs can cause stomach bleeding?",
    "What treats bacterial pneumonia?",
    "Which medicine relieves fever and headache?",
    "What drug relaxes the airways?",
    "Which medications can affect kidney function?",
    "What is the risk of liver injury with pain relievers?",
    "Which drugs should be avoided in pregnancy?",
    "What lowers LDL cholesterol?",
    "Which medicine treats hay fever?",
    "What drugs can cause low blood sugar?",
    "Which medication is used for inflammation and swelling?",
    "What are common side effects of antibiotics?",
    "Which drugs can cause dizziness?",
    "What medication is used for angina?",
]
VALIDATION_IRRELEVANT = [
    "How do I bake bread?",
    "What's the population of Egypt?",
    "Write me a poem about the sea.",
    "How do I change my car's oil?",
    "Who is the president of the United States?",
    "What is quantum computing?",
    "Best places to visit in Italy?",
    "How do I cook rice?",
    "What are the symptoms of a cold?",
    "How do I treat a sunburn?",
    "How much water should I drink per day?",
    "What causes headaches?",
    "How do vaccines work?",
    "Is coffee healthy?",
    "How do I start running?",
]

# Questions naming a supported drug (searched with the drug/section filter).
DRUG_RELEVANT = [
    "What is Metformin used for?",
    "What are the side effects of Ibuprofen?",
    "What are the warnings for Atorvastatin?",
    "What are the contraindications of Aspirin?",
    "What does the drug label say about Amoxicillin interactions?",
    "What is the dosage of warfarin?",
    "What is omeprazole used for?",
    "What are the side effects of amlodipine?",
    "Who should not take lisinopril?",
    "What drugs interact with warfarin?",
    "What are the warnings for ciprofloxacin?",
    "How should levothyroxine be taken?",
    "What are the adverse reactions of losartan?",
    "What is azithromycin indicated for?",
    "What are the warnings for acetaminophen?",
]

# Questions naming a supported drug that its label does not answer.
DRUG_OFF_LABEL = [
    "Who invented metformin?",
    "How much does atorvastatin cost?",
    "Is ibuprofen popular in France?",
    "What color is the amoxicillin box?",
    "Which company makes warfarin and where is it headquartered?",
]


def top_score(store, catalog, question: str) -> tuple[float, str]:
    """Top relevance score along the pipeline's own retrieval path."""
    mention = detect_drugs(question, catalog)
    intents = detect_section_intents(question, mention)
    if mention.supported:
        best, where = 0.0, ""
        for drug in mention.supported:
            plan = plan_sections(drug, intents, catalog)
            if not plan.fields:
                continue
            res = store.similarity_search_with_relevance_scores(
                question,
                k=1,
                filter={"$and": [{"drug": {"$eq": drug}}, {"section_field": {"$in": plan.fields}}]},
            )
            if res and res[0][1] > best:
                best, where = res[0][1], f"{res[0][0].metadata['drug']} / {res[0][0].metadata['section']}"
        return best, where
    fields = sorted({f for i in intents for f in i.fields + i.otc_alternatives})
    res = store.similarity_search_with_relevance_scores(
        question, k=1, filter={"section_field": {"$in": fields}} if fields else None
    )
    return (
        (res[0][1], f"{res[0][0].metadata['drug']} / {res[0][0].metadata['section']}") if res else (0.0, "")
    )


def best_threshold(positives: list[float], negatives: list[float]) -> tuple[float, float]:
    """Threshold with the highest accuracy; ties broken by the widest margin (midpoint)."""
    candidates = sorted(set(positives + negatives))
    cuts = [(a + b) / 2 for a, b in zip(candidates, candidates[1:], strict=False)] or [0.5]
    best_cut, best_key = cuts[0], (-1.0, -1.0)
    for cut in cuts:
        correct = sum(p >= cut for p in positives) + sum(n < cut for n in negatives)
        acc = correct / (len(positives) + len(negatives))
        margin = min([abs(cut - x) for x in positives + negatives])
        if (acc, margin) > best_key:
            best_key, best_cut = (acc, margin), cut
    return round(best_cut, 3), best_key[0]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true", help="write docs/THRESHOLD_CALIBRATION.md")
    args = parser.parse_args()

    store = open_vector_store()
    catalog = DrugCatalog.from_store(store)
    groups = {
        "General relevant (no drug named)": GENERAL_RELEVANT,
        "Irrelevant / out of scope": IRRELEVANT,
        "Drug-named relevant (filtered)": DRUG_RELEVANT,
        "Drug-named, not answered by label (filtered)": DRUG_OFF_LABEL,
        "Validation relevant (held out)": VALIDATION_RELEVANT,
        "Validation irrelevant (held out)": VALIDATION_IRRELEVANT,
    }
    scores = {g: [(q, *top_score(store, catalog, q)) for q in qs] for g, qs in groups.items()}

    gen_pos = [s for _, s, _ in scores["General relevant (no drug named)"]]
    neg = [s for _, s, _ in scores["Irrelevant / out of scope"]]
    drug_pos = [s for _, s, _ in scores["Drug-named relevant (filtered)"]]
    off_label = [s for _, s, _ in scores["Drug-named, not answered by label (filtered)"]]

    general_cut, general_acc = best_threshold(gen_pos, neg)

    lines = [
        f"# Relevance threshold calibration ({date.today().isoformat()})",
        "",
        f"Embedding model: `{config.EMBED_MODEL}` | collection: `{config.COLLECTION_NAME}` | "
        f"score = 1 - cosine distance (top-1 chunk along the pipeline's retrieval path).",
        "",
    ]
    for group, rows in scores.items():
        vals = [s for _, s, _ in rows]
        lines += [
            f"## {group}",
            "",
            f"min {min(vals):.3f} | max {max(vals):.3f} | mean {sum(vals) / len(vals):.3f}",
            "",
            "| score | question | top chunk |",
            "|---|---|---|",
        ]
        lines += [f"| {s:.3f} | {q} | {w} |" for q, s, w in sorted(rows, key=lambda r: -r[1])]
        lines.append("")
    val_pos = [s for _, s, _ in scores["Validation relevant (held out)"]]
    val_neg = [s for _, s, _ in scores["Validation irrelevant (held out)"]]
    cfg = config.RELEVANCE_THRESHOLD
    val_correct = sum(p >= cfg for p in val_pos) + sum(n < cfg for n in val_neg)
    all_pos, all_neg = gen_pos + val_pos, neg + val_neg
    lines += [
        "## Result",
        "",
        f"* Configured thresholds: RELEVANCE_THRESHOLD={cfg}, "
        f"FILTERED_RELEVANCE_THRESHOLD={config.FILTERED_RELEVANCE_THRESHOLD}.",
        f"* Held-out validation at {cfg}: {val_correct}/{len(val_pos) + len(val_neg)} correct.",
        (
            f"* All general questions: lowest relevant {min(all_pos):.3f}, highest irrelevant "
            f"{max(all_neg):.3f}."
        ),
        f"* Unfiltered threshold (general relevant vs irrelevant): **{general_cut}**, "
        f"accuracy {general_acc:.0%} on {len(gen_pos) + len(neg)} questions.",
        f"* Drug-named relevant questions: min {min(drug_pos):.3f}. "
        f"Off-label drug questions: {min(off_label):.3f}-{max(off_label):.3f}.",
        "",
    ]
    report = "\n".join(lines)
    print(report)
    if args.write:
        out = Path(__file__).resolve().parents[1] / "docs" / "THRESHOLD_CALIBRATION.md"
        out.write_text(report, encoding="utf-8")
        print(f"Written to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
