"""Short, conservative, source-backed views; complete label remains in answer.
No free-form clinical generation. Only excerpt selection and a small fixed
vocabulary of meaning-preserving substitutions, with no change to dosage.
"""

from __future__ import annotations

import re


def tidy(text):
    return re.sub(r"\s+", " ", text).strip()


def join_chunks(chunks):
    # Chroma's adjacent chunks overlap. Rejoin only a verified literal overlap.
    joined = ""
    for chunk in chunks:
        chunk = tidy(chunk)
        if not chunk:
            continue
        if not joined:
            joined = chunk
            continue
        cap = min(len(joined), len(chunk), 1500)
        overlap = next((n for n in range(cap, 19, -1) if joined[-n:] == chunk[:n]), 0)
        # A gap is NOT a sentence boundary; do not fuse disconnected text.
        joined += chunk[overlap:] if overlap else "\n\n" + chunk
    return joined


def split_sentences(text):
    # Don't split decimal numbers, initials or section citations. Do not use
    # incomplete last sentences or a fragment across a missing-chunk boundary.
    out = []
    for block in text.split("\n\n"):
        block = re.sub(
            (
                r"^\s*(?:\d+(?:\.\d+)*\s+)?(?:INDICATIONS AND USAGE|ADVERSE REACTIONS|MECHANISM OF "
                r"ACTION)\s*[:.]?\s*"
            ),
            "",
            block,
            flags=re.I,
        )
        # Keep parenthesized numeric label citations attached to the sentence.
        block = re.sub(
            r"\.\s*(\(\s*\d+(?:\.\d+)*(?:\s*,\s*\d+(?:\.\d+)*)*\s*\))\s*(?=[A-Z]|$)", r" \1. ", block
        )
        for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", block):
            sentence = sentence.strip()
            if sentence and sentence[-1] in ".!?" and len(sentence) <= 800:
                out.append(sentence)
    return out


# Exact phrase replacements, not a general-purpose medical paraphraser.
WORDS = (
    (r"\bimprove glycemic control\b", "improve blood sugar control"),
    (r"\badults and pediatric patients 10 years of age and older\b", "adults and children aged 10 and older"),
    (r"\badjunct to diet and exercise\b", "used along with diet and exercise"),
    (r"\bindicated as an used along with\b", "used along with"),
    (r"\bindicated for relief of the signs and symptoms of\b", "used to relieve symptoms of"),
    (r"\bindicated for relief of\b", "used to relieve"),
    (r"\bindicated for the treatment of\b", "used to treat"),
    (r"\bindicated to reduce\b", "used to reduce"),
    (r"\bindicated for\b", "used for"),
    (r"\bprophylaxis of\b", "prevention of"),
    (r"\badult patients\b", "adults"),
    (r"\bpediatric patients from birth and older\b", "children from birth onward"),
    (r"\bprimary dysmenorrhea\b", "primary menstrual pain"),
    (
        (
            r"\bthe enzyme responsible for the conversion of hypoxanthine to xanthine and of xanthine to "
            r"uric acid, the end product of purine metabolism in humans\b"
        ),
        "an enzyme involved in producing uric acid",
    ),
    (r"\banorexia\b", "loss of appetite"),
    (r"\binsomnia\b", "trouble sleeping"),
    (r"\bfatigue\b", "tiredness"),
    (r"\bpeptic ulcer disease\b", "peptic ulcers"),
    (r"\bGI bleeding\b", "gastrointestinal bleeding"),
    (
        (
            r"\bIt reduces the production of uric acid by inhibiting the biochemical reactions immediately "
            r"preceding its formation\b"
        ),
        "It reduces uric acid production by blocking the reactions that form it",
    ),
    (r"\bIt is an inhibitor of xanthine oxidase\b", "It blocks xanthine oxidase"),
)


def plain(sentence):
    for pat, replacement in WORDS:
        sentence = re.sub(pat, replacement, sentence, flags=re.I)
    # Remove only numeric cross-references, not clinical data in parentheses.
    sentence = re.sub(r"\s*\(\s*\d+(?:\.\d+)*(?:\s*,\s*\d+(?:\.\d+)*)*\s*\)", "", sentence)
    sentence = re.sub(r"\s+([.,;:])", r"\1", sentence)
    return sentence.strip()


def bullets(items, escape):
    return "\n".join("- " + escape(x) for x in items)


def dedupe(items):
    seen = set()
    result = []
    for item in items:
        key = re.sub(r"[^a-z0-9]+", " ", item.lower()).strip()
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


def effects_view(text, escape):
    # A complete common-adverse-reaction list in the label's own words.
    # Stop before clinical-trial rates/tables, and don't infer incidence.
    pat = (
        r"\b(?:the )?most common adverse reactions(?: in clinical studies of [a-z0-9 -]{1,90})? (?:are|"
        r"include|were)\s+([a-z ,\-]{8,280}?)(?:\s*\(\s*\d+(?:\.\d+)*\s*\))?\s*\.(?=\s|$)"
    )
    m = re.search(pat, text, flags=re.I)
    if not m:
        # Some labels use a full qualifying sentence followed by 'These include'.
        m = re.search(
            r"\bmost common adverse reactions\b[^.!?]{1,450}\.\s*These include\s+([^.!?]{8,280})\.",
            text,
            re.I,
        )
        if m:
            # This alternative contains an explicit frequency/population
            # qualifier, which must not be dropped. Leave full source visible.
            m = None
    if not m:
        return None
    raw = re.sub(r"\s*\(\s*\d+\.\d+\s*\)\s*$", "", m.group(1)).strip()
    # Only accept a simple named list. Qualifiers, rates, negations etc.
    # remain in the full detailed label, never silently stripped.
    if re.search(
        r"\d|\b(?:not|except|unless|only|if|with|without|after|before|than|versus|placebo|patients|dose|reported|treated|including)\b",
        raw,
        re.I,
    ):
        return None
    parts = [p.strip() for p in re.split(r",\s*(?:and\s+)?|\s+and\s+", raw) if p.strip()]
    if not (2 <= len(parts) <= 12 and all(re.fullmatch(r"[A-Za-z][A-Za-z -]{1,48}", p) for p in parts)):
        return None
    common = ", ".join(plain(p) for p in parts)
    result = "**Common side effects listed in the label:**\n\n" + escape(common[0].upper() + common[1:]) + "."
    serious = re.search(
        (
            r"following serious adverse reactions are described[^:]{0,120}:\s*(.*?)\b(?:most common adverse "
            r"reactions|to report|clinical trials experience)\b"
        ),
        text,
        re.I | re.S,
    )
    if serious:
        # These are section headings, not invented diagnoses or frequency.
        categories = re.findall(r"([A-Za-z][A-Za-z ,:-]{2,100}?)\s*\[see[^\]]+\]", serious.group(1), re.I)
        if categories:
            result += (
                "\n\n**Serious reactions covered in the label:**\n\n"
                + escape("; ".join(plain(t.strip()) for t in dedupe(categories)))
                + "."
            )
    return result


def uses_view(text, escape):
    text = re.sub(r"^\s*(?:\d+\s+)?INDICATIONS AND USAGE\s*[:.]?\s*", "", text, flags=re.I)
    # A numbered overview may repeat itself below as full subsections.
    # Keep overview as an intact list with all qualifiers, not just first use.
    overview = re.search(r"^(.{5,280}?)\bindicated\s*:\s*(.+?)(?=\s+1\.1\s+[A-Z]|$)", text, re.I | re.S)
    if overview:
        items = re.split(r"\s+\(\s*1\.\d+(?:\s*,\s*1\.\d+)*\s*\)\s*", overview.group(2))
        items = [plain(x.rstrip(". ") + ".") for x in items if x.strip()]
        items = [x[0].upper() + x[1:] for x in items if x]
        if 1 <= len(items) <= 8 and sum(len(i) for i in items) <= 1500:
            return "**Uses listed in the label:**\n\n" + bullets(items, escape)
    all_sents = split_sentences(text)
    # Preserve explicitly stated limitations. If they cannot fit, avoid
    # presenting a selective uses list as a complete explanation.
    relevant = [
        s
        for s in all_sents
        if re.search(
            (
                r"\b(?:indicated|used for|used to|relief of|not recommended|not established|have not been "
                r"conducted|limitations? of use)\b"
            ),
            s,
            re.I,
        )
    ]
    if not relevant:
        return None
    # Avoid redundant repeat of a first indication (e.g. 'are a biguanide indicated...').
    chosen = []
    for s in relevant:
        if re.search(r"\bare a [a-z-]+ indicated\b", s, re.I):
            alt = re.sub(r"\bare a [a-z-]+ indicated\b", "are indicated", s, flags=re.I)
            if any(plain(alt).rstrip(".").lower() == plain(x).rstrip(".").lower() for x in chosen):
                continue
        chosen.append(s)
    chosen = dedupe([plain(s) for s in chosen])
    if len(chosen) > 7 or sum(len(s) for s in chosen) > 1400:
        return None
    return "**Uses listed in the label:**\n\n" + bullets(chosen, escape)


def mechanism_view(text, escape):
    sents = split_sentences(text)
    hits = [
        s
        for s in sents
        if re.search(
            (
                r"\b(?:inhibits?|inhibitor of|blocks?|reduces? the production of|acts by|works by|binds? to|"
                r"activates?)\b"
            ),
            s,
            re.I,
        )
    ]
    if not hits:
        return None
    # Prefer the effect and mechanism, but never extract partial sentences.
    chosen = dedupe([plain(s) for s in hits[:2]])
    if sum(len(x) for x in chosen) > 700:
        return None
    return "**How it works:**\n\n" + "\n\n".join(escape(x) for x in chosen)


def build_clear_preview(topic, sections, generic, escape, stored=False):
    # Raw evidence passed before Markdown formatting; it stays unchanged.
    if not sections:
        return None
    texts = [join_chunks(raw) if isinstance(raw, list) else tidy(raw) for _, raw in sections]
    text = "\n\n".join(texts)
    if topic == "mechanism":
        # Prefer the exact mechanism section, not repeated clinical pharmacology.
        exact = next(
            (t for (title, _), t in zip(sections, texts, strict=False) if "mechanism" in title.lower()), None
        )
        if exact:
            text = exact
    try:
        view = {"uses": uses_view, "effects": effects_view, "mechanism": mechanism_view}.get(topic)
        short = view(text, escape) if view else None
    except (ValueError, TypeError):
        short = None
    if not short:
        # For an unusually formatted label, a fully intact short section is
        # preferable to an unreliable generated summary. For uses/effects/
        # mechanism, selected complete relevant sentences can be shown as
        # excerpts (not a complete result or an answer about a specific risk).
        complete = split_sentences(text)
        triggers = {
            "uses": r"\b(?:indicated|used for|treatment|relief)\b",
            "effects": r"\b(?:adverse reactions?|side effects?)\b",
            "mechanism": r"\b(?:acts|inhibits|binds|mechanism|works)\b",
        }
        cue = triggers.get(topic)
        selected = [
            x
            for x in complete
            if cue
            and re.search(cue, x, re.I)
            and not re.search(r"\b(?:table|clinical trial rates|per cent|placebo)\b|\d+\s*%", x, re.I)
        ]
        if selected and sum(len(x) for x in selected[:2]) <= 600:
            short = "**Selected label information:**\n\n" + bullets([plain(x) for x in selected[:2]], escape)
        elif len(text) <= 450 and complete and tidy(" ".join(complete)) == tidy(text):
            short = "**Label information:**\n\n" + escape(text)
        else:
            # No arbitrary chopping, inferred safety or model-created claims.
            short = (
                "I found the relevant source section. Open **Read source details** below to see the "
                "information with its conditions and warnings."
            )
    source = "Stored FDA label excerpts" if stored else "US product label from OpenFDA"
    return (
        f"**{escape(generic.title())}**\n\n"
        + short
        + f"\n\n_Source: {source}. Short view, not a complete label or a personal treatment recommendation._"
    )


def format_label_text(raw, escape):
    """Change whitespace only; do not omit, replace or paraphrase clinical text."""
    formatted = re.sub(r"\s*•\s*", "\n\n• ", raw)
    formatted = re.sub(r"\s+(?=Limitations of Use\b)", "\n\n", formatted, flags=re.I)
    formatted = re.sub(r"\n{3,}", "\n\n", formatted).strip()
    if re.sub(r"\s+", "", formatted) != re.sub(r"\s+", "", raw):
        formatted = raw
    return escape(formatted)
