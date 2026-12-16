"""The full harness: inspect, map, validate, apply, verify. It repeats until no new field appears and no step remains.

With a form memory, fields this person answered before skip the mapper but not the validator, and every answer that
reads back from the page is remembered for the next form.

The mapper is injected by the caller: any callable ``mapper(fields, record)``
returning ``{field_key: answer}``. formmatic itself ships no model client; a
host (its own agent, a benchmark runner) supplies one. A mapper may expose a
``usage`` object with a ``row()`` method, whose numbers are merged into the report.
"""

from __future__ import annotations

import time
from collections import Counter
from typing import Any

from playwright.sync_api import Page

from .apply_form import apply_field, click_next, needs_observation, same, wait_for_reveal
from .direct import answer_from_record
from .inspect_form import FormSchema, inspect_form
from .record import Record
from .validate import validate, validate_external

_USAGE_KEYS = (
    "model_calls",
    "input",
    "cached",
    "output",
    "cost_usd",
    "failed_calls",
    "model_seconds",
)


def _request(field) -> dict:
    label = field.label or field.question
    context = " / ".join(
        p for p in (field.section, field.question, field.group) if p and p != label
    )
    return {
        "label": label,
        "context": context,
        "options": field.options,
        "type": field.type,
    }


def _unconfirmed(
    schema: FormSchema, done: dict[str, dict[str, Any]], verified: set[str]
) -> list[str]:
    final = {f.key: f for f in schema.fields}
    return [
        k
        for k, c in done.items()
        if c.get("decision") == "fill"
        and k not in verified
        and (k not in final or not same(final[k], c["value"], final[k].value))
    ]


def _advance(
    page: Page, schema: FormSchema, done: dict[str, dict[str, Any]], verified: set[str]
) -> str | None:
    if _unconfirmed(schema, done, verified):
        return "A value changed before Next"
    current = {f.key for f in schema.fields}
    after = click_next(page, schema)
    if after.alert or {f.key for f in after.fields} == current:
        return after.alert or "Next did not advance"
    verified.update(current)
    return None


def _usage_row(mapper: Any) -> dict[str, Any]:
    usage_row = {key: 0 for key in _USAGE_KEYS}
    usage = getattr(mapper, "usage", None)
    if usage is not None and hasattr(usage, "row"):
        usage_row.update(usage.row())
    return usage_row


def fill_form(
    page,
    record: Record,
    *,
    mapper=None,
    max_rounds: int = 25,
    memory=None,
    profile: str = "default",
    direct: bool = True,
) -> dict:
    direct_keys: set[str] = set()
    verified: set[str] = set()
    done: dict[str, dict[str, Any]] = {}
    labels: dict[str, str] = {}
    fields: dict[str, object] = {}
    recalled: dict[str, str] = {}
    answers, review, errors = [], [], []
    started = time.perf_counter()
    for _ in range(max_rounds):
        schema = inspect_form(page)
        new = [f for f in schema.fields if f.key not in done]
        if not new:
            if not schema.has_next or schema.unresolved():
                break
            error = _advance(page, schema, done, verified)
            if error:
                errors.append(error)
                break
            continue
        for field in new:
            labels[field.key] = field.label or field.question
            fields[field.key] = field
            done[field.key] = {}
        ask = [field for field in new if not field.occupied()]
        review.extend(
            {
                "label": labels[f.key],
                "decision": "needs_review",
                "reason": "Existing value left unchanged",
            }
            for f in new
            if f.occupied()
        )
        plan = {}
        if direct:  # a record field code can read needs neither memory nor the mapper; one the validator rejects goes on to them
            for field in ask:
                answer = answer_from_record(field, record)
                if answer and validate(field, answer, record)["decision"] == "fill":
                    plan[field.key] = answer
                    direct_keys.add(field.key)
        if memory is not None and ask:
            pending = [f for f in ask if f.key not in plan]
            for field, hit in zip(
                pending,
                memory.recall(profile, [_request(f) for f in pending], record=record.data)
                if pending
                else [],
            ):
                if hit["status"] == "hit":
                    why = (
                        "remembered"
                        if hit["decision"] == "fill"
                        else "the record was checked on an earlier form and has no answer"
                    )
                    plan[field.key] = {
                        "decision": hit["decision"],
                        "value": hit["value"],
                        "evidence_fact_ids": hit["evidence"],
                        "reason": f"{why} ({hit['match']} match)",
                    }
                    recalled[field.key] = hit["match"]
        unknown = [f for f in ask if f.key not in plan]
        if unknown and mapper is not None:
            plan.update(mapper(unknown, record))
        observe = bool(plan) and needs_observation(page, schema)
        previous_count = len(answers)
        for field in ask:
            checked = validate_external(field, plan.get(field.key), record)
            done[field.key] = checked
            if checked["decision"] != "fill":
                review.append(
                    {
                        "label": labels[field.key],
                        "decision": checked["decision"],
                        "reason": checked["reason"],
                    }
                )
                continue
            try:
                apply_field(page, field, checked["value"])
            except Exception as error:
                errors.append(f"{labels[field.key]}: {str(error).splitlines()[0][:160]}")
                review.append(
                    {
                        "label": labels[field.key],
                        "decision": "needs_review",
                        "reason": "could not be applied to the form",
                    }
                )
                done[field.key] = {**checked, "decision": "needs_review"}
                continue
            answers.append(
                {
                    "label": labels[field.key],
                    "value": checked["value"],
                    "evidence_fact_ids": checked["evidence"],
                }
            )
        if observe and len(answers) > previous_count:
            wait_for_reveal(page)
    latest = inspect_form(page)
    unconfirmed = _unconfirmed(latest, done, verified)
    report = {
        "answers": answers,
        "needs_review": review,
        "blocked": latest.unresolved(),
        "unconfirmed": [labels[k] for k in unconfirmed],
        "errors": errors,
        "seconds": round(time.perf_counter() - started, 2),
        "direct": len(direct_keys),
        **_usage_row(mapper),
    }
    if memory is not None:
        report["memory"] = _remember(
            memory,
            profile,
            record,
            fields,
            done,
            recalled,
            set(unconfirmed) | direct_keys,
        )
    return report


def _remember(memory, profile, record, fields, done, recalled, skip) -> dict:
    """Keep what was entered without error and not contradicted by the final read (earlier wizard steps cannot be
    re-read), and what the record was checked for and lacks. Everything else is worked out again next time.
    Answers code read straight from the record are left out too: the record already holds them."""
    keep = []
    for key, checked in done.items():
        if key in recalled or key in skip:
            continue
        if checked.get("decision") == "fill":
            keep.append(
                {
                    **_request(fields[key]),
                    "value": checked["value"],
                    "evidence": checked["evidence"],
                }
            )
        elif checked.get("decision") == "needs_user_input":
            keep.append({**_request(fields[key]), "decision": "needs_user_input"})
    stored = memory.remember(profile, keep, record=record.data, source="model")
    return {
        "hits": len(recalled),
        "by_match": dict(Counter(recalled.values())),
        "stored": stored["stored"],
        "skipped": len(stored["skipped"]),
        "recalled": [
            {
                "label": fields[k].label or fields[k].question,
                "match": m,
                "decision": done[k].get("decision"),
            }
            for k, m in recalled.items()
        ],
    }
