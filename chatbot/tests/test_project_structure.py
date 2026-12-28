"""Phase 1 checks: configuration is consistent and the original demo is preserved."""

from pathlib import Path

import config

ROOT = Path(__file__).resolve().parents[1]
REQUIRED_DRUGS = {
    "metformin",
    "ibuprofen",
    "aspirin",
    "amoxicillin",
    "atorvastatin",
    "warfarin",
    "omeprazole",
}


def test_models_match_project_spec():
    assert config.LLM_MODEL == "llama3.2"
    assert config.EMBED_MODEL == "nomic-embed-text"


def test_rag_settings_are_sane():
    assert config.TOP_K == 4
    assert 0 < config.CHUNK_OVERLAP < config.CHUNK_SIZE
    assert 0.0 <= config.RELEVANCE_THRESHOLD < 1.0


def test_required_drugs_are_ingested():
    assert set(config.DRUGS) >= REQUIRED_DRUGS
    assert len(config.DRUGS) == len(set(config.DRUGS)), "duplicate drug names"


def test_core_sections_are_mapped():
    for field in config.CORE_SECTION_FIELDS:
        assert field in config.RX_SECTIONS


def test_no_patch_installers_or_backups():
    assert not list(ROOT.glob("enable_*.py"))
    assert not list(ROOT.glob("*.bak"))


def test_project_layout():
    required = (
        # The structure the project brief asks for.
        "chatbot_ui.py",
        "demo/chatbot_demo.py",
        "demo/demo_api.py",
        "demo/__init__.py",
        "ingest_drugs.py",
        "patient_database.py",
        "rag_pipeline.py",
        "requirements.txt",
        "README.md",
        ".gitignore",
        "assets/logo.png",
        "tests/test_rag.py",
        "tests/test_patient_database.py",
        "tests/test_question_routing.py",
        # Supporting files.
        "pytest.ini",
        "requirements-lock.txt",
        "demo/sample_patients.json",
    )
    for rel in required:
        assert (ROOT / rel).exists(), f"missing {rel}"


def test_readme_documents_the_required_commands():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for cmd in (
        "ollama pull llama3.2",
        "ollama pull nomic-embed-text",
        "pip install -r requirements.txt",
        "python ingest_drugs.py",
        "streamlit run chatbot_ui.py",
    ):
        assert cmd in readme, f"README does not mention: {cmd}"
