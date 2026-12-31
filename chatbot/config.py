"""
config.py
Central configuration for MediAssist.
"""

from __future__ import annotations

import os
from pathlib import Path


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return default


# ==================== Paths ====================

PROJECT_DIR = Path(__file__).resolve().parent

DB_DIR = Path(os.getenv("MEDIASSIST_DB_DIR", PROJECT_DIR / "medical_chroma_db"))

MANIFEST_PATH = DB_DIR / "ingestion_manifest.json"

PATIENT_DATA_PATH = Path(os.getenv("MEDIASSIST_PATIENT_DATA", PROJECT_DIR / "demo" / "sample_patients.json"))

DEFAULT_PATIENT_ID = os.getenv("MEDIASSIST_PATIENT_ID", "P001")

ASSETS_DIR = PROJECT_DIR / "assets"
LOGO_PATH = ASSETS_DIR / "logo.png"

COLLECTION_NAME = os.getenv("MEDIASSIST_COLLECTION", "medical_labels")


# ==================== Ollama / Models ====================

OLLAMA_BASE_URL = os.getenv("OLLAMA_HOST", "http://localhost:11434")

LLM_MODEL = os.getenv("MEDIASSIST_LLM_MODEL", "llama3.2")

EMBED_MODEL = os.getenv("MEDIASSIST_EMBED_MODEL", "nomic-embed-text")

LLM_TEMPERATURE = _env_float("MEDIASSIST_LLM_TEMPERATURE", 0.0)

LLM_TIMEOUT_SECONDS = _env_int("MEDIASSIST_LLM_TIMEOUT", 120)

OLLAMA_KEEP_ALIVE_SECONDS = _env_int("MEDIASSIST_KEEP_ALIVE", 1800)

EMBED_DOCUMENT_PREFIX = "search_document: "
EMBED_QUERY_PREFIX = "search_query: "


# ==================== RAG ====================

CHUNK_SIZE = _env_int("MEDIASSIST_CHUNK_SIZE", 1000)

CHUNK_OVERLAP = _env_int("MEDIASSIST_CHUNK_OVERLAP", 150)

MIN_CHUNK_CHARS = _env_int("MEDIASSIST_MIN_CHUNK_CHARS", 80)

TOP_K = _env_int("MEDIASSIST_TOP_K", 4)

RELEVANCE_THRESHOLD = _env_float("MEDIASSIST_RELEVANCE_THRESHOLD", 0.67)

FILTERED_RELEVANCE_THRESHOLD = _env_float("MEDIASSIST_FILTERED_RELEVANCE_THRESHOLD", 0.67)

GENERAL_SCORE_MARGIN = _env_float("MEDIASSIST_GENERAL_SCORE_MARGIN", 0.09)

EMBED_BATCH_SIZE = _env_int("MEDIASSIST_EMBED_BATCH", 16)


# ==================== OpenFDA ====================

OPENFDA_URL = "https://api.fda.gov/drug/label.json"

OPENFDA_API_KEY = os.getenv("OPENFDA_API_KEY")

OPENFDA_TIMEOUT_SECONDS = _env_int("OPENFDA_TIMEOUT", 30)

OPENFDA_MAX_RETRIES = _env_int("OPENFDA_MAX_RETRIES", 3)

OPENFDA_CANDIDATE_LIMIT = 100
OPENFDA_REQUEST_DELAY = 0.3

DAILYMED_SETID_URL = "https://dailymed.nlm.nih.gov/dailymed/lookup.cfm?setid={set_id}"

# Stored labels that must never be used for an answer (checked against OpenFDA, December 2026).
# "melatonin" is GUNA-VIRUS, a product with 12 ingredients. The others are injections, eye drops or
# a skin solution: their uses, doses and side effects are not those of the tablets.
EXCLUDED_LABELS = {
    "53e741c4-8897-71f3-e063-6394a90a751d",  # melatonin: multi-ingredient product
    "1c8fef8f-2ff5-4bea-bccb-90c2c8544c21",  # acetaminophen: injection
    "573770f6-b76e-f6ba-e063-6294a90aa54d",  # cetirizine: injection
    "0230000a-7549-4547-bd73-4dd57fae9c6b",  # ciprofloxacin: eye drops
    "31b56330-6870-48b7-a8c4-0639e0766b25",  # diclofenac: skin solution
    "7ecaa5af-d186-4380-b105-e7e528f75cc7",  # furosemide: injection
}

# Sold as a food supplement: there is no single-ingredient US drug label to answer from.
NO_LABEL_DRUGS = {"melatonin"}


# ==================== Drug Knowledge Base ====================

DRUGS = [
    # Original drugs
    "acetaminophen",
    "ibuprofen",
    "aspirin",
    "metformin",
    "amoxicillin",
    "omeprazole",
    "atorvastatin",
    "amlodipine",
    "lisinopril",
    "losartan",
    "azithromycin",
    "ciprofloxacin",
    "cetirizine",
    "loratadine",
    "diclofenac",
    "warfarin",
    "insulin glargine",
    "levothyroxine",
    "prednisolone",
    "albuterol",
    # NEW: Additional drugs
    "ketoprofen",
    "naproxen",
    "pantoprazole",
    "doxycycline",
    "fluconazole",
    "metronidazole",
    "donepezil",
    "memantine",
    "rivastigmine",
    "galantamine",
    "bisoprolol",
    "clopidogrel",
    "furosemide",
    "simvastatin",
    "rosuvastatin",
    "gabapentin",
    "pregabalin",
    "vitamin d",
    "folic acid",
]


# ==================== Prescription Label Sections ====================

RX_SECTIONS = {
    "indications_and_usage": "Indications and Usage",
    "dosage_and_administration": "Dosage and Administration",
    "boxed_warning": "Boxed Warning",
    "warnings": "Warnings",
    "warnings_and_cautions": "Warnings and Precautions",
    "precautions": "Precautions",
    "adverse_reactions": "Adverse Reactions (Side Effects)",
    "drug_interactions": "Drug Interactions",
    "contraindications": "Contraindications",
}


# ==================== OTC Label Sections ====================

OTC_SECTIONS = {
    "purpose": "Purpose (OTC label)",
    "do_not_use": "Do Not Use (OTC label)",
    "ask_doctor": "Ask a Doctor Before Use (OTC label)",
    "ask_doctor_or_pharmacist": "Ask a Doctor or Pharmacist Before Use (OTC label)",
    "when_using": "When Using This Product (OTC label)",
    "stop_use": "Stop Use and Ask a Doctor (OTC label)",
    "pregnancy_or_breast_feeding": "Pregnancy or Breast-Feeding (OTC label)",
}


CORE_SECTION_FIELDS = [
    "indications_and_usage",
    "dosage_and_administration",
    "warnings",
    "adverse_reactions",
    "drug_interactions",
    "contraindications",
]


# ==================== Drug Name Recognition ====================

DRUG_ALIASES = {
    "tylenol": "acetaminophen",
    "paracetamol": "acetaminophen",
    "panadol": "acetaminophen",
    "advil": "ibuprofen",
    "motrin": "ibuprofen",
    "nurofen": "ibuprofen",
    "bayer": "aspirin",
    "acetylsalicylic acid": "aspirin",
    "asa": "aspirin",
    "glucophage": "metformin",
    "amoxil": "amoxicillin",
    "prilosec": "omeprazole",
    "losec": "omeprazole",
    "lipitor": "atorvastatin",
    "norvasc": "amlodipine",
    "zestril": "lisinopril",
    "prinivil": "lisinopril",
    "cozaar": "losartan",
    "zithromax": "azithromycin",
    "z-pak": "azithromycin",
    "cipro": "ciprofloxacin",
    "zyrtec": "cetirizine",
    "claritin": "loratadine",
    "voltaren": "diclofenac",
    "cataflam": "diclofenac",
    "coumadin": "warfarin",
    "jantoven": "warfarin",
    "lantus": "insulin glargine",
    "basaglar": "insulin glargine",
    "toujeo": "insulin glargine",
    "synthroid": "levothyroxine",
    "levoxyl": "levothyroxine",
    "euthyrox": "levothyroxine",
    "ventolin": "albuterol",
    "proair": "albuterol",
    "salbutamol": "albuterol",
}


# ==================== Drug Classes ====================

DRUG_CLASS_TERMS = {
    "statin",
    "statins",
    "antibiotic",
    "antibiotics",
    "nsaid",
    "nsaids",
    "painkiller",
    "painkillers",
    "pain reliever",
    "pain relievers",
    "blood thinner",
    "blood thinners",
    "anticoagulant",
    "anticoagulants",
    "antihistamine",
    "antihistamines",
    "beta blocker",
    "beta blockers",
    "ace inhibitor",
    "ace inhibitors",
    "steroid",
    "steroids",
    "corticosteroid",
    "corticosteroids",
    "insulin",
    "proton pump inhibitor",
    "ppi",
    "ppis",
    "diuretic",
    "diuretics",
    "antidepressant",
    "antidepressants",
    "vaccine",
    "vaccines",
}


# ==================== Unsupported Drug Recognition ====================

UNSUPPORTED_DRUG_LEXICON = {
    "melatonin",
    "simvastatin",
    "rosuvastatin",
    "pravastatin",
    "lovastatin",
    "ezetimibe",
    "metoprolol",
    "atenolol",
    "propranolol",
    "carvedilol",
    "bisoprolol",
    "enalapril",
    "ramipril",
    "captopril",
    "valsartan",
    "irbesartan",
    "candesartan",
    "olmesartan",
    "hydrochlorothiazide",
    "furosemide",
    "spironolactone",
    "chlorthalidone",
    "nifedipine",
    "diltiazem",
    "verapamil",
    "clopidogrel",
    "apixaban",
    "rivaroxaban",
    "dabigatran",
    "heparin",
    "enoxaparin",
    "digoxin",
    "nitroglycerin",
    "glipizide",
    "glimepiride",
    "glyburide",
    "sitagliptin",
    "empagliflozin",
    "dapagliflozin",
    "pioglitazone",
    "semaglutide",
    "liraglutide",
    "dulaglutide",
    "tirzepatide",
    "insulin lispro",
    "insulin aspart",
    "naproxen",
    "celecoxib",
    "meloxicam",
    "tramadol",
    "codeine",
    "oxycodone",
    "morphine",
    "hydrocodone",
    "fentanyl",
    "gabapentin",
    "pregabalin",
    "pantoprazole",
    "esomeprazole",
    "lansoprazole",
    "famotidine",
    "ranitidine",
    "ondansetron",
    "metoclopramide",
    "loperamide",
    "cephalexin",
    "doxycycline",
    "clarithromycin",
    "penicillin",
    "levofloxacin",
    "metronidazole",
    "nitrofurantoin",
    "trimethoprim",
    "sulfamethoxazole",
    "clindamycin",
    "fluconazole",
    "acyclovir",
    "valacyclovir",
    "oseltamivir",
    "sertraline",
    "fluoxetine",
    "citalopram",
    "escitalopram",
    "paroxetine",
    "venlafaxine",
    "duloxetine",
    "bupropion",
    "trazodone",
    "mirtazapine",
    "amitriptyline",
    "alprazolam",
    "lorazepam",
    "diazepam",
    "clonazepam",
    "zolpidem",
    "quetiapine",
    "olanzapine",
    "risperidone",
    "aripiprazole",
    "lithium",
    "lamotrigine",
    "levetiracetam",
    "valproate",
    "carbamazepine",
    "phenytoin",
    "topiramate",
    "methylphenidate",
    "amphetamine",
    "montelukast",
    "fluticasone",
    "budesonide",
    "tiotropium",
    "salmeterol",
    "fexofenadine",
    "diphenhydramine",
    "hydroxyzine",
    "pseudoephedrine",
    "prednisone",
    "dexamethasone",
    "hydrocortisone",
    "methylprednisolone",
    "allopurinol",
    "colchicine",
    "methotrexate",
    "hydroxychloroquine",
    "tamsulosin",
    "finasteride",
    "sildenafil",
    "tadalafil",
    "alendronate",
    "estradiol",
    "progesterone",
    "testosterone",
    "isotretinoin",
    "tretinoin",
    "ivermectin",
    "albendazole",
}


# ==================== Drug Name Suffixes ====================

DRUG_NAME_SUFFIXES = (
    "statin",
    "pril",
    "sartan",
    "olol",
    "dipine",
    "prazole",
    "tidine",
    "mycin",
    "cillin",
    "floxacin",
    "cycline",
    "azole",
    "vir",
    "mab",
    "tinib",
    "gliptin",
    "gliflozin",
    "glutide",
    "profen",
    "oxetine",
    "pram",
    "triptan",
    "azepam",
    "zolam",
    "semide",
    "thiazide",
    "parin",
    "xaban",
    "gatran",
    "afil",
    "dronate",
    "zosin",
    "lukast",
    "setron",
    "caine",
    "barbital",
    "tropium",
    "terol",
    "sone",
    "olone",
)


# ==================== Safety / UI ====================

DISCLAIMER = (
    "MediAssist is an educational demo. It provides general "
    "information from official drug labels and is not medical "
    "advice. Always consult your doctor or pharmacist before "
    "making any decision about your medication."
)

MAX_QUESTION_CHARS = 1000


# ==================== Arabic Language Settings ====================

GENERATE_ARABIC_ANSWERS = os.getenv("MEDIASSIST_ARABIC_ANSWERS", "0") == "1"

ARABIC_ENGLISH_NOTE = (
    "تمت ترجمة سؤالك إلى الإنجليزية للبحث في نشرات الأدوية. "
    "الإجابة مكتوبة بالإنجليزية لأن النموذج المحلي "
    "لا يكتب المعلومات الطبية بالعربية بدقة كافية."
)
