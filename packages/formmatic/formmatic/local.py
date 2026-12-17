"""Resolve small batches using only local label and fact-key comparisons."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from typing import Any, cast

from fill_tools.direct import other_person
from fill_tools.inspect_form import Field, inspect_form
from fill_tools.mappings import RESERVED, normalized
from fill_tools.record import Record
from fill_tools.validate import validate_external
from form_memory.text import refuse_reason

from .session import Session

Data = dict[str, Any]
DOMAINS = frozenset(
    [
        "housing",
        "rental",
        "work",
        "education",
        "employment",
        "event",
        "volunteer",
        "library",
        "travel",
        "gym",
        "pet",
        "preference",
        "preferences",
        "profile",
        "vehicle",
    ]
)
BLOCK = re.compile(
    r"\b(?:code|license|identification|dob|birth|id|payment|balance|bank|card|tax|"
    r"history|previous|former|another|alternate|new|other|reference|secondary|"
    r"contact|address|mobile|name|phone|email|number to call|secret|personal|key|credential)\b",
    re.I,
)
INSTRUCTIONS = (
    "For each pair decide if the field asks for exactly the named fact. "
    "Reject mismatched units, time or people. Return one boolean per pair in order."
)


@dataclass(frozen=True)
class Pair:
    question: str
    label: str
    key: str
    ref: str
    value: str


def _terms(text: str) -> set[str]:
    return {
        word.removesuffix("s")
        for word in re.findall("[a-z]+", text.casefold())
        if word
        not in {"your", "of", "the", "a", "an", "preferred", "please", "enter", "for", "usd"}
    }


def _eligible(field: Field, record: Record) -> bool:
    return (
        not field.occupied()
        and not other_person(field)
        and field.type in {"text", "number", "date", "select", "radio", "listbox", "combobox"}
        and field.autocomplete in {"", "off"}
        and not field.component_group
        and not field.incomplete_group
        and not field.edited
        and normalized(field.label) not in record.rules
        and bool(re.fullmatch(r"[\w ()?./'\-]{2,80}", field.label))
        and not re.search(r"\d", field.label)
        and not RESERVED.search(field.asked())
        and not BLOCK.search(field.asked())
        and not refuse_reason(field.label, field.section)
    )


def _related(key: str, field: Field) -> bool:
    domain, _, part = key.partition(".")
    if domain not in DOMAINS or not re.fullmatch("[a-z_]{2,55}", part):
        return False
    words = part.replace("_", " ")
    if RESERVED.search(words) or BLOCK.search(words) or refuse_reason(words, ""):
        return False
    label = _terms(field.label)
    source = _terms(words)
    if not label & source:
        return False
    context = {"date"} if field.type == "date" else set[str]()
    if not label <= source | _terms(domain) | {"number", "count"} | context:
        return False
    if not source <= label | {"number", "count"}:
        return False
    units = {
        "weekly",
        "monthly",
        "annual",
        "yearly",
        "hourly",
        "gross",
        "net",
        "start",
        "end",
        "min",
        "max",
        "current",
    }
    return label & units == source & units


def _candidate(field: Field, record: Record, qid: str) -> Pair | None:
    if not _eligible(field, record):
        return None
    keys = [k for k in record.by_key if _related(k, field)]
    if len(keys) != 1 or keys[0] in record.base:
        return None
    key = keys[0]
    return _bind(field, record, qid, key)


def _bind(field: Field, record: Record, qid: str, key: str) -> Pair | None:
    facts = record.by_key[key]
    if len(facts) != 1:
        return None
    fact = facts[0]
    ref, value = fact.get("id"), fact.get("value")
    if not ref or record.facts.get(ref) is not fact or fact.get("auto_fill") is False:
        return None
    if type(value) not in (int, str) or not str(value).strip():
        return None
    if field.options and field.options.count(str(value)) != 1:
        return None
    proposal = {"decision": "fill", "value": str(value), "evidence_fact_ids": [ref]}
    if validate_external(field, proposal, record)["decision"] != "fill":
        return None
    return Pair(qid, field.label, key, ref, str(value))


def _request(route: str, body: Data) -> Data:
    connection = HTTPConnection("127.0.0.1", 11434, timeout=30)
    try:
        connection.request(
            "POST", "/api/" + route, json.dumps(body), {"Content-Type": "application/json"}
        )
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("Ollama request failed")
        result: object = json.loads(response.read(4_000_000))
        if not isinstance(result, dict):
            raise ValueError("Invalid Ollama response")
        return cast(Data, result)
    finally:
        connection.close()


def _check(model: str) -> None:
    if not re.fullmatch(r"[\w.\-]+(?::[\w.\-]+)?", model) or "cloud" in model.lower():
        raise ValueError("Use a local model")
    info = _request("show", {"model": model})
    if info.get("remote_model") or info.get("remote_host") or not info.get("model_info"):
        raise ValueError("Only installed local models are allowed")


def _classify(model: str, batch: list[Pair], usage: Data) -> list[bool]:
    rows = [[pair.label, pair.key] for pair in batch]
    schema = {
        "type": "array",
        "items": {"type": "boolean"},
        "minItems": len(rows),
        "maxItems": len(rows),
    }
    body = {
        "model": model,
        "stream": False,
        "think": False,
        "format": schema,
        "options": {"temperature": 0, "seed": 47, "num_predict": 128, "num_ctx": 4096},
        "messages": [
            {"role": "system", "content": INSTRUCTIONS},
            {
                "role": "user",
                "content": json.dumps(rows, ensure_ascii=False, separators=(",", ":")),
            },
        ],
    }
    usage["calls"] += 1
    result = _request("chat", body)
    usage["input"] += int(result["prompt_eval_count"])
    usage["output"] += int(result["eval_count"])
    values: object = json.loads(result["message"]["content"])
    if (
        not result.get("done")
        or result.get("done_reason") == "length"
        or not isinstance(values, list)
    ):
        raise ValueError("Incomplete response")
    decisions = cast(list[bool], values)
    if len(decisions) != len(rows) or any(type(x) is not bool for x in decisions):
        raise ValueError("Invalid decision batch")
    return decisions


def _exact(field: Field, pair: Pair) -> bool:
    domain, _, part = pair.key.partition(".")
    if field.hint or field.group or field.question or field.section.casefold() not in {"", domain}:
        return False
    if domain in {"employment", "work", "housing", "education"}:
        return False
    label = field.label.casefold().strip(" :*?").removeprefix("your ").removeprefix("preferred ")
    phrase = part.replace("_", " ")
    choices = {phrase, f"{domain} {phrase}"}
    if field.type == "date":
        choices.add(phrase + " date")
    return label in choices


def _batch(session: Session, seen: set[str], *, exact: bool) -> list[Pair]:
    result: list[Pair] = []
    for f in inspect_form(session.page).fields:
        qid = session.state["pending"].get(f.key)
        if qid and qid not in seen:
            seen.add(qid)
            pair = _candidate(f, session.record, qid)
            if pair and (not exact or _exact(f, pair)):
                result.append(pair)
            if len(result) >= 12:
                break
    return result


def read_form(session: Session, model: str | None) -> Data:
    return local_fill(session, model) if model else session.read()


def local_fill(session: Session, model: str) -> Data:
    session.compact = True
    report = session.read()
    seen: set[str] = set()
    usage: Data = {"model": model, "calls": 0, "input": 0, "output": 0, "seconds": 0.0}
    exact = model == "rules-only"
    for _ in range(12):
        if report["status"] != "needs_answers":
            break
        batch = _batch(session, seen, exact=exact)
        if not batch:
            break
        start = time.perf_counter()
        try:
            if not exact and not usage["calls"]:
                _check(model)
            decisions = [True] * len(batch) if exact else _classify(model, batch, usage)
            answers = [
                {"id": item.question, "value": item.value, "evidence": [item.ref]}
                for item, ok in zip(batch, decisions, strict=True)
                if ok
            ]
        except (OSError, HTTPException, ValueError, TypeError, KeyError):
            usage["error"] = "Local inference failed. Unresolved fields need review."
            break
        finally:
            usage["seconds"] += time.perf_counter() - start
        if answers:
            report = session.answer(answers, revision=report["revision"], remember=False)
    report.pop("record", None)
    report.pop("detail", None)
    report["local"] = usage
    return report
