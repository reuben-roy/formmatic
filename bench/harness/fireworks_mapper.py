"""Bench-only Fireworks mapper for fill_tools.pipeline.

This is benchmark harness code, not part of the shipped formmatic product.
The product pipeline takes any injected mapper; this one happens to call
Fireworks. Bench rules kept here (not in the product): sign-off and
staff-only fields are left for a person, and current-medication questions
list only active items.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import time
from dataclasses import dataclass

import httpx

ENDPOINT = "https://api.fireworks.ai/inference/v1/chat/completions"
BATCH = 12
PARALLEL = 4
GUARDED = re.compile(
    r"signature|\bsign here\b|\bsigned?\b|attest|initials|to consent|office use|staff|registrar|\bclerk\b|clinician id|for office",
    re.I,
)
SYSTEM = """You complete a form for a synthetic patient. You receive the questions and the relevant lines of the patient's record.
Return JSON only: {"answers":[{"field_key":"...","decision":"fill|needs_user_input|needs_review","value":...,"evidence_fact_ids":["..."],"reason":"..."}]}, one entry per question.

Rules:
- Use only what the record supports. Do not guess.
- If the record has no answer, use needs_user_input. If the fact is conflicted or expired, use needs_review. Either way value is null.
- For current medications, list only active ones, not past ones.
- evidence_fact_ids holds the id at the start of each record line used, such as F0012 or demographics.given_name.
- Where options are given, value must copy one option exactly. For type checks, value is a list of options.
- Convert units and date formats when the question asks. Dates are YYYY-MM-DD unless the question or hint gives another format.
- For type repeat, value is a list of rows, each an object keyed by the given columns, with one row per item."""


@dataclass
class Usage:
    prices: dict
    calls: int = 0
    input: int = 0
    cached: int = 0
    output: int = 0
    failed_calls: int = 0
    model_seconds: float = 0.0

    def add(self, usage: dict, seconds: float) -> None:
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
        self.calls += 1
        self.input += usage.get("prompt_tokens", 0) - cached
        self.cached += cached
        self.output += usage.get("completion_tokens", 0)
        self.model_seconds += seconds

    def row(self) -> dict:
        cost = (
            self.input * self.prices["input"]
            + self.cached * self.prices["cacheRead"]
            + self.output * self.prices["output"]
        ) / 1e6
        return {
            "model_calls": self.calls,
            "input": self.input,
            "cached": self.cached,
            "output": self.output,
            "cost_usd": cost,
            "failed_calls": self.failed_calls,
            "model_seconds": round(self.model_seconds, 2),
        }


def parse(text: str) -> dict:
    text = re.sub(r"^```(json)?|```$", "", text.strip(), flags=re.M).strip()
    start = text.find("{")
    return json.loads(text[start : text.rfind("}") + 1])


class BadReply(ValueError):
    """The model answered, but not with the JSON asked for. Asking again the same way at temperature 0 rarely helps."""


class FireworksMapper:
    def __init__(self, model: str, prices: dict):
        self.model = model
        self.usage = Usage(prices)

    def ask(self, client: httpx.Client, user: str) -> list[dict]:
        body = {
            "model": f"accounts/fireworks/models/{self.model}",
            "temperature": 0,
            "max_tokens": 16000,
            "reasoning_effort": "low",
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": user},
            ],
        }
        last = None
        for attempt in range(4):
            started = time.perf_counter()
            try:
                reply = client.post(
                    ENDPOINT,
                    json=body,
                    headers={
                        "Authorization": f"Bearer {os.environ['FIREWORKS_API_KEY']}"
                    },
                )
                if reply.status_code in (429, 500, 502, 503, 529):
                    raise httpx.HTTPError(f"status {reply.status_code}")
                reply.raise_for_status()
                data = reply.json()
            except (httpx.HTTPError, ValueError) as error:
                last = error
                self.usage.failed_calls += 1
                time.sleep(1.5 * (attempt + 1))
                continue
            self.usage.add(data.get("usage") or {}, time.perf_counter() - started)
            try:
                answers = parse(data["choices"][0]["message"]["content"] or "")[
                    "answers"
                ]
            except (ValueError, KeyError, TypeError, IndexError) as error:
                self.usage.failed_calls += 1
                raise BadReply(str(error)) from error
            if not isinstance(answers, list):
                self.usage.failed_calls += 1
                raise BadReply("answers is not a list")
            return answers
        raise RuntimeError(f"model call failed: {last}")

    def __call__(self, fields: list, record) -> dict[str, dict]:
        """{field key: answer}. Fields go in small batches at once, each with only the facts its questions need."""
        plan = {}
        askable = []
        for field in fields:
            if GUARDED.search(field.asked()):
                plan[field.key] = {
                    "decision": "needs_user_input",
                    "value": None,
                    "evidence_fact_ids": [],
                    "reason": "bench rule: sign-off and staff-only fields are left to a person",
                }
            else:
                askable.append(field)
        short = {f"f{i}": f for i, f in enumerate(askable, 1)}
        batches = [
            list(short.items())[i : i + BATCH] for i in range(0, len(short), BATCH)
        ]

        def one(batch) -> list[dict]:
            """A reply that cannot be read loses every answer in it, so the batch is asked again in halves. A single question
            that still fails gets no answer, and the validator sends it to review."""
            rows = [{**field.public(), "field_key": key} for key, field in batch]
            retrieved = record.retrieve([field.asked() for _, field in batch])
            # The record goes first: its identity lines are the same for every batch and form of this person, so with the
            # system prompt they make a prefix the provider can serve from its cache.
            user = f"Record:\n{retrieved}\n\nQuestions:\n{json.dumps(rows, indent=0)}"
            try:
                with httpx.Client(timeout=120) as client:
                    return self.ask(client, user)
            except BadReply:
                if len(batch) == 1:
                    return []
                middle = len(batch) // 2
                return one(batch[:middle]) + one(batch[middle:])

        with concurrent.futures.ThreadPoolExecutor(PARALLEL) as pool:
            for answers in pool.map(one, batches):
                for answer in answers:
                    if answer.get("field_key") in short:
                        plan[short[answer["field_key"]].key] = answer
        return plan
