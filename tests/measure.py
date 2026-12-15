"""Local experiments with disposable records. No model calls or live websites."""

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from collections import Counter
from importlib import import_module
from pathlib import Path
from typing import Any, Protocol, cast
from unittest.mock import patch

import tiktoken
from fill_tools import apply_form
from fill_tools.inspect_form import Field
from form_memory import FormMemory
from formmatic.config import Config
from formmatic.session import Session
from playwright.sync_api import Page, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
ENC = tiktoken.get_encoding("o200k_base")
Data = dict[str, Any]


class Flow(Protocol):
    def read(self) -> Data: ...
    def answer(self, answers: list[Data]) -> Data: ...


class Store(Protocol):
    def remember(self, profile: str, answers: list[Data], *, record: Data) -> Data: ...
    def entries(self, profile: str) -> list[Data]: ...
    def recall(self, profile: str, fields: list[Data], *, record: Data) -> list[Data]: ...


def tokens(value: object) -> int:
    return len(ENC.encode_ordinary(json.dumps(value)))


def corpus(page: Page, config: Config, n: int) -> Data:
    sys.path.insert(0, str(ROOT / "bench/harness"))
    check_forms = import_module("check_forms")
    forms = import_module("forms")
    passports = import_module("passports")
    score = import_module("score")
    serve = import_module("serve")

    people, splits = passports.load(), passports.splits()
    totals: dict[str, Counter[str]] = {}
    with serve.start() as server:
        try:
            for name, form in forms.all_forms().items():
                stat: Counter[str] = Counter()
                totals[name] = stat
                for sid in splits[form.split][:n]:
                    person = people[sid]
                    assert person["is_synthetic"] is True
                    Path(config.record).write_text(json.dumps(person))
                    page.goto(f"http://127.0.0.1:{server.server_port}/{name}/")
                    with FormMemory(config.memory_db) as memory:
                        response = cast(Flow, Session(config, page, memory)).read()
                    result = score.score(form, person, check_forms.read(page))
                    assert not result["submitted"]
                    for key in (
                        "answerable",
                        "answerable_correct",
                        "wrong",
                        "unsafe",
                        "fabricated",
                        "full_form",
                        "missed",
                    ):
                        stat[key] += result[key]
                    stat["calls"] += 1
                    stat["questions"] += len(response.get("questions", []))
                    stat["tokens"] += tokens(response)
                    stat["without_instructions"] += tokens(
                        {k: v for k, v in response.items() if k not in ("note", "how_to_answer")}
                    )
                    stat["record_tokens"] += tokens(response.get("record", ""))
                    stat["lines"] += len(response.get("record", "").splitlines())
        finally:
            server.shutdown()
    return {"forms": totals, "total": sum(totals.values(), Counter[str]())}


def fixture(count: int) -> Data:
    return {
        "demographics": {"given_name": "Robin", "family_name": "Lane"},
        "contact": {"email": "robin@example.test", "address": {"city": "Oakland"}},
        "facts": [
            {"id": "P0001", "fact_key": "pet.breed", "value": "Beagle"},
            *[
                {"id": f"X{i}", "fact_key": f"archive.item_{i}", "value": f"Note number {i}"}
                for i in range(count)
            ],
        ],
    }


def payload(page: Page, config: Config, count: int) -> Data:
    Path(config.record).write_text(json.dumps(fixture(count)))
    page.goto("about:blank")
    page.set_content('<label>Pet breed<input name="pet"></label>')
    session = cast(Flow, Session(config, page))
    reply = session.read()
    key = reply["questions"][0]["question"].lower().replace(" ", ".")
    relevant = [s for s in reply["record"].splitlines() if s.split()[1] == key]
    assert len(relevant) == 1 and "Beagle" in relevant[0]
    scoped = {**reply, "record": relevant[0]}
    compact = {k: scoped[k] for k in ("status", "questions", "record")}
    ref, _, _, raw = relevant[0].split(maxsplit=3)
    answer = {"id": compact["questions"][0]["id"], "value": json.loads(raw), "evidence": [ref]}
    result = session.answer([answer])
    assert result["status"] == "done" and page.locator("input").input_value() == "Beagle"
    return {"current": tokens(reply), "scoped": tokens(scoped), "minimal": tokens(compact)}


BATCH = """entries => {
  for (const [selector, value] of entries) {
    const box = document.querySelector(selector);
    if (!box || box.value || box.disabled || box.readOnly || box.type !== 'text')
      throw Error('ineligible field');
    box.value = value;
    box.dispatchEvent(new Event('input', {bubbles: true}));
    box.dispatchEvent(new Event('change', {bubbles: true}));
  }
}"""


class Writer(Protocol):
    def apply_field(self, page: Page, field: Field, value: str) -> None: ...


def speed(page: Page, count: int, runs: int) -> Data:
    inputs = [Field(str(i), "text", "City", f"#c{i}", 0) for i in range(count)]
    html = "".join(f'<label>City<input id="c{i}"></label>' for i in range(count))
    plan = [(f.selector, f"City {i}") for i, f in enumerate(inputs)]
    times: dict[str, list[float]] = {"current": [], "batch": []}
    for run in range(runs + 1):
        for arm in list(times)[:: 1 if run % 2 else -1]:
            page.set_content(html)
            page.evaluate("""() => {
                window.seen = new Set();
                document.oninput = e => seen.add(e.target.id);
            }""")
            start = time.perf_counter()
            if arm == "batch":
                page.evaluate(BATCH, plan)
            else:
                for field, (_, value) in zip(inputs, plan, strict=True):
                    cast(Writer, apply_form).apply_field(page, field, value)
            values = page.evaluate(
                "() => Array.from(document.querySelectorAll('input'), e=>e.value)"
            )
            elapsed = 1000 * (time.perf_counter() - start)
            assert values == [v for _, v in plan] and page.evaluate("seen.size") == count
            if run:
                times[arm].append(round(elapsed, 3))
    return {k: {"median_ms": statistics.median(v), "samples_ms": v} for k, v in times.items()}


def recall(config: Config, count: int) -> Data:
    with FormMemory(config.memory_db) as db:
        memory = cast(Store, db)
        profile = f"test-{count}"
        record = fixture(0)
        entries = [
            {"label": f"Badge {i}", "value": "Beagle", "evidence": ["P0001"]} for i in range(count)
        ]
        memory.remember(profile, entries, record=record)
        assert len(memory.entries(profile)) == count
        results: Data = {}
        for kind, prefix in (("hit", "Badge"), ("miss", "Unit")):
            fields = [{"label": f"{prefix} {i}"} for i in range(20)]
            samples: list[float] = []
            for _ in range(5):
                start = time.perf_counter()
                rows = memory.recall(profile, fields, record=record)
                samples.append(1000 * (time.perf_counter() - start))
                assert [r["status"] for r in rows] == [kind] * 20
            results[kind] = round(statistics.median(samples), 3)
        return results


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--patients", type=int, default=0)
    parser.add_argument("--runs", type=int, default=9)
    args = parser.parse_args()
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"FORMMATIC_HOME": home}),
        sync_playwright() as pw,
    ):
        config = Config(record=f"{home}/record.json", memory_db=f"{home}/memory.db")
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_default_timeout(2000)
        report: Data = {"chromium": browser.version}
        if args.patients:
            report["first_call"] = corpus(page, config, args.patients)
        else:
            report["tokens"] = {n: payload(page, config, n) for n in (0, 10, 100, 1000)}
            report["writes"] = {n: speed(page, n, args.runs) for n in (5, 25, 100)}
            report["recall_ms"] = {n: recall(config, n) for n in (20, 200, 2000)}
        browser.close()
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
