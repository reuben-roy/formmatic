"""How a form question becomes a lookup key, and which questions must never be stored.

Three keys per question, from strictest to loosest:
- exact: the label and its context (section heading, table question) as written. A second visit to the same form hits.
- canonical: the label after common form vocabulary is folded together ("Given name" and "First name" both become
  "first name"), checked against the context only for words that change who or when a question is about.
- fuzzy: canonical labels that are nearly the same string. Off by default.

The vocabulary below is generic form wording. It was written from the dev forms and general knowledge, never from
held-out benchmark forms. Add to it with a JSON file of [pattern, replacement] pairs (FORM_MEMORY_SYNONYMS).
"""

from __future__ import annotations

import json
import os
import re
from difflib import SequenceMatcher
from pathlib import Path

SYNONYMS = [
    (r"\b(given name|first name|forename)\b", "first name"),
    (r"\b(family name|last name|surname)\b", "last name"),
    (r"\b(date of birth|birth date|birthdate|birthday|dob)\b", "birth date"),
    (r"\b(zip code|zip|postal code|postcode)\b", "postal code"),
    (r"\b(town or city|city or town)\b", "city"),
    (r"\b(email address|e mail address|e mail)\b", "email"),
    (
        r"\b(phone number|telephone number|telephone|mobile number|mobile phone|cell phone|mobile|cell)\b",
        "phone",
    ),
    (r"\b(street address|home address|address line 1)\b", "street"),
    (
        r"\b(sex assigned at birth|gender at birth|sex at birth|birth sex)\b",
        "birth sex",
    ),
    (
        r"\b(insurance company|insurance carrier|insurance provider|insurer|health plan)\b",
        "insurer",
    ),
    (r"\b(member id|member number|membership number|member id number)\b", "member id"),
    (r"\b(group number|group no|group id)\b", "group number"),
    (
        r"\b(primary care physician|primary care provider|primary care doctor|primary doctor|family doctor|pcp)\b",
        "primary care physician",
    ),
    (r"\b(preferred pharmacy|pharmacy on file)\b", "pharmacy"),
    (r"\b(relationship status)\b", "marital status"),
    (r"\b(preferred language|primary language|language spoken)\b", "language"),
    (r"\b(tobacco use|smoking status|do you smoke)\b", "smoking"),
    (r"\b(job title|occupation)\b", "occupation"),
    (r"\b(current employer|employer name)\b", "employer"),
]

STOP = {
    "a",
    "an",
    "the",
    "your",
    "you",
    "please",
    "enter",
    "provide",
    "what",
    "is",
    "are",
    "of",
    "and",
    "or",
    "best",
    "type",
    "here",
    "list",
    "to",
    "for",
    "in",
    "on",
    "with",
    "we",
    "our",
    "us",
    "if",
    "any",
    "do",
    "does",
    "have",
}

DISCRIMINATORS = {
    "emergency",
    "their",
    "pharmacy",
    "landlord",
    "employer",
    "spouse",
    "partner",
    "mother",
    "father",
    "parent",
    "guardian",
    "child",
    "children",
    "subscriber",
    "holder",
    "secondary",
    "previous",
    "past",
    "former",
    "prior",
    "current",
    "currently",
    "ever",
    "work",
    "mailing",
    "billing",
    "referring",
    "family",
    "relative",
    "insured",
    "dependent",
    "minor",
    "school",
    "physician",
    "doctor",
}

NEVER_STORE = re.compile(
    r"signature|\bsign here\b|\bsigned?\b|attest|initials|\bconsent\b|office use|staff only|for office|\bclerk\b|registrar|"
    r"password|passcode|\bpin\b|\bcvv\b|\bcvc\b|security code|card number|credit card|debit card|routing number|bank account",
    re.I,
)
VOLATILE = re.compile(
    r"\btoday s date\b|\bcurrent date\b|this visit|reason for (the |your |today s )?(visit|appointment)|chief complaint|symptom|\bdate today\b|\btoday\s*$|"
    r"date of (the )?(visit|service|appointment|loss|claim|injury|accident)|\bpain (level|scale)\b|how did you hear",
    re.I,
)


def _extra_synonyms() -> list[tuple[str, str]]:
    path = os.environ.get("FORM_MEMORY_SYNONYMS")
    if not path:
        return []
    return [
        (pattern, replacement)
        for pattern, replacement in json.loads(Path(path).read_text())
    ]


_RULES = [(re.compile(p), r) for p, r in [*_extra_synonyms(), *SYNONYMS]]


def norm(text: str | None) -> str:
    text = (text or "").lower().replace("&", " and ")
    text = re.sub(r"\(\s*(required|optional)\s*\)|\*", " ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def canonical(text: str | None) -> str:
    text = norm(text)
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    return " ".join(sorted({w for w in text.split() if w not in STOP}))


def exact_key(label: str, context: str) -> str:
    return f"{norm(label)}|{norm(context)}"


def discriminators(label: str, context: str) -> frozenset:
    words = set(canonical(label).split()) | set(canonical(context).split())
    return frozenset(words & DISCRIMINATORS)


def similar(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def overlap(a: str, b: str) -> float:
    left, right = set(a.split()), set(b.split())
    return len(left & right) / len(left | right) if left and right else 0.0


def refuse_reason(label: str, context: str) -> str | None:
    """Why a question must never be stored, or None."""
    asked = f"{label} {context}"
    if NEVER_STORE.search(asked):
        return "secrets and one-off sign-off fields are not stored for reuse"
    if VOLATILE.search(norm(asked)):
        return "this answer depends on the occasion, so it is not stored for reuse"
    return None


def fit_option(value, options: list[str]):
    """The option this value means, or None. Exact first, then one unambiguous containment."""
    if not options:
        return value
    if isinstance(value, list):
        chosen = [fit_option(v, options) for v in value]
        return None if None in chosen else chosen
    text = norm(str(value))
    exact = [o for o in options if norm(o) == text]
    if exact:
        return exact[0]
    near = [
        o
        for o in options
        if text
        and (
            re.search(rf"\b{re.escape(text)}\b", norm(o))
            or re.search(rf"\b{re.escape(norm(o))}\b", text)
        )
    ]
    return near[0] if len(near) == 1 else None
