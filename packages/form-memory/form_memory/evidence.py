"""A remembered answer is only as good as the record it came from.

Each answer stores a fingerprint of the facts it cites. On recall the fingerprint is taken again from the current
record; if a cited fact changed, disappeared, stopped being current or expired, the answer is stale and not served.
An abstention ("the record has no answer") cites nothing, so it is tied to the whole record: any change re-opens it.

A record is any JSON object. A citation is either the `id` of an entry in its `facts` list (the passport
format) or a dotted path such as `demographics.given_name`.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date

MISSING = {"__missing__": True}


def resolve(record: dict, ref: str):
    ref = str(ref).strip()
    for fact in record.get("facts") or []:
        if isinstance(fact, dict) and fact.get("id") == ref:
            return fact
    node = record
    for part in ref.split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return MISSING
    return node


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:24]


def fingerprint(record: dict, refs: list[str]) -> str:
    return _digest([[ref, resolve(record, ref)] for ref in sorted(set(map(str, refs)))])


def record_fingerprint(record: dict) -> str:
    return _digest(record)


def current(record: dict, refs: list[str], today: date | None = None) -> str | None:
    """Why these citations cannot support an answer today, or None if they can."""
    today = today or date.today()
    for ref in refs:
        found = resolve(record, ref)
        if found is MISSING:
            return f"{ref} is no longer in the record"
        if isinstance(found, dict) and "status" in found and found.get("status") != "known":
            return f"{ref} is {found.get('status')}"
        until = found.get("valid_until") if isinstance(found, dict) else None
        if until and str(until)[:10] < today.isoformat():
            return f"{ref} expired on {str(until)[:10]}"
    return None
