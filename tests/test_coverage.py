"""Exercise the frozen score contract on every host and the actual corpus where available."""

import json
from pathlib import Path

import pytest
from formmatic.config import Config
from measure import corpus
from playwright.sync_api import sync_playwright
from test_scenarios import evidence

from bench.coverage_check import FLOOR, METRICS, verify


def test_coverage_contract(tmp_path: Path) -> None:
    forms: dict[str, dict[str, int]] = json.loads(FLOOR.read_text())
    for row in forms.values():
        row.update(wrong=0, unsafe=0, fabricated=0)
    total = {metric: sum(row[metric] for row in forms.values()) for metric in METRICS}
    assert total["answerable_correct"] == 4220 and total["full_form"] == 16
    path = tmp_path / "report.json"

    def check() -> None:
        data = {"forms": forms, "total": {**total, "tokens": 0}}
        path.write_text(json.dumps({"first_call": data}))
        verify(path)

    check()
    forms["primary_care_registration"]["answerable_correct"] -= 1
    forms["dental_new_patient"]["answerable_correct"] += 1
    with pytest.raises(ValueError, match="Regression on primary_care_registration"):
        check()


def test_complex_forms(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = Path("bench/harness/data/synthea_passports.json")
    site = Path("bench/site")
    if not data.exists() and not site.exists():
        evidence("coverage", {"scope": "Score contract only. Private fixtures are absent."})
        return
    assert data.is_file() and site.is_dir(), "Incomplete complex form fixtures"
    monkeypatch.setenv("FORMMATIC_HOME", str(tmp_path))
    monkeypatch.delenv("FORMMATIC_MAPPINGS", raising=False)
    monkeypatch.delenv("FORMMATIC_FIELD_MODEL", raising=False)
    config = Config(record=str(tmp_path / "person.json"), memory_db=str(tmp_path / "memory.db"))
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        page = browser.new_page()
        page.set_default_timeout(2000)
        report = corpus(page, config, 30)
    evidence("coverage", report)
    path = tmp_path / "report.json"
    path.write_text(json.dumps({"first_call": report}))
    verify(path)
