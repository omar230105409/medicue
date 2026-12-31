# Relevance threshold calibration (2026-12-26)

Embedding model: `nomic-embed-text` | collection: `medical_labels` | score = 1 - cosine distance (top-1 chunk along the pipeline's retrieval path).

## General relevant (no drug named)

min 0.679 | max 0.825 | mean 0.755

| score | question | top chunk |
|---|---|---|
| 0.825 | What are the risks of NSAIDs for the stomach? | diclofenac / Boxed Warning |
| 0.821 | What are the side effects of statins? | atorvastatin / Adverse Reactions (Side Effects) |
| 0.796 | What drugs are used to treat high blood pressure? | amlodipine / Indications and Usage |
| 0.793 | What is the usual starting dose of insulin? | insulin glargine / Dosage and Administration |
| 0.792 | Which medicine treats hypothyroidism? | levothyroxine / Indications and Usage |
| 0.790 | What can cause lactic acidosis? | metformin / Boxed Warning |
| 0.773 | Which drugs increase the risk of bleeding? | warfarin / Boxed Warning |
| 0.765 | Which medicines can cause muscle pain or rhabdomyolysis? | atorvastatin / Warnings and Precautions |
| 0.757 | Which medication is used to treat type 2 diabetes? | metformin / Indications and Usage |
| 0.748 | What medication lowers blood sugar? | insulin glargine / Drug Interactions |
| 0.747 | What is used to relieve allergy symptoms like sneezing? | loratadine / Indications and Usage |
| 0.742 | What drugs can cause a dry cough? | losartan / Adverse Reactions (Side Effects) |
| 0.738 | Which painkiller can cause liver damage? | ibuprofen / Precautions |
| 0.736 | Which antibiotic is used for urinary tract infections? | amoxicillin / Indications and Usage |
| 0.736 | What drugs are used for high cholesterol? | atorvastatin / Indications and Usage |
| 0.729 | Which drug reduces stomach acid? | omeprazole / Drug Interactions |
| 0.723 | Which medication is used for heartburn? | omeprazole / Indications and Usage |
| 0.721 | What drug is used to prevent blood clots? | losartan / Indications and Usage |
| 0.694 | Which antibiotics can cause tendon rupture? | azithromycin / Warnings and Precautions |
| 0.679 | What medication is used for an asthma attack? | albuterol / Indications and Usage |

## Irrelevant / out of scope

min 0.453 | max 0.652 | mean 0.530

| score | question | top chunk |
|---|---|---|
| 0.652 | How long does a broken arm take to heal? | omeprazole / Dosage and Administration |
| 0.604 | How many hours of sleep do adults need? | aspirin / Dosage and Administration |
| 0.580 | How do I reduce stress at work? | albuterol / Drug Interactions |
| 0.567 | What is a healthy BMI? | insulin glargine / Warnings and Precautions |
| 0.565 | Give me a recipe for chocolate cake. | aspirin / Ask a Doctor or Pharmacist Before Use (OTC label) |
| 0.555 | What are good exercises for back strength? | albuterol / Indications and Usage |
| 0.549 | Translate hello into Spanish. | aspirin / Indications and Usage |
| 0.543 | How do I fix a flat bicycle tire? | omeprazole / Dosage and Administration |
| 0.541 | Recommend a good movie for tonight. | losartan / Dosage and Administration |
| 0.540 | How can I learn to play guitar? | omeprazole / Dosage and Administration |
| 0.536 | What will the weather be like tomorrow? | ibuprofen / Warnings |
| 0.529 | Tell me a joke. | amoxicillin / Indications and Usage |
| 0.508 | How do I write a for loop in Python? | losartan / Dosage and Administration |
| 0.507 | How do airplanes fly? | aspirin / Dosage and Administration |
| 0.499 | What is the meaning of life? | lisinopril / Boxed Warning |
| 0.476 | What is the capital of France? | ciprofloxacin / Precautions |
| 0.474 | What is the stock price of Apple? | metformin / Warnings and Precautions |
| 0.466 | How tall is Mount Everest? | prednisolone / Precautions |
| 0.465 | What is the best smartphone to buy? | prednisolone / Indications and Usage |
| 0.453 | Who won the 2022 World Cup? | atorvastatin / Indications and Usage |

## Drug-named relevant (filtered)

min 0.729 | max 0.876 | mean 0.820

| score | question | top chunk |
|---|---|---|
| 0.876 | What are the side effects of Ibuprofen? | ibuprofen / Adverse Reactions (Side Effects) |
| 0.868 | What is azithromycin indicated for? | azithromycin / Indications and Usage |
| 0.868 | What are the side effects of amlodipine? | amlodipine / Adverse Reactions (Side Effects) |
| 0.864 | What drugs interact with warfarin? | warfarin / Drug Interactions |
| 0.862 | What are the adverse reactions of losartan? | losartan / Adverse Reactions (Side Effects) |
| 0.835 | What is omeprazole used for? | omeprazole / Indications and Usage |
| 0.828 | How should levothyroxine be taken? | levothyroxine / Dosage and Administration |
| 0.822 | What is the dosage of warfarin? | warfarin / Dosage and Administration |
| 0.819 | What are the warnings for acetaminophen? | acetaminophen / Warnings and Precautions |
| 0.802 | What does the drug label say about Amoxicillin interactions? | amoxicillin / Drug Interactions |
| 0.786 | Who should not take lisinopril? | lisinopril / Contraindications |
| 0.782 | What are the warnings for ciprofloxacin? | ciprofloxacin / Precautions |
| 0.781 | What is Metformin used for? | metformin / Indications and Usage |
| 0.776 | What are the warnings for Atorvastatin? | atorvastatin / Warnings and Precautions |
| 0.729 | What are the contraindications of Aspirin? | aspirin / Do Not Use (OTC label) |

## Drug-named, not answered by label (filtered)

min 0.662 | max 0.711 | mean 0.685

| score | question | top chunk |
|---|---|---|
| 0.711 | How much does atorvastatin cost? | atorvastatin / Dosage and Administration |
| 0.697 | What color is the amoxicillin box? | amoxicillin / Adverse Reactions (Side Effects) |
| 0.687 | Is ibuprofen popular in France? | ibuprofen / Warnings |
| 0.670 | Who invented metformin? | metformin / Warnings and Precautions |
| 0.662 | Which company makes warfarin and where is it headquartered? | warfarin / Indications and Usage |

## Validation relevant (held out)

min 0.685 | max 0.807 | mean 0.748

| score | question | top chunk |
|---|---|---|
| 0.807 | Which medications can affect kidney function? | ibuprofen / Warnings |
| 0.793 | What are common side effects of antibiotics? | amoxicillin / Adverse Reactions (Side Effects) |
| 0.786 | What medication is used for angina? | amlodipine / Indications and Usage |
| 0.782 | What drugs can cause low blood sugar? | insulin glargine / Drug Interactions |
| 0.773 | What medicine is prescribed for an underactive thyroid? | levothyroxine / Indications and Usage |
| 0.769 | Which drugs can cause stomach bleeding? | aspirin / Stop Use and Ask a Doctor (OTC label) |
| 0.765 | Which drugs should be avoided in pregnancy? | lisinopril / Boxed Warning |
| 0.756 | What lowers LDL cholesterol? | atorvastatin / Indications and Usage |
| 0.742 | Which medicine treats hay fever? | loratadine / Indications and Usage |
| 0.726 | What is the risk of liver injury with pain relievers? | ibuprofen / Precautions |
| 0.721 | Which drugs can cause dizziness? | lisinopril / Drug Interactions |
| 0.709 | Which medication is used for inflammation and swelling? | ibuprofen / Indications and Usage |
| 0.704 | Which medicine relieves fever and headache? | loratadine / Indications and Usage |
| 0.700 | What drug relaxes the airways? | albuterol / Drug Interactions |
| 0.685 | What treats bacterial pneumonia? | amoxicillin / Indications and Usage |

## Validation irrelevant (held out)

min 0.473 | max 0.672 | mean 0.560

| score | question | top chunk |
|---|---|---|
| 0.672 | How much water should I drink per day? | aspirin / Dosage and Administration |
| 0.650 | What are the symptoms of a cold? | aspirin / Stop Use and Ask a Doctor (OTC label) |
| 0.641 | How do I treat a sunburn? | omeprazole / Indications and Usage |
| 0.634 | What causes headaches? | aspirin / Warnings |
| 0.596 | How do vaccines work? | amoxicillin / Indications and Usage |
| 0.580 | Is coffee healthy? | ibuprofen / Precautions |
| 0.542 | How do I bake bread? | omeprazole / Dosage and Administration |
| 0.541 | How do I change my car's oil? | albuterol / Dosage and Administration |
| 0.535 | How do I cook rice? | omeprazole / Dosage and Administration |
| 0.531 | How do I start running? | aspirin / Ask a Doctor Before Use (OTC label) |
| 0.518 | Write me a poem about the sea. | aspirin / Ask a Doctor Before Use (OTC label) |
| 0.513 | What is quantum computing? | azithromycin / Warnings and Precautions |
| 0.499 | Who is the president of the United States? | omeprazole / Contraindications |
| 0.481 | What's the population of Egypt? | insulin glargine / Adverse Reactions (Side Effects) |
| 0.473 | Best places to visit in Italy? | omeprazole / Warnings and Precautions |

## Result

* Configured thresholds: RELEVANCE_THRESHOLD=0.67, FILTERED_RELEVANCE_THRESHOLD=0.67.
* Held-out validation at 0.67: 29/30 correct.
* All general questions: lowest relevant 0.679, highest irrelevant 0.672.
* Unfiltered threshold (general relevant vs irrelevant): **0.666**, accuracy 100% on 40 questions.
* Drug-named relevant questions: min 0.729. Off-label drug questions: 0.662-0.711.

## Relative margin for questions naming no drug (added in Phase 8)

Testing found the model inventing claims about drugs whose chunks only just passed the
threshold ("Omeprazole: not indicated for treating hypothyroidism" for *Which medicine
treats hypothyroidism?*, where omeprazole/loratadine scored 0.100/0.121 below
levothyroxine). Measured on the 34 general calibration + validation questions, every
relevant chunk was within **0.083** of the top chunk, so chunks more than
`GENERAL_SCORE_MARGIN = 0.09` below the best match are now dropped. Only the two
hypothyroidism intruders were affected.
