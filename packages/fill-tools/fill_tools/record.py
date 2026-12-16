"""A person's record as citable facts, and the subset a set of questions needs.

The record is any JSON object. Top-level sections (``demographics``, ``contact``,
or anything else with the same shape) are flattened into dotted paths. A ``facts``
list of ``{id, fact_key, status, value}`` entries is optional; when present its
entries are cited by id.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date
from typing import Any, cast

from .mappings import load_rules

# Keyword hints for common question wordings. These are only hints: a fact is also
# surfaced whenever its key (or the keys of a dict value) share a word with the
# question, so arbitrary fact keys (loan.*, pet.*, travel.*) are never starved.
ROUTES = [
    (r"medication|medicine|\bmeds?\b|drug|prescri|regimen|pills?\b", ["medication.active"]),
    (
        r"(medic|medicine|drug).*(past|stopped|previous|former|ever)",
        ["medication.past"],
    ),
    (r"allerg|reaction", ["allergy."]),
    (
        r"diabet|blood pressure|hypertens|asthma|heart|cardiac|coronary|cancer|malignan|kidney|renal|depress|anxiety|stroke|cva|copd|emphysema|bronchitis|arthritis|obes|problem|diagnos|condition|told you have|medical history",
        ["condition."],
    ),
    (r"vaccin|immuni|flu\b|influenza|covid|\bshot\b", ["immunization."]),
    (
        r"height|weight|stature|\bmass\b|\bbmi\b|body mass|pulse|heart rate|blood pressure|systolic|diastolic",
        ["vitals."],
    ),
    (
        r"insur|health plan|payer|carrier|member|policy|group|subscriber|coverage|id number on card",
        ["insurance."],
    ),
    (
        r"emergency|next of kin|notify|relationship|relation\b|their phone|their relat|call in an",
        ["emergency_contact"],
    ),
    (r"e-?mail|phone|cell\b|telephone|mobile", ["contact."]),
    (r"pharmac|prescriptions", ["care_team.pharmacy"]),
    (r"doctor|physician|\bpcp\b|provider", ["care_team.pcp"]),
    (r"smok|tobacco|cigarette", ["social.smoking_status"]),
    (r"alcohol|drink", ["social.alcohol_use"]),
    (r"exercise", ["social.exercise"]),
    (r"occupation|employ|job|work|trade", ["social.occupation", "social.employer"]),
    (r"pregnan", ["pregnancy."]),
    (r"surg|operation", ["surgical_history"]),
    (r"directive", ["advance_directive"]),
    (r"family|relative|parent", ["family_history"]),
    (r"landlord|rent", ["housing."]),
    (r"income|salary|earn", ["finance."]),
    (r"vehicle|car\b|plate|model|make|manufacturer", ["vehicle"]),
    (r"school|college|education|graduat|completed", ["education."]),
]
# Historical entries are held back from general (unrouted/token) matches; a routed
# question that asks for them explicitly still gets them.
HISTORY = ("medication.past", "condition.resolved", "immunization.")
DROP = {
    "code",
    "reactions",
    "criticality",
    "observed_at",
    "authored_on",
    "as_needed",
    "dose_quantity",
    "as_of",
}
_IDENTITY = re.compile(
    r"name|birth|born|\bage\b|sex|gender|marital|relationship status|race|ethnic|hispanic|language|ssn|social security|address|street|city|town|state|zip|postal|phone|cell|telephone|email|e-mail|mobile|country",
    re.I,
)
_STOP = {
    "a",
    "an",
    "the",
    "of",
    "for",
    "your",
    "you",
    "is",
    "are",
    "have",
    "has",
    "do",
    "does",
    "any",
    "current",
    "currently",
    "please",
    "enter",
    "list",
    "what",
    "which",
    "or",
    "and",
}


_SECRET_WORDS = {"pin", "password", "passcode", "cvv", "cvc", "secret", "routing"}
_GENERIC_VALUE_KEYS = {
    "name",
    "phone",
    "email",
    "address",
    "date",
    "number",
    "id",
    "status",
    "type",
    "note",
    "notes",
    "value",
}


def _is_secret(words: set[str]) -> bool:
    return bool(
        words & _SECRET_WORDS
        or {"bank", "account"} <= words
        or {"credit", "card"} <= words
        or {"debit", "card"} <= words
    )


def _public(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: _public(v)
            for k, v in cast(dict[str, Any], value).items()
            if not _is_secret(_words(k)) and "ssn" not in k.lower()
        }
    if isinstance(value, list):
        return [_public(v) for v in cast(list[Any], value)]
    return value


def _status(fact: dict[str, Any]) -> str:
    until = fact.get("valid_until")
    if until and str(until)[:10] < date.today().isoformat():
        return "expired"
    return fact.get("status", "known")


def compact(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: v for k, v in value.items() if k not in DROP and v not in (None, [], "")}
    return value


def _words(text: str) -> set[str]:
    words = set()
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        if word in _STOP:
            continue
        words.add(word[:-1] if len(word) > 3 and word.endswith("s") else word)
    return words


def _identity_words(questions: list[str]) -> set[str]:
    wanted_words: set[str] = set()
    for pattern, extra in [
        (r"\b(born|age|dob|birthday)\b", {"birth"}),
        (r"\b(zip|postcode)\b", {"postal"}),
        (r"\b(town|locality)\b", {"city"}),
        (r"\b(mobile|telephone|cell)\b", {"phone"}),
        (r"\b(surname|forename)\b", {"name"}),
    ]:
        if any(re.search(pattern, q, re.I) for q in questions):
            wanted_words.update(extra)
    return wanted_words


def _matches_fact(
    fact: dict[str, Any], routes: tuple[str, ...], wanted: set[str], *, scoped: bool, fallback: bool
) -> bool:
    key = fact["fact_key"]
    words = _words(key)
    if _is_secret(words) or "ssn" in words:
        return False
    if key.startswith(routes):
        return True
    if key.startswith(HISTORY):
        return False
    subjects = words - {"active", "resolved", "past", "history"} if scoped else words
    if fallback or wanted & subjects:
        return True
    value_words = _fact_words(fact) - words - _GENERIC_VALUE_KEYS
    return len(wanted & value_words) >= 2


def _fact_lines(facts: list[dict[str, Any]], *, grouped: bool) -> list[str]:
    expired: Counter[str] = Counter()
    groups: dict[tuple[str, tuple[str, ...]], list[list[Any]]] = {}
    lines: list[str] = []
    for fact in facts:
        key = fact["fact_key"]
        status = _status(fact)
        if grouped and status == "expired":
            expired[key] += 1
            continue
        fid = fact.get("id", key)
        value = _public(compact(fact.get("value")))
        header = f"{key} [{status}]"
        if fact.get("valid_until"):
            header += f" valid_until={fact['valid_until']}"
        if grouped and isinstance(value, dict):
            obj = cast(dict[str, Any], value)
            groups.setdefault((header, tuple(obj)), []).append([fid, *obj.values()])
        else:
            lines.append(f"{fid} {header} {json.dumps(value, default=str)}")
    lines.extend(
        f"{header} " + json.dumps([["id", *columns], *rows], separators=(",", ":"))
        for (header, columns), rows in groups.items()
    )
    lines.extend(f"{key} [expired] {count} withheld" for key, count in expired.items())
    return lines


class Record:
    def __init__(self, data: dict):
        data = dict(data) if isinstance(data, dict) else {}
        facts = data.get("facts")
        data["facts"] = (
            [f for f in facts if isinstance(f, dict) and f.get("fact_key")]
            if isinstance(facts, list)
            else []
        )
        self.data = data
        self.rules = load_rules()
        self.base: dict[str, Any] = {}
        for section, value in data.items():
            # Benchmark bookkeeping markers are not facts about the person.
            if section in ("facts", "synthetic_id", "is_synthetic"):
                continue
            self._flatten(section, value)
        self.by_key: dict[str, list[dict[str, Any]]] = {}
        for item in cast(list[dict[str, Any]], data["facts"]):
            self.by_key.setdefault(item["fact_key"], []).append(item)
        self.facts: dict[str, dict[str, Any]] = {f["id"]: f for f in data["facts"] if "id" in f}

    def _flatten(self, prefix: str, value) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                self._flatten(f"{prefix}.{key}", item)
        elif isinstance(value, list):
            if all(not isinstance(item, (dict, list)) for item in value):
                if value:
                    self.base[prefix] = ", ".join(map(str, value))
            else:
                for i, item in enumerate(value):
                    self._flatten(f"{prefix}.{i}", item)
        elif value not in (None, ""):
            self.base[prefix] = value

    def retrieve(self, questions: list[str], *, scoped: bool = False, grouped: bool = False) -> str:
        """The record lines for these questions. Scoped mode omits unrelated lines even on unknown questions."""
        keys: set[str] = set()
        wanted_words: set[str] = set()
        unrouted = False
        for question in questions:
            hits = [route for pattern, route in ROUTES if re.search(pattern, question, re.I)]
            keys.update(k for route in hits for k in route)
            wanted_words |= _words(question)
            unrouted = unrouted or not (hits or _IDENTITY.search(question))
        if scoped:
            unrouted = False
            wanted_words.update(_identity_words(questions))
            wanted_words -= {"detail", "other", "information", "contact", "form", "patient"}
        lines: list[str] = []
        for path, value in self.base.items():
            words = _words(path.replace(".", " "))
            # Secrets never ride along to a model or agent prompt; code reads those fields itself.
            if _is_secret(words) or "ssn" in words:
                continue
            identity = _IDENTITY.search(path) and not scoped
            if identity or wanted_words & words or unrouted:
                lines.append(f"{path} = {value}")
        routes = tuple(keys)
        matching = [
            fact
            for fact in self.data["facts"]
            if _matches_fact(fact, routes, wanted_words, scoped=scoped, fallback=unrouted)
        ]
        lines.extend(_fact_lines(matching, grouped=grouped))
        return "\n".join(lines)

    def citations(self, supplied: Any) -> list[str]:
        refs: list[Any] = [supplied] if isinstance(supplied, str) else supplied
        if not isinstance(supplied, (str, list)) or not all(isinstance(ref, str) for ref in refs):
            return []
        result: list[str] = []
        for ref in refs:
            key, sep, _ = ref.partition(" ")
            if (
                sep and key in self.facts and _fact_lines([self.facts[key]], grouped=False) == [ref]
            ) or (sep and key in self.base and ref == f"{key} = {self.base[key]}"):
                result.append(key)
            else:
                result.append(ref)
        return result

    def cited(self, ref: str) -> tuple[str, str] | None:
        """(status, text) for a citation, or None if it does not exist."""
        ref = str(ref).strip()
        if ref in self.facts:
            fact = self.facts[ref]
            if _is_secret(_words(fact["fact_key"])):
                return None
            return _status(fact), json.dumps(_public(fact.get("value")), default=str)
        matches = [
            str(v)
            for path, v in self.base.items()
            if not _is_secret(_words(path.replace(".", " ")))
            and (path == ref or path.startswith(f"{ref}."))
        ]
        return ("known", " ".join(matches)) if matches else None


def _fact_words(fact: dict[str, Any]) -> set[str]:
    words = _words(fact["fact_key"])
    if isinstance(fact.get("value"), dict):
        for key in fact["value"]:
            words |= _words(str(key))
    return words


# Backwards-compatible name: the record type was born in a medical benchmark.
Passport = Record
