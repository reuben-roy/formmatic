"""Measure the shipped writer, indexed recall and compact replies on disposable data."""

import json
import os
import statistics
import sys
import tempfile
import time
from functools import partial
from importlib import import_module
from pathlib import Path
from typing import Any, Protocol, cast
from unittest.mock import patch

from fill_tools.apply_form import apply_batch, apply_field
from fill_tools.inspect_form import inspect_form
from form_memory import FormMemory
from formmatic.session import Session
from playwright.sync_api import Page, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
measure = import_module("measure")


def writes(page: Page, count: int) -> dict[str, float]:
    html = "".join(f'<label>City<input id="c{i}"></label>' for i in range(count))
    elapsed: dict[str, list[float]] = {"playwright": [], "batch": []}
    for run in range(10):
        for arm in list(elapsed)[:: 1 if run % 2 else -1]:
            page.set_content(html)
            fields = inspect_form(page).fields
            plan = [(field, f"City {i}") for i, field in enumerate(fields)]
            page.evaluate("""() => {
                window.seen = new Set();
                document.oninput = e => seen.add(e.target.id);
            }""")
            start = time.perf_counter()
            if arm == "batch":
                assert apply_batch(page, plan) == [True] * count
            else:
                for field, value in plan:
                    apply_field(page, field, value)
            values = page.evaluate("Array.from(document.querySelectorAll('input'), e=>e.value)")
            duration = 1000 * (time.perf_counter() - start)
            assert values == [v for _, v in plan] and page.evaluate("seen.size") == count
            if run:
                elapsed[arm].append(duration)
    return {k: round(statistics.median(v), 3) for k, v in elapsed.items()}


class Store(Protocol):
    def remember(
        self, profile: str, answers: list[dict[str, Any]], *, record: dict[str, Any]
    ) -> Any: ...
    def entries(self, profile: str) -> list[dict[str, Any]]: ...


def lookup(db: FormMemory, count: int) -> dict[str, float]:
    profile = f"test-{count}"
    record: dict[str, Any] = measure.fixture(0)
    entries = [
        {"label": f"Badge {i}", "value": "Beagle", "evidence": ["P0001"]} for i in range(count)
    ]
    store = cast(Store, db)
    store.remember(profile, entries, record=record)
    assert len(store.entries(profile)) == count
    results: dict[str, float] = {}
    for kind, prefix in (("hit", "Badge"), ("miss", "Unit")):
        samples: list[float] = []
        fields = [{"label": f"{prefix} {i}"} for i in range(20)]
        for _ in range(5):
            start = time.perf_counter()
            rows = db.recall(profile, fields, record=record, suggest=False)
            samples.append(1000 * (time.perf_counter() - start))
            assert [r["status"] for r in rows] == [kind] * 20
        results[kind] = round(statistics.median(samples), 3)
    return results


def main() -> None:
    if "--patients" in sys.argv:
        with patch.object(measure, "Session", partial(Session, compact=True)):
            measure.main()
        return
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"FORMMATIC_HOME": home}),
        FormMemory(Path(home) / "answers.db") as db,
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch()
        page = browser.new_page()
        results = {
            "chromium": browser.version,
            "writes_ms": {n: writes(page, n) for n in (5, 25, 100)},
            "recall_ms": {n: lookup(db, n) for n in (20, 200, 2000)},
        }
        browser.close()
        print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
