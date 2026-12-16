"""validate_fill_plan: nothing reaches the form unless code can check it. Answers need a real, usable source.

Whether a field may be filled at all (including sign-off fields) is the user's
and their agent's choice, not the validator's; the validator only checks that a
proposed answer is supported by the record it cites.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from decimal import Decimal
from typing import Any, cast

from .direct import SEX, STATES, identity_source, other_person
from .inspect_form import Field
from .mappings import option_for
from .projections import birth_part, measurement, projection, smoking_field
from .related import contact_key, related_field, related_value

DATE_INPUTS = ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y", "%B %d, %Y", "%b %d, %Y")
NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def _date(value: str):
    for pattern in DATE_INPUTS:
        try:
            return datetime.strptime(str(value).strip(), pattern)
        except ValueError:
            pass
    return None


def _option(value, options: list[str]):
    text = str(value).strip().lower()
    exact = [o for o in options if o.lower() == text]
    if exact:
        return exact[0]

    # Whole words only, so "US" is not found inside "Australia", nor "male" inside "Female".
    def within(short: str, long: str) -> bool:
        return (
            bool(short)
            and re.search(rf"(?<![a-z0-9]){re.escape(short)}(?![a-z0-9])", long) is not None
        )

    near = [o for o in options if within(text, o.lower()) or within(o.lower(), text)]
    return near[0] if len(near) == 1 else None


def _leaves(value: Any) -> list[str]:
    if isinstance(value, dict):
        return _leaves(list(cast(dict[str, Any], value).values()))
    if isinstance(value, list):
        return [s for child in cast(list[Any], value) for s in _leaves(child)]
    return [] if value is None else [str(value).strip()]


def _equivalent(kind: str, value: str, source: str) -> bool:
    if value.casefold() == source.casefold():
        return True
    if kind == "number" and NUMBER.fullmatch(value) and NUMBER.fullmatch(source):
        return Decimal(value) == Decimal(source)
    if kind in {"date", "text"} and re.search(r"\d{4}", value):
        parsed = _date(value)
        if parsed and parsed == _date(source):
            return True
    if kind == "tel" and re.fullmatch(r"[+() .0-9-]+", source):
        digits = re.sub(r"\D", "", source)
        return bool(digits) and re.sub(r"\D", "", value) == digits
    return False


def _source_values(key: str, original: Any, raw: str, *, fact: bool) -> list[str]:
    options = _leaves(original) if fact else [raw]
    if key.endswith(".state"):
        options.extend([STATES[item] for item in options if item in STATES])
    if key.endswith(".birth_sex"):
        options.extend([SEX[item] for item in options if item in SEX])
    if key.endswith(".preferred_language"):
        options.extend([item.partition(" (")[0] for item in options])
    if key.endswith((".ssn", ".synthetic_ssn")):
        options = [re.sub(r"\D", "", item)[-4:] for item in options]
    if key.endswith((".middle_names", ".address.line")):
        options.extend(raw.split(", "))
        options.append(raw.replace(", ", " "))
    return options


def _supported(field: Field, value: Any, cited: dict[str, str], record: Any) -> bool:
    contact = related_field(field)
    sources: list[str] = []
    for ref, raw in cited.items():
        key = record.facts[ref]["fact_key"] if ref in record.facts else ref
        original = json.loads(raw) if ref in record.facts else raw
        if contact:
            role, part = contact
            if key == contact_key(role, part, record) and (item := related_value(part, original)):
                sources.append(item)
            continue
        if birth_part(field) or measurement(field) or smoking_field(field):
            projected = projection(field, key, original)
            if projected is not None:
                sources.append(projected)
            continue
        if field.options and isinstance(original, str) and not other_person(field):
            translated = option_for(field, record, key, original)
            if translated:
                sources.append(translated)
        sources.extend(_source_values(key, original, raw, fact=ref in record.facts))
    if (
        len(cited) > 1
        and not contact
        and not measurement(field)
        and field.type in {"text", "textarea"}
    ):
        sources.append(" ".join(cited.values()))
    values = _leaves(value)
    return bool(values) and all(
        any(_equivalent(field.type, item, source) for source in sources) for item in values
    )


def validate(field: Field, answer: dict[str, Any] | None, record: Any) -> dict[str, Any]:
    """Normalize proposed values and require current, supporting citations."""

    def hold(decision: str, reason: str) -> dict[str, Any]:
        return {"decision": decision, "value": None, "evidence": [], "reason": reason}

    if answer is None:
        return hold("needs_review", "no answer was provided for this field")
    decision, value = answer.get("decision"), answer.get("value")
    if decision != "fill":
        return hold(
            "needs_review" if decision == "needs_review" else "needs_user_input",
            str(answer.get("reason") or "no supported answer"),
        )
    if value in (None, "", []):
        return hold("needs_user_input", "an empty answer was proposed")
    cited = {ref: record.cited(ref) for ref in answer.get("evidence_fact_ids") or []}
    usable = {ref: found for ref, found in cited.items() if found}
    if not usable or len(usable) != len(cited):
        return hold("needs_review", "no evidence that resolves to this record")
    held = [ref for ref, (status, _) in usable.items() if status != "known"]
    if held:
        return hold("needs_review", f"cited fact is not current: {', '.join(held)}")
    sources = {ref: text for ref, (_, text) in usable.items()}
    evidence = [ref for ref, (status, _) in usable.items() if status == "known"]
    if field.type in ("select", "radio", "combobox", "ariaradio", "listbox"):
        choice = _option(value, field.options)
        if choice is None:
            return hold("needs_review", f"{value!r} is not one of the options")
        value = choice
    elif field.type == "checks":
        chosen = [
            _option(v, field.options) for v in (value if isinstance(value, list) else [value])
        ]
        if None in chosen:
            return hold("needs_review", "a choice is not one of the options")
        value = chosen
    elif field.type == "date":
        parsed = _date(value)
        if parsed is None:
            return hold("needs_review", f"{value!r} is not a date")
        value = parsed.strftime("%Y-%m-%d")
    elif field.type == "number":
        match = NUMBER.fullmatch(str(value).strip())
        if not match:
            return hold("needs_review", f"{value!r} is not a number")
        value = match[0]
    elif field.type == "repeat":
        rows = value if isinstance(value, list) else [value]
        rows = [row if isinstance(row, dict) else {field.columns[0]: row} for row in rows]
        value = rows
    elif field.type in ("text", "textarea") and re.search(
        r"mm/dd/yyyy", field.asked() + " " + field.hint, re.I
    ):
        parsed = _date(value)
        if parsed:
            value = parsed.strftime("%m/%d/%Y")
    if not _supported(field, value, sources, record):
        return hold("needs_review", "the answer is not supported by the facts it cites")
    return {
        "decision": "fill",
        "value": value,
        "evidence": evidence,
        "reason": answer.get("reason") or "",
    }


def validate_external(field: Field, answer: dict[str, Any] | None, record: Any) -> dict[str, Any]:
    """Keep personal citations out of answers for a different subject."""
    checked = validate(field, answer, record)
    expected = identity_source(field)
    if checked["decision"] == "fill" and expected and not related_field(field):
        paths = {record.facts.get(ref, {}).get("fact_key", ref) for ref in checked["evidence"]}
        if paths != {expected}:
            return validate(
                field,
                {"decision": "needs_review", "reason": "Citation is for a different field"},
                record,
            )
    if checked["decision"] == "fill" and other_person(field):
        for ref in checked["evidence"]:
            path = record.facts.get(ref, {}).get("fact_key", ref)
            if field.separate or path.split(".")[0] in {
                "demographics",
                "contact",
                "social",
                "work",
                "education",
                "vitals",
            }:
                return validate(
                    field,
                    {
                        "decision": "needs_review",
                        "reason": "Personal evidence cannot answer another person's question",
                    },
                    record,
                )
    return checked
