from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from form_memory.text import refuse_reason

from .inspect_form import Field

ALIASES = {
    "social.linkedin_url": ("linkedin", "linkedin url", "linkedin profile", "linkedin profile url"),
    "social.github_url": ("github", "github url", "github profile", "github profile url"),
    "social.portfolio_url": ("portfolio", "portfolio url", "personal website", "portfolio website"),
    "contact.email": (
        "confirm email",
        "confirm email address",
        "re-enter email",
        "email confirmation",
    ),
    "contact.address.line2": ("address line 2", "apartment or unit", "unit or apartment"),
    "education.degree": ("highest degree", "highest degree earned"),
    "education.major": ("field of study", "major"),
    "work.title": ("current job title", "current position"),
}
HISTORY = {
    "employment history": "work.history",
    "work history": "work.history",
    "education history": "education.history",
    "academic history": "education.history",
}
COLUMNS = {
    "employer": "employer",
    "company": "employer",
    "company name": "employer",
    "job title": "title",
    "position": "title",
    "title": "title",
    "start date": "start",
    "end date": "end",
    "school": "school",
    "institution": "school",
    "degree": "degree",
    "field of study": "major",
    "major": "major",
    "graduation year": "year",
}
RESERVED = re.compile(
    r"signature|consent|attest|agree|salary|sponsorship|authorization|ssn|social security|"
    r"password|secret|token|passport|routing|account|credit|card|debit|bank|\bpin\b|cvv|cvc",
    re.I,
)


def normalized(label: str) -> str:
    return re.sub(r"\s*\((required|optional)\)$", "", label.strip(" :?*").casefold())


@dataclass(frozen=True)
class Rule:
    key: str
    section: str = ""
    exclude: tuple[str, ...] = ()
    options: tuple[tuple[str, str], ...] = ()
    alternatives: tuple[str, ...] = ()

    def source(self, record: Any) -> str | None:
        keys = [k for k in (self.key, *self.alternatives) if k in record.base or k in record.by_key]
        return keys[0] if len(keys) == 1 else None

    def matches(self, field: Field) -> bool:
        return (not self.section or normalized(field.section) == self.section) and not any(
            term in field.asked().casefold() for term in self.exclude
        )


def _rule(item: dict[str, Any]) -> Rule:
    if item.keys() - {"key", "labels", "section", "exclude", "options"}:
        raise ValueError("Unknown mapping property")
    key, section, exclude = item["key"], item.get("section", ""), item.get("exclude", [])
    if (
        not isinstance(key, str)
        or not re.fullmatch(r"[a-z][a-z0-9_.]*", key)
        or RESERVED.search(key.replace("_", " "))
        or refuse_reason(key, "")
        or not isinstance(section, str)
        or not isinstance(exclude, list)
    ):
        raise ValueError("Invalid mapping key, section or exclusion")
    options: dict[str, str] = item.get("options", {})
    if not all(type(k) is str and type(v) is str and k and v for k, v in options.items()):
        raise ValueError("Option translations need exact nonempty strings")
    return Rule(
        key,
        normalized(section),
        tuple(normalized(t) for t in cast(list[str], exclude)),
        tuple(options.items()),
    )


def load_rules() -> dict[str, Rule]:
    rules = {label: Rule(key) for key, labels in ALIASES.items() for label in labels}
    path = os.getenv("FORMMATIC_MAPPINGS")
    if path:
        _load_custom(rules, Path(path))
    rules["personal website"] = Rule("social.portfolio_url", alternatives=("social.website",))
    company = Rule("work.company", alternatives=("social.employer",))
    for label in ("current company", "current company name", "present company"):
        rules.setdefault(label, company)
    for label in ("years of experience", "total years of experience", "years of work experience"):
        rules.setdefault(label, Rule("work.years_experience"))
    return rules


def _load_custom(rules: dict[str, Rule], path: Path) -> None:
    items = json.loads(path.read_text())
    if not isinstance(items, list):
        raise ValueError("Mappings must be a list")
    for item in cast(list[dict[str, Any]], items):
        rule = _rule(item)
        if not isinstance(item["labels"], list) or not item["labels"]:
            raise ValueError("A mapping needs labels")
        for label in cast(list[str], item["labels"]):
            name = normalized(label)
            if not name or name in rules or RESERVED.search(name) or refuse_reason(name, ""):
                raise ValueError("Duplicate or reserved mapping label")
            rules[name] = rule


def _answer(value: Any, ref: str) -> dict[str, Any]:
    return {
        "decision": "fill",
        "value": value,
        "evidence_fact_ids": [ref],
        "reason": "Exact record mapping",
    }


def _history(field: Field, record: Any, label: str) -> dict[str, Any] | None:
    key = HISTORY.get(label)
    if not key or not field.columns or field.rows != 1:
        return None
    facts = record.by_key.get(key, [])
    if len(facts) != 1 or not facts[0].get("id"):
        return None
    rows = facts[0].get("value")
    names = [COLUMNS.get(normalized(col), "") for col in field.columns]
    if (
        not isinstance(rows, list)
        or not 1 <= len(cast(list[Any], rows)) <= 20
        or "" in names
        or len(set(names)) != len(names)
    ):
        return None
    result: list[dict[str, str]] = []
    for item in cast(list[Any], rows):
        row = cast(dict[str, Any], item)
        if type(item) is not dict or not all(
            type(row.get(n)) in (str, int) and str(row[n]).strip() for n in names
        ):
            return None
        result.append({c: str(row[n]) for c, n in zip(field.columns, names, strict=True)})
    return _answer(result, facts[0]["id"])


def _url_ok(value: str) -> bool:
    try:
        url = urlsplit(value)
        return bool(
            url.scheme in {"http", "https"}
            and url.hostname
            and not url.username
            and not url.password
        )
    except ValueError:
        return False


def option_for(field: Field, record: Any, key: str, value: str) -> str | None:
    rule: Rule | None = record.rules.get(normalized(field.label))
    if rule and rule.key == key and rule.matches(field):
        choice = dict(rule.options).get(value)
        if choice and field.options.count(choice) == 1:
            return choice
    return None


def _compatible(field: Field, key: str) -> bool:
    hints = {
        "contact.email": "email",
        "contact.address.line2": "address-line2",
        "work.company": "organization",
        "social.employer": "organization",
        "social.website": "url",
    }
    if key == "work.years_experience" and (
        field.type not in {"number", "text", "select"}
        or normalized(field.section) not in {"", "work", "employment", "work experience"}
        or normalized(field.hint) not in {"", "years", "whole years"}
    ):
        return False
    return field.autocomplete in ("", "off", hints.get(key, "url" if key.endswith("_url") else ""))


def mapped(field: Field, record: Any, path: str | None) -> dict[str, Any] | None:
    label = normalized(field.label)
    if field.type == "repeat":
        return _history(field, record, label)
    rule: Rule | None = record.rules.get(label)
    if label == "current job title" and path == "social.occupation":
        path = None
    if (
        not rule
        or not rule.matches(field)
        or (path and path != rule.key)
        or RESERVED.search(field.asked())
        or refuse_reason(field.asked(), field.hint)
    ):
        return None
    key = rule.source(record)
    if key is None or not _compatible(field, key):
        return None
    facts = record.by_key.get(key, [])
    value = record.base.get(key)
    ref = key
    if len(facts) + int(value is not None) != 1:
        return None
    if facts:
        value, ref = facts[0].get("value"), facts[0].get("id")
        if facts[0].get("auto_fill") is False or record.facts.get(ref) is not facts[0]:
            ref = None
    if not ref or type(value) not in (str, int) or not str(value).strip():
        return None
    return _scalar(field, record, key, ref, str(value))


def _scalar(field: Field, record: Any, key: str, ref: str, value: str) -> dict[str, Any] | None:
    url = key.endswith("_url") or key == "social.website" or field.type == "url"
    if url and not _url_ok(value):
        return None
    if field.options and value not in field.options:
        choice = option_for(field, record, key, value)
        return _answer(choice, ref) if choice else None
    return _answer(value, ref)
