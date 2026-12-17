"""Exercise real browser fills with fixed inputs and no model or live site."""

import json
import os
import statistics
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fill_tools.apply_form import apply_batch, wait_for_reveal
from formmatic.config import Config
from formmatic.session import Session
from playwright.sync_api import sync_playwright

from bench.local_pairs import CASES, RECORD, pair


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    for key in tuple(os.environ):
        if key.startswith(("FORMMATIC_", "FORM_MEMORY_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("FORMMATIC_HOME", str(tmp_path))
    record = tmp_path / "record.json"
    record.write_text(json.dumps(RECORD))
    return Config(record=str(record), memory_db=str(tmp_path / "memory.db"))


def evidence(name: str, metrics: object) -> None:
    print(name, json.dumps(metrics))
    if directory := os.environ.get("CHECK_ARTIFACTS_DIR"):
        Path(directory, name + ".json").write_text(json.dumps(metrics, indent=2))


def test_zero_token_budget(config: Config) -> None:
    samples: dict[str, list[float]] = {case: [] for case in CASES}
    correct = 0
    assert len(samples) == 11
    with (
        sync_playwright() as pw,
        pw.chromium.launch() as browser,
        httpx.Client(trust_env=False) as client,
        patch("formmatic.local._request", side_effect=AssertionError("Unexpected model request")),
    ):
        page = browser.new_page()
        page.set_default_timeout(2000)
        for repeat in range(5):
            for case, times in samples.items():
                run = {"model": "rules-only", "case": case, "arm": "local", "repeat": repeat}
                result = pair(page, client, config, run)
                assert result["complete"] and result["wrong"] == 0, (case, repeat)
                assert result["correct"] == result["answerable"], (case, repeat)
                assert result["local"]["calls"] == result["input"] == result["output"] == 0
                correct += result["correct"]
                times.append(round(1000 * result["seconds"], 2))
    medians = {case: statistics.median(times) for case, times in samples.items()}
    total = sum(map(sum, samples.values()))
    evidence(
        "short-forms",
        {"correct": correct, "total_ms": total, "medians_ms": medians, "samples_ms": samples},
    )
    assert correct == 360
    assert max(medians.values()) <= 180, f"Short-form median exceeded 180 ms: {medians}"
    assert total <= 5500, f"55 short forms exceeded 5.5 seconds: {total} ms"


def test_static_contact(config: Config) -> None:
    with (
        sync_playwright() as pw,
        pw.chromium.launch() as browser,
        patch("formmatic.session.apply_batch", wraps=apply_batch) as batch,
        patch("formmatic.session.wait_for_reveal", wraps=wait_for_reveal) as wait,
    ):
        page = browser.new_page()
        page.set_content("""
        <script type="application/ld+json">{"name":"Club"}</script>
        <form onsubmit="window.sent=true;return false">
        <label>First name<input></label><label>Last name<input></label>
        <label>Email<input type=email></label><label>Phone<input type=tel></label>
        <button>Submit</button></form>
        """)
        result = Session(config, page, compact=True).read()
        assert result["status"] == "done" and "record" not in result
        assert not page.evaluate("window.sent")
        assert page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)") == [
            "Robin",
            "Lane",
            "robin@example.test",
            "5550101234",
        ]
        evidence("static", {"batches": batch.call_count, "waits": wait.call_count})
        assert batch.call_count == 1, "Static contact fields must use a single batch"
        assert len(batch.call_args.args[1]) == 4
        assert wait.call_count == 0, "Static contact forms must not wait for dynamic controls"
