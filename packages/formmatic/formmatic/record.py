"""The person's record: the facts every answer must cite. A JSON file the person owns, readable only by them.

Shape (the same as the benchmark's patient passports, so one validator serves both):
  {"demographics": {"given_name": ..., "family_name": ..., "date_of_birth": "YYYY-MM-DD", ...},
   "contact": {"email": ..., "phone": ..., "address": {"line": [...], "city": ..., "state": ..., "postal_code": ..., "country": ...}},
   "facts": [{"id": "P0001", "fact_key": "work.employer", "status": "known", "value": "Acme"}, ...]}

`demographics.*` and `contact.*` paths are cited by path; every other fact by its id. A fact's status is `known`, or
`missing`, `conflicted` or `expired`, which make the validator hold the answer for review.
"""
from __future__ import annotations

import json
from pathlib import Path

BLANK = {"demographics": {}, "contact": {}, "facts": []}
STATUSES = ("known", "missing", "conflicted", "expired")


def load(path: str | Path) -> dict:
    path = Path(path)
    if not path.exists():
        return json.loads(json.dumps(BLANK))
    data = json.loads(path.read_text())
    for key, empty in BLANK.items():
        data.setdefault(key, type(empty)())
    return data


def save(path: str | Path, data: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, default=str))
    path.chmod(0o600)


def _value(text):
    if isinstance(text, str):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, (list, dict, int, float, bool)):
                return parsed
        except ValueError:
            pass
    return text


def set_fact(path: str | Path, key: str, value, status: str = "known") -> dict:
    """Set one fact and return how to cite it. `given_name` and `email` style keys are accepted for the common fields."""
    if status not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}")
    data = load(path)
    value = _value(value)
    key = ALIASES.get(key, key)
    if key.startswith(("demographics.", "contact.")) and status == "known":
        node = data
        *parents, leaf = key.split(".")
        for part in parents:
            node = node.setdefault(part, {})
        node[leaf] = value
        save(path, data)
        return {"cite": key, "value": value}
    for fact in data["facts"]:
        if fact["fact_key"] == key:
            fact.update(value=value, status=status)
            break
    else:
        used = {f["id"] for f in data["facts"]}
        number = len(data["facts"]) + 1
        while f"P{number:04d}" in used:
            number += 1
        fact = {"id": f"P{number:04d}", "fact_key": key, "status": status, "value": value}
        data["facts"].append(fact)
    save(path, data)
    return {"cite": fact["id"], "value": value, "status": status}


ALIASES = {
    "given_name": "demographics.given_name", "first_name": "demographics.given_name", "family_name": "demographics.family_name",
    "last_name": "demographics.family_name", "middle_names": "demographics.middle_names", "date_of_birth": "demographics.date_of_birth",
    "birth_sex": "demographics.birth_sex", "marital_status": "demographics.marital_status", "phone": "contact.phone",
    "email": "contact.email", "street": "contact.address.line", "city": "contact.address.city", "state": "contact.address.state",
    "postal_code": "contact.address.postal_code", "zip": "contact.address.postal_code", "country": "contact.address.country",
}
