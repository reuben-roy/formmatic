"""The full harness: inspect, map, validate, apply, verify. It repeats until no new field appears and no step remains.

With a form memory, fields this person answered before skip the model but not the validator, and every answer that
reads back from the page is remembered for the next form.
"""
from __future__ import annotations

import time
from collections import Counter

from .apply_form import apply_field, click_next, same
from .direct import answer_from_record
from .inspect_form import inspect_form
from .map_fields import Usage, map_fields
from .passport import Passport
from .validate import never_fill, validate


def _request(field) -> dict:
    label = field.label or field.question
    context = " / ".join(p for p in (field.section, field.question, field.group) if p and p != label)
    return {"label": label, "context": context, "options": field.options, "type": field.type}


def fill_form(page, passport: Passport, model: str, prices: dict, *, max_rounds: int = 25, memory=None, profile: str = "default",
              direct: bool = True) -> dict:
    usage = Usage(prices)
    direct_keys: set[str] = set()
    done: dict[str, dict] = {}
    labels: dict[str, str] = {}
    fields: dict[str, object] = {}
    recalled: dict[str, str] = {}
    answers, review, blocked, errors = [], [], [], []
    started = time.perf_counter()
    for _ in range(max_rounds):
        schema = inspect_form(page)
        new = [f for f in schema.fields if f.key not in done]
        if not new:
            if not schema.has_next:
                break
            click_next(page)
            after = inspect_form(page)
            if after.alert or {f.key for f in after.fields} == {f.key for f in schema.fields}:
                errors.append(after.alert or "Next did not advance")
                break
            continue
        for field in new:
            labels[field.key] = field.label or field.question
            fields[field.key] = field
            done[field.key] = {}
        guarded = [f for f in new if never_fill(f)]
        blocked += [{"label": labels[f.key], "reason": "must be completed by a person"} for f in guarded]
        ask = [f for f in new if not never_fill(f)]
        plan = {}
        if direct:  # a record field code can read needs neither memory nor the model; one the validator rejects goes on to them
            for field in ask:
                answer = answer_from_record(field, passport)
                if answer and validate(field, answer, passport)["decision"] == "fill":
                    plan[field.key] = answer
                    direct_keys.add(field.key)
        if memory is not None and ask:
            pending = [f for f in ask if f.key not in plan]
            for field, hit in zip(pending, memory.recall(profile, [_request(f) for f in pending], record=passport.data) if pending else []):
                if hit["status"] == "hit":
                    why = "remembered" if hit["decision"] == "fill" else "the record was checked on an earlier form and has no answer"
                    plan[field.key] = {"decision": hit["decision"], "value": hit["value"], "evidence_fact_ids": hit["evidence"],
                                       "reason": f"{why} ({hit['match']} match)"}
                    recalled[field.key] = hit["match"]
        unknown = [f for f in ask if f.key not in plan]
        if unknown:
            plan.update(map_fields(unknown, passport, model, usage))
        for field in ask:  # in page order, because an answer here may reveal the next question
            checked = validate(field, plan.get(field.key), passport)
            done[field.key] = checked
            if checked["decision"] != "fill":
                review.append({"label": labels[field.key], "decision": checked["decision"], "reason": checked["reason"]})
                continue
            try:
                apply_field(page, field, checked["value"])
            except Exception as error:
                errors.append(f"{labels[field.key]}: {str(error).splitlines()[0][:160]}")
                review.append({"label": labels[field.key], "decision": "needs_review", "reason": "could not be applied to the form"})
                done[field.key] = {**checked, "decision": "needs_review"}
                continue
            answers.append({"label": labels[field.key], "value": checked["value"], "evidence_fact_ids": checked["evidence"]})
    final = {f.key: f for f in inspect_form(page).fields}
    unconfirmed = [k for k, c in done.items() if c.get("decision") == "fill" and k in final and not same(final[k], c["value"], final[k].value)]
    report = {"answers": answers, "needs_review": review, "blocked": blocked, "unconfirmed": [labels[k] for k in unconfirmed], "errors": errors,
              "seconds": round(time.perf_counter() - started, 2), "direct": len(direct_keys), **usage.row()}
    if memory is not None:
        report["memory"] = _remember(memory, profile, passport, fields, done, recalled, set(unconfirmed) | direct_keys)
    return report


def _remember(memory, profile, passport, fields, done, recalled, skip) -> dict:
    """Keep what was entered without error and not contradicted by the final read (earlier wizard steps cannot be
    re-read), and what the record was checked for and lacks. Everything else is worked out again next time.
    Answers code read straight from the record are left out too: the record already holds them."""
    keep = []
    for key, checked in done.items():
        if key in recalled or key in skip:
            continue
        if checked.get("decision") == "fill":
            keep.append({**_request(fields[key]), "value": checked["value"], "evidence": checked["evidence"]})
        elif checked.get("decision") == "needs_user_input":
            keep.append({**_request(fields[key]), "decision": "needs_user_input"})
    stored = memory.remember(profile, keep, record=passport.data, source="model")
    return {"hits": len(recalled), "by_match": dict(Counter(recalled.values())), "stored": stored["stored"], "skipped": len(stored["skipped"]),
            "recalled": [{"label": fields[k].label or fields[k].question, "match": m, "decision": done[k].get("decision")} for k, m in recalled.items()]}
