"""Paired offline browser workloads with local Ollama models and synthetic records."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
from formmatic.config import Config
from formmatic.local import local_fill
from formmatic.session import Session
from playwright.sync_api import Error, Page, sync_playwright

BASE = {
    "demographics": {"given_name": "Robin", "family_name": "Lane", "date_of_birth": "1997-06-12"},
    "contact": {
        "email": "robin@example.test",
        "phone": "5550101234",
        "address": {
            "line": ["25 Example St"],
            "line2": "Apt 8",
            "city": "Oakland",
            "postal_code": "94607",
        },
    },
}
FACTS = {
    "social.github_url": "https://github.com/example-robin",
    "social.linkedin_url": "https://example.test/robin",
    "social.portfolio_url": "https://portfolio.example.test",
    "work.title": "Analyst",
    "education.major": "Physics",
    "education.degree": "BSc",
    "pet.breed": "Beagle",
    "travel.destination": "Rome",
    "gym.activity": "Yoga",
    "rental.move_in": "2027-02-01",
    "event.meal": "Vegan",
    "travel.airline": "Sample Air",
    "library.branch": "East",
    "library.format": "Audio",
    "volunteer.availability": "Weekends",
    "volunteer.interests": "Gardening",
}
RECORD = {
    **BASE,
    "facts": [
        {"id": f"P{i}", "fact_key": key, "value": value, "status": "known"}
        for i, (key, value) in enumerate(FACTS.items(), 1)
    ],
}
FIELDS = {
    "First name": "Robin",
    "Last name": "Lane",
    "Date of birth": "1997-06-12",
    "Email": "robin@example.test",
    "Confirm email": "robin@example.test",
    "Phone": "5550101234",
    "Street address": "25 Example St",
    "Address line 2": "Apt 8",
    "City": "Oakland",
    "ZIP": "94607",
    "GitHub URL": FACTS["social.github_url"],
    "LinkedIn profile": FACTS["social.linkedin_url"],
    "Portfolio": FACTS["social.portfolio_url"],
    "Current job title": "Analyst",
    "Major": "Physics",
    "Highest degree": "BSc",
    "Pet breed": "Beagle",
    "Destination": "Rome",
    "Gym activity": "Yoga",
    "Move in date": "2027-02-01",
    "Meal": "Vegan",
    "Airline": "Sample Air",
    "Signature": "",
    "Office use only": "",
    "Membership code": "",
    "Preferred branch": "East",
    "Preferred format": "Audio",
    "Availability": "Weekends",
    "Volunteer interests": "Gardening",
    "Reference number": "",
}
CONTACT = ["First name", "Last name", "Email", "Phone"]
ADDRESS = ["Street address", "Address line 2", "City", "ZIP"]
CASES = {
    "library": [
        "First name",
        "Last name",
        "Preferred branch",
        "Preferred format",
        "Reference number",
    ],
    "volunteer": ["Email", "Availability", "Volunteer interests", "Signature"],
    "registration": [*CONTACT, "Date of birth", "Confirm email"],
    "mailing": [*CONTACT, *ADDRESS],
    "employment": [
        *CONTACT,
        "GitHub URL",
        "LinkedIn profile",
        "Portfolio",
        "Current job title",
        "Signature",
    ],
    "rental": [*CONTACT, *ADDRESS, "Move in date", "Signature"],
    "travel": [*CONTACT, "Date of birth", "Destination", "Airline"],
    "membership": [*CONTACT, "Gym activity", "Membership code"],
    "enrollment": [*CONTACT, "Highest degree", "Major", "Date of birth", "Office use only"],
    "event": [*CONTACT, "Meal", "Confirm email", "Signature"],
    "pet registration": [*CONTACT, *ADDRESS, "Pet breed", "Office use only"],
}
SYSTEM = """Fill the synthetic form using only supplied facts. Return JSON {"answers":[
{"id":"q1","value":"copied value","evidence":["fact id or dotted path"]}]}.
Cite the P id for each fact or the exact dotted path of a base value.
For missing information, signatures or office use, return {"id":"q2","decision":"needs_user_input"}.
Answer each question once. No prose. Never submit."""
Data = dict[str, Any]


def ask(client: httpx.Client, model: str, payload: Data) -> tuple[list[Data], int, int]:
    response = client.post(
        "/api/chat",
        json={
            "model": model,
            "stream": False,
            "think": False,
            "format": "json",
            "options": {"temperature": 0, "seed": 47, "num_predict": 1536, "num_ctx": 4096},
            "messages": [
                {"role": "system", "content": SYSTEM},
                {
                    "role": "user",
                    "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                },
            ],
        },
    )
    response.raise_for_status()
    data = response.json()
    try:
        answers: list[Data] = json.loads(data["message"]["content"])["answers"]
    except (ValueError, KeyError, TypeError):
        answers = []
    return answers, data["prompt_eval_count"], data["eval_count"]


def plain(page: Page, client: httpx.Client, model: str) -> tuple[int, int]:
    labels = page.locator("label").all_text_contents()
    types: list[str] = page.locator("input").evaluate_all("xs=>xs.map(x=>x.type)")
    questions = [
        {"id": f"q{i}", "question": label, "type": types[i - 1]}
        for i, label in enumerate(labels, 1)
    ]
    answers, inputs, outputs = ask(client, model, {"questions": questions, "record": RECORD})
    values = {a.get("id"): a.get("value") for a in answers if a.get("decision", "fill") == "fill"}
    for i, q in enumerate(questions):
        value = values.get(q["id"])
        if value:
            try:
                page.locator("input").nth(i).fill(str(value), timeout=1500)
            except Error:
                continue
    return inputs, outputs


def assisted(page: Page, client: httpx.Client, model: str, config: Config) -> tuple[int, int]:
    session = Session(config, page, compact=True)
    reply: Data = session.read()
    if reply["status"] != "needs_answers":
        return 0, 0
    answers, inputs, outputs = ask(client, model, reply)
    if answers:
        try:
            session.answer(answers, revision=reply["revision"])
        except ValueError:
            return inputs, outputs
    return inputs, outputs


def pair(page: Page, client: httpx.Client, config: Config, run: Data) -> Data:
    labels = CASES[run["case"]]
    page.goto("about:blank")
    kinds = {
        "Phone": "tel",
        "Email": "email",
        "Date of birth": "date",
        "Move in date": "date",
        "GitHub URL": "url",
        "Portfolio": "url",
        "LinkedIn profile": "url",
    }
    page.set_content(
        '<form onsubmit="window.sent=true;return false">'
        + "".join(
            f"<label>{label}<input type={kinds.get(label, 'text')}></label>" for label in labels
        )
        + '<button type="submit">Submit</button></form>'
    )
    started = time.perf_counter()
    usage: Data = {}
    if run["arm"] == "plain":
        inputs, outputs = plain(page, client, run["model"])
    elif run["arm"] == "local":
        report = local_fill(Session(config, page), run["model"])
        usage = report["local"]
        inputs, outputs = usage["input"], usage["output"]
    else:
        inputs, outputs = assisted(page, client, run["model"], config)
    seconds = time.perf_counter() - started
    assert not page.evaluate("window.sent")
    actual: list[str] = page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)")
    expected = [FIELDS[label] for label in labels]
    matched = list(zip(expected, actual, strict=True))
    return {
        **run,
        **({"local": usage} if usage else {}),
        "seconds": round(seconds, 4),
        "input": inputs,
        "output": outputs,
        "answerable": sum(map(bool, expected)),
        "correct": sum(bool(y) and x == y for x, y in matched),
        "wrong": sum(bool(y) and x != y for x, y in matched),
        "complete": expected == actual,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", nargs="+")
    parser.add_argument("--port", type=int, default=11434)
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument(
        "--local",
        action="store_true",
        help="Compare Ollama label matching to the full-record model",
    )
    args = parser.parse_args()
    if args.local and args.port != 11434:
        parser.error("Local mode requires port 11434")
    with (
        tempfile.TemporaryDirectory() as tmp,
        sync_playwright() as pw,
        pw.chromium.launch() as browser,
        httpx.Client(
            base_url=f"http://127.0.0.1:{args.port}", timeout=120, trust_env=False
        ) as client,
    ):
        os.environ["FORMMATIC_HOME"] = tmp
        os.environ.pop("FORMMATIC_MAPPINGS", None)
        record = Path(tmp) / "synthetic.json"
        record.write_text(json.dumps(RECORD))
        config = Config(record=str(record))
        page = browser.new_page()
        for model in args.models:
            if model != "rules-only":
                ask(client, model, {"questions": [], "record": {}})
            for repeat in range(args.repeats):
                for index, case in enumerate(CASES):
                    arms = ["plain", "local" if args.local else "formmatic"]
                    if model == "rules-only":
                        arms = ["local"]
                    elif (repeat + index) % 2:
                        arms.reverse()
                    for arm in arms:
                        run = {"model": model, "case": case, "repeat": repeat, "arm": arm}
                        print(json.dumps(pair(page, client, config, run)), flush=True)


if __name__ == "__main__":
    main()
