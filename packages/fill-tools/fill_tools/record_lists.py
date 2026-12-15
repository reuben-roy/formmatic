"""Copy named entries from a current collection into a plain list field."""

from __future__ import annotations

import re
from typing import Any, cast

from .inspect_form import Field
from .record import Record

ALLERGIES = re.compile(
    r"(?:list (?:your )?)?(?:all )?(?:known )?allergies(?: of any kind)?|allergy list"
)
MEDICATIONS = re.compile(
    r"(?:list (?:the |your )?)?(?:current )?(?:medications|medicines)"
    r"(?: you take(?: now)?|, including psychiatric ones)?|(?:home |current )?medication list"
)
DETAILS = re.compile(
    r"\b(dose|dosage|strength|frequency|often|time|reason|reaction|severity|symptoms?|dates?)\b",
    re.I,
)


def _entry(fact: dict[str, Any], column: str) -> str | None:
    obj = fact.get("value")
    if not isinstance(obj, dict) or fact.get("status") != "known" or not fact.get("id"):
        return None
    row = cast(dict[str, Any], obj)
    status = "clinical_status" if column == "substance" else "request_status"
    text = row.get(column)
    if row.get(status) != "active" or not isinstance(text, str):
        return None
    if re.search(r"\b(unknown|unspecified|unconfirmed|pending|conflict)\b", text, re.I):
        return None
    if column == "substance" and re.search(r"\((finding|disorder|situation)\)", text, re.I):
        return None
    return text.strip() or None


def list_answer(field: Field, record: Record) -> dict[str, Any] | None:
    if field.type != "textarea" or DETAILS.search(field.hint):
        return None
    label = field.label.rstrip(" :").casefold()
    if ALLERGIES.fullmatch(label):
        keys = [k for k in record.by_key if k.startswith("allergy.")]
        column = "substance"
    elif MEDICATIONS.fullmatch(label):
        keys = ["medication.active"]
        column = "name"
    else:
        return None
    items: list[str] = []
    ids: list[str] = []
    for key in keys:
        for fact in record.by_key.get(key, []):
            text = _entry(fact, column)
            if not text or fact["id"] in ids:
                return None
            items.append(text)
            ids.append(fact["id"])
    if not items:
        return None
    return {
        "decision": "fill",
        "value": items,
        "evidence_fact_ids": ids,
        "reason": "Current entries from the record",
    }
