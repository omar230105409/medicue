"""
chatbot_demo.py
MediAssist in the terminal: the same assistant as the web UI (FDA-label RAG,
patient database, question routing, safety and privacy rules).

Before running:
    ollama pull llama3.2
    ollama pull nomic-embed-text
    python ingest_drugs.py          # builds ./medical_chroma_db (once)

Run:
    python -m demo.chatbot_demo                              # interactive chat
    python -m demo.chatbot_demo "What is metformin used for?"   # answer one question and exit

Commands in the chat: help, profile, sources, exit
"""

from __future__ import annotations

import re
import sys
from typing import Callable

import config
from errors import MediAssistError
from health import list_ollama_models, load_manifest
from medical_assistant import AssistantResponse, MediAssistant, route_label

EXIT_WORDS = {"exit", "quit", "q", "bye"}
HELP_TEXT = """Ask about a medication or about your own medications. Examples:
  What is Metformin used for?
  What are the side effects of Ibuprofen?
  What medications am I taking?
  What is my medication schedule?
  Can I take ibuprofen with my metformin?
Commands: help · profile (your sample profile) · sources (of the last answer) · exit"""


def use_utf8_output() -> None:
    """Windows consoles default to cp1252, which cannot print the answers' symbols."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def to_terminal(markdown: str) -> str:
    """Make the assistant's Markdown readable as plain text."""
    text = re.sub(r"^#{1,6}\s*(.+)$", lambda m: f"── {m.group(1)} ──", markdown, flags=re.MULTILINE)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)                       # bold
    text = re.sub(r"(?<![\w*])_(.+?)_(?![\w*])", r"\1", text)          # italics
    text = re.sub(r"^>\s?", "  ", text, flags=re.MULTILINE)             # notes
    text = re.sub(r"`([^`]+)`", r"\1", text)
    return text


def format_response(resp: AssistantResponse) -> str:
    _, label = route_label(resp.route, resp.status, resp.mode)
    lines = [f"[{label}]", to_terminal(resp.preview or resp.answer)]
    if resp.fix:
        lines.append(f"How to fix it: {resp.fix}")
    if resp.sources:
        lines.append("Sources:")
        lines += [f"  - {s.title} ({s.url})" for s in resp.sources]
    return "\n".join(lines)


def format_profile(profile: dict) -> str:
    sample = " (SAMPLE DATA, not a real patient)" if profile["is_sample_data"] else ""
    age = f"{profile['age']} years" if profile["age"] is not None else "age not recorded"
    lines = [f"Patient: {profile['name']}, {age}{sample}"]
    for m in profile["medications"]:
        details = ", ".join(x for x in (m["dose"], m["frequency"]) if x) or "details not recorded"
        times = f" at {', '.join(m['times'])}" if m["times"] else ""
        lines.append(f"  - {m['name']}: {details}{times}")
    if not profile["medications"]:
        lines.append("  No medications recorded.")
    return "\n".join(lines)


def system_status() -> str:
    try:
        models = list_ollama_models(timeout=2)
        missing = [m for m in (config.LLM_MODEL, config.EMBED_MODEL) if m not in models]
        ollama = f"missing model(s): {', '.join(missing)}" if missing else "ready"
    except MediAssistError:
        ollama = "not running (drug-label answers unavailable; your profile still works)"
    manifest = load_manifest()
    kb = (f"{manifest['total_chunks']} chunks from OpenFDA" if manifest
          else "not built (run: python ingest_drugs.py)")
    return f"Ollama: {ollama} | Knowledge base: {kb}"


def main(argv: list[str] | None = None,
         input_fn: Callable[[str], str] = input,
         out: Callable[[str], None] = print,
         assistant: MediAssistant | None = None) -> int:
    use_utf8_output()
    argv = sys.argv[1:] if argv is None else argv
    try:
        assistant = assistant or MediAssistant()
    except MediAssistError as exc:
        out(f"MediAssist could not start: {exc.message}")
        if exc.fix:
            out(f"How to fix it: {exc.fix}")
        return 1

    if argv:  # one-shot mode
        resp = assistant.ask(" ".join(argv))
        out(format_response(resp))
        return 1 if resp.status == "error" else 0

    out("MediAssist · AI medication assistant (educational demo)")
    out(config.DISCLAIMER)
    out(system_status())
    out(format_profile(assistant.patient.profile()))
    out("Type 'help' for examples, 'exit' to quit.\n")

    last: AssistantResponse | None = None
    while True:
        try:
            question = input_fn("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            out("")
            break
        command = question.lower()
        if command in EXIT_WORDS:
            break
        if not question:
            continue
        if command == "help":
            out(HELP_TEXT + "\n")
            continue
        if command == "profile":
            out(format_profile(assistant.patient.profile()) + "\n")
            continue
        if command == "sources":
            if last and last.sources:
                out("\n".join(f"  - {s.title} ({s.url})" for s in last.sources) + "\n")
            else:
                out("The last answer had no drug-label sources.\n")
            continue
        last = assistant.ask(question)
        out("\nMediAssist: " + format_response(last) + "\n")
    out("Goodbye. Remember: always check with your doctor or pharmacist.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
