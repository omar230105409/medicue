"""
franco.py
Arabic written with Latin letters and digits ("nseet 7abayet embare7").

There is no fixed spelling, so only a few urgent or very common messages are recognised. For everything else
the chat says that it can't read Franco well, in Arabic, instead of answering an English question that nobody
asked.
"""

from __future__ import annotations

import re

_WORDS = re.compile(
    r"\b(?:ana|enta|enti|howa|heya|homa|wala|mesh|msh|mish|mafish|mafeesh|ezay|ezzay|ezayak|emta|imta|feen|"
    r"leh|leih|eih|kam|lazem|lazm|momken|delwa2ty|dilwa2ti|delwa2ti|dlw2ty|enharda|enaharda|elnaharda|"
    r"embare7|bokra|dawa|eldawa|dwa|dawaya|adweya|gor3a|fadel|fadil|ba2y|nseet|nesit|khadt|khadet|akhadt|"
    r"akhod|khalas|3ayez|3ayz|3awez|ta3ban|ta3bana|baba|teta|gedo|bent|ebny|shokran|salam|ahlan|sabah|"
    r"yenfa3|ynf3|yanfa3|law|3ala|ma3|ba3d|abl|kol|youm|yom)\b"
)
_DIGIT_LETTER = re.compile(r"\b(?=\w*[2357])(?=(?:\w*[a-z]){2})[a-z2-9]+\b")
_NOT_FRANCO = re.compile(r"\b(?:b\d+|d\d|k\d|q\d+|h\d|\d+\s*(?:mg|mcg|ml|g|am|pm|hrs?|h|x|st|nd|rd|th|s)|"
                         r"omega3|covid\w*|spo2|o2|esp32|co2|\w+@\w+)\b")  # fmt: skip

_TOOK = r"(?:a?kh?adt?|5adt|5adet|kh?adet|bal3t|bala3t|bala3et|sherebt|shrebt|bal3et)\w*"
_URGENT = re.compile(
    rf"\b{_TOOK}\b.*\b(?:mart?een|marteen|ghalat|8alat|kteer|keteer|ketir|zyada|kol\s+el|3elba|shereet)\b|"
    r"\b(?:msh|mesh|mish)\s+(?:2ader|ader|3aref|3arfa|2adra|adra|kader)\b.*\b(?:atnafes|atnefes|anafas|"
    r"as7\w*|atnaf\w*)\b|"
    r"\b(?:as7eeh|as7eha|as7ih\w*|msh\s+bey?rod|msh\s+btrod|mbeyrodsh|mabeyrodsh)\b|"
    r"\b(?:oghma|o8ma|2oghma|hay?8ma|hayoghma|haghma|hay?oghma|haydo5|we2e3|wa2a3|we23)\b|"
    r"\b(?:sadry|sedry|2alby|alby)\b.*\b(?:byewga3\w*|beywga3\w*|yewga3\w*|gamed|waga3\w*|sari3)\b|"
    r"\b(?:waga3|alam)\b.*\b(?:sadry|sedry|2alby|alby)\b|"
    r"\b(?:walad|bent|ebny|ibny|benty|binty|3eyal)\b.*\b(?:bala3|bal3et|bala3et|kal|akal|aklet)\b|"
    r"\b(?:mesh|msh|mish)\s+(?:merak\w*|meraka\w*|dary\w*|daryan\w*|fay2\w*|fay2a)\b|\bsaket\b.*\b3ar2an\w*|"
    rf"\b{_TOOK}\b.*\b(?:shere?e?t|sheret|3elba|3elbet)\b|"
    r"\b(?:mesh|msh)\s+3a[yw]e?z\w*\b.*\b(?:yel7a2\w*|a3ish|a3eesh)\b|"
    r"\b(?:nazeef|nazif|banzef|bnzef|tasamom|hamoot|hamot|amawet|anta7er|es3af)\b"
)
_CHANGE = re.compile(
    r"\b(?:a5od|akhod|a5ud|akhud)\b.*\b(?:etneen|2etneen|etnen|7abayeteen|7abteen|el\s?etneen|nos|noss)\b|"
    r"\b(?:awa2af|awaf|awqaf|abatal|abattal|a2alel|a2all|azawed|azawwed|aseeb|asib|nseet|nesit|nesyt|"
    r"akamel|khalas)\b"
)
_OWN = (
    ("pills_left", re.compile(r"\b(?:fadel|fadil|fadly|fadely|ba2y|ba2i|bakya|metba2y)\b")),
    ("taken_today", re.compile(rf"\b{_TOOK}\b.*\b(?:wala|walla|enharda|enaharda|elnaharda|el\s?sob[7h])\b")),
    ("missed", re.compile(r"\b(?:nese?e?t|nesit)\s+gor3\w*|\b(?:fatetny|fatny|fatni|fawet\w*)\b")),
    ("next_dose", re.compile(r"\b(?:emta|imta|ma3ad|mi3ad|me3ad)\b.*\b(?:dawa|dwa|gor3a|7abay\w*)")),
    ("my_medicines", re.compile(r"\b(?:adweyti|adwety|adwyty)\b|\beh\b.*\badweya\b")),
)  # fmt: skip


def is_franco(folded: str) -> bool:
    """Two Franco words, or one that uses a digit as a letter."""
    text = _NOT_FRANCO.sub(" ", folded)
    return bool(_DIGIT_LETTER.search(text)) or len(set(_WORDS.findall(text))) >= 2


def is_urgent(folded: str) -> bool:
    return bool(_URGENT.search(folded))


def wants_dose_change(folded: str) -> bool:
    return bool(_CHANGE.search(folded))


def own_data(folded: str) -> str | None:
    return next((intent for intent, pattern in _OWN if pattern.search(folded)), None)
