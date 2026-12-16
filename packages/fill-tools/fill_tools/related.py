"""Resolve an explicitly requested contact role separately from the applicant."""

from __future__ import annotations

import re
from typing import Any, cast

from .inspect_form import Field

CONFLICT = re.compile(
    r"\b(guardian|parent|spouse|partner|child|co[- ]?applicant|dependent|guarantor|"
    r"previous|prior|former|alternate|secondary|second|backup|referring|subscriber|family history|"
    r"policyholder|manager|supervisor|beneficiary|employer|reference|billing|shipping)\b",
    re.I,
)
PHONE = r"(phone|telephone|mobile)( number| no\.?)?"
CONTACTS = (
    (
        "emergency_contact",
        r"emergency( contact)?|person to notify",
        {
            "name": r"emergency contact( name)?|person to notify|person to call in an emergency",
            "phone": rf"emergency( contact)? {PHONE}|notify at phone",
            "relationship": r"emergency contact(?:'s)? (relationship|relation)( to you)?",
        },
    ),
    (
        "care_team.pharmacy",
        r"pharmacy",
        {
            "name": r"(preferred |regular |community |primary )?pharmacy( name| on file)?"
            r"|where do you fill prescriptions|pharmacy for e-prescriptions",
            "phone": rf"(preferred |regular |community |primary )?pharmacy {PHONE}",
        },
    ),
    (
        "care_team.pcp",
        r"primary (care )?(doctor|physician|provider)|pcp",
        {
            "name": r"(who is your )?(regular|primary|primary care|family) (doctor|physician)"
            r"|pcp( name)?|primary care provider( name)?",
        },
    ),
    (
        "housing.landlord",
        r"landlord",
        {
            "name": r"(current )?landlord( name)?|name of (the |your )?(current )?landlord",
            "phone": rf"(current )?landlord {PHONE}|{PHONE} of (the |your )?(current )?landlord",
        },
    ),
)
PARTS = {"name": r"(full )?name", "phone": PHONE, "relationship": r"relation(ship)?( to you)?"}


def related_field(field: Field) -> tuple[str, str] | None:
    label = field.label.casefold().strip(" :?")
    context = " ".join((field.section, field.group, field.question, field.hint)).casefold()
    if CONFLICT.search(context + " " + label):
        return None
    roles = {key for key, pattern, _ in CONTACTS if re.search(rf"\b({pattern})\b", context)}
    for key, _, names in CONTACTS:
        if roles and roles != {key}:
            continue
        for part, pattern in names.items():
            if re.fullmatch(pattern, label) or (roles and re.fullmatch(PARTS[part], label)):
                return key, part
    return None


def related_value(part: str, value: Any) -> str | None:
    if isinstance(value, dict):
        value = cast(dict[str, Any], value).get(part)
    elif part != "name":
        return None
    return value.strip() if isinstance(value, str) and value.strip() else None


def contact_key(key: str, part: str, record: Any) -> str | None:
    if key == "housing.landlord" and part == "name":
        alternate = record.by_key.get("housing.current_landlord_name", [])
        if alternate and record.by_key.get(key):
            return None
        if alternate:
            key = "housing.current_landlord_name"
    return key


def contact_answer(field: Field, record: Any) -> dict[str, Any] | None:
    binding = related_field(field)
    if not binding or field.autocomplete not in {"", "off"}:
        return None
    key, part = binding
    key = contact_key(key, part, record)
    facts: list[dict[str, Any]] = record.by_key.get(key, []) if key else []
    if len(facts) != 1 or facts[0].get("status") != "known" or not facts[0].get("id"):
        return None
    fact = facts[0]
    if (
        key in {"emergency_contact", "housing.landlord", "housing.current_landlord_name"}
        and fact.get("auto_fill") is not True
    ):
        return None
    value = related_value(part, fact.get("value"))
    allowed = {"text", "textarea", "select", "radio", "combobox", "ariaradio"}
    if part == "phone":
        allowed.add("tel")
    if not value or field.type not in allowed:
        return None
    if field.options and value.casefold() not in {o.casefold() for o in field.options}:
        return None
    return {
        "decision": "fill",
        "value": value,
        "evidence_fact_ids": [fact["id"]],
        "reason": f"from {key}.{part}",
    }
