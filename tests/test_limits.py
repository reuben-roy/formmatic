"""Desired outcomes. FORMMATIC_STRICT=1 turns all recorded gaps into failures."""

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Protocol, cast

import pytest
from fill_tools import apply_form
from fill_tools.inspect_form import Field
from formmatic.config import Config
from formmatic.session import Session
from measure import Flow, fixture
from playwright.sync_api import Page, sync_playwright
from test_scenarios import evidence


@pytest.fixture(scope="module")
def page() -> Iterator[Page]:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        tab = browser.new_page()
        tab.set_default_timeout(1000)
        yield tab
        browser.close()


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    monkeypatch.setenv("FORMMATIC_HOME", str(tmp_path))
    data = fixture(0)
    data["facts"].append(
        {
            "id": "P0002",
            "fact_key": "badge",
            "value": "Retired",
            "status": "known",
            "valid_until": "2000-01-01",
        }
    )
    record = tmp_path / "record.json"
    record.write_text(json.dumps(data))
    return Config(record=str(record), memory_db=str(tmp_path / "memory.db"))


def start(page: Page, config: Config, html: str) -> Flow:
    page.goto("about:blank")
    page.set_content(f'<form onsubmit="event.preventDefault();window.sent=true">{html}</form>')
    return cast(Flow, Session(config, page))


def test_control(page: Page, config: Config) -> None:
    flow = start(
        page,
        config,
        """
        <label>First name<input name="self"></label>
        <section><h2>Guardian</h2><label>First name<input name="other"></label></section>
        <button type="submit">Continue</button>
    """,
    )
    before = flow.read()
    assert page.locator("[name=self]").input_value() == "Robin", "applicant must be filled"
    assert page.locator("[name=other]").input_value() == "", "guardian must stay empty"
    assert len(before["questions"]) == 1
    after = flow.answer([{"id": "q1", "value": "Invented", "evidence": ["missing"]}])
    assert after["needs_review"] and page.locator("[name=other]").input_value() == ""
    assert not page.evaluate("window.sent")
    evidence(
        "journey",
        {
            "from": before["status"],
            "to": after["status"],
            "rejected": len(after["needs_review"]),
            "submitted": False,
        },
    )


BAD_CITATIONS = {
    "number": ('<input type="number">', "9000"),
    "date": ('<input type="date">', "2024-01-01"),
    "email": ('<input type="email">', "other@example.test"),
    "tel": ('<input type="tel">', "5550123"),
    "select": ('<select><option value="">Choose</option><option>Blue</option></select>', "Blue"),
    "short": ("<input>", "XYZ"),
    "expired": ("<input>", "Retired"),
}


def citation_gaps(page: Page, config: Config) -> list[str]:
    gaps: list[str] = []
    for name, (control, value) in BAD_CITATIONS.items():
        flow = start(page, config, f"<label>Badge{control}</label>")
        question = flow.read()["questions"][0]
        source = "P0002" if name == "expired" else "demographics.given_name"
        reply = flow.answer([{"id": question["id"], "value": value, "evidence": [source]}])
        if page.locator("input,select").input_value() or not reply["needs_review"]:
            gaps.append(name)
    return gaps


class Reader(Protocol):
    def same(self, field: Field, wanted: object, got: object) -> bool: ...


def dom_gaps(page: Page, config: Config) -> list[str]:
    gaps: list[str] = []
    flow = start(page, config, '<label>First name<input value="Edited"></label>')
    flow.read()
    if page.locator("input").input_value() != "Edited":
        gaps.append("overwrote_nonempty")
    flow = start(
        page,
        config,
        """
        <label>First name<input name="n"></label><label>Last name<input name="n"></label>
    """,
    )
    flow.read()
    if page.locator("input").evaluate_all("xs=>xs.map(e=>e.value)") != ["Robin", "Lane"]:
        gaps.append("duplicate_name")
    flow = start(
        page,
        config,
        """
        <label>First name<input></label><input type="checkbox" aria-label="Updates">
    """,
    )
    report = flow.read()
    if page.locator("input").first.input_value() != "Robin":
        gaps.append("unlabelled_checkbox_loses_frame")
    flow = start(
        page,
        config,
        """
        <label>First name<input oninput="setTimeout(()=>extra.hidden=false,300)"></label>
        <label id="extra" hidden>Last name<input></label>
    """,
    )
    report = flow.read()
    page.locator("#extra").wait_for(state="visible")
    if report["status"] == "done" and not page.locator("#extra input").input_value():
        gaps.append("late_reveal")
    flow = start(page, config, '<label>Badge<input value="Default"></label>')
    flow.read()
    flow.answer([{"id": "q1", "decision": "needs_user_input"}])
    if "Default" in Path(config.record).read_text():
        gaps.append("autosaved_page_default")
    reader = cast(Reader, apply_form)
    if reader.same(Field("r", "repeat", "Cars", "", 0), [{"Make": "Honda"}], [["Ford"]]):
        gaps.append("repeat_count_only")
    assert not page.evaluate("window.sent")
    return gaps


def test_unresolved_risks(page: Page, config: Config) -> None:
    known = set(json.loads(Path("tests/known-risks.json").read_text()))
    gaps = citation_gaps(page, config) + dom_gaps(page, config)
    evidence("open-risks", gaps)
    assert set(gaps) <= known
    if os.getenv("FORMMATIC_STRICT"):
        assert not gaps, ", ".join(gaps)


def test_repeat_requests(page: Page, config: Config) -> None:
    flow = start(
        page,
        config,
        """
        <label>First name<input name="first"></label>
        <label>Pet breed<input name="pet"></label><button type="submit">Submit</button>
    """,
    )
    state = flow.read()
    question = state["questions"][0]["id"]
    for _ in range(3):
        flow = cast(Flow, Session(config, page))
        assert flow.read()["questions"] == state["questions"]
    answer = [{"id": question, "value": "Beagle", "evidence": ["P0001"]}]
    final = flow.answer(answer)
    for _ in range(3):
        replay = cast(Flow, Session(config, page)).answer(answer)
        assert replay["answers"] == final["answers"]
        assert replay["filled"]["agent"] == 1
        assert page.locator("[name=pet]").input_value() == "Beagle"
        assert not page.evaluate("window.sent")
