"""Compare observed DOM values, including fields that must remain empty."""

import json
import os
from collections import Counter
from collections.abc import Callable
from itertools import product
from pathlib import Path
from typing import Protocol, cast
from unittest.mock import patch

import pytest
from fill_tools import inspect_form as inspection
from fill_tools.inspect_form import Field, FormSchema
from form_memory.text import canonical
from formmatic.config import Config
from formmatic.session import Session
from measure import Flow, payload, speed
from playwright.sync_api import Page, sync_playwright

VARIANTS = {
    "given-name": ("First name", "Given name", "Forename", "Nombre", "Prénom"),
    "family-name": ("Last name", "Surname", "Family name", "Apellido", "Nom"),
    "bday": ("Date of birth", "DOB", "Birthday", "Fecha de nacimiento", "Naissance"),
    "email": ("Email", "Email address", "E-mail", "Correo electrónico", "Courriel"),
    "tel": ("Phone", "Telephone", "Mobile number", "Teléfono", "Téléphone"),
    "address-line1": ("Street address", "Address", "Address line 1", "Dirección", "Rue"),
    "address-level2": ("City", "Town", "Locality", "Ciudad", "Ville"),
    "address-level1": ("State", "State or province", "Region", "Estado", "Région"),
    "postal-code": ("ZIP", "Postal code", "Postcode", "Código postal", "Code postal"),
    "country": ("Country", "Your country", "Nation", "País", "Pays"),
}
VALUES = {
    "given-name": "Robin",
    "family-name": "Lane",
    "bday": "1991-01-01",
    "email": "robin@example.test",
    "tel": "5550101",
    "address-line1": "15 Bay St",
    "address-level2": "Oakland",
    "address-level1": "CA",
    "postal-code": "94601",
    "country": "US",
}
RECORD = {
    "demographics": {"given_name": "Robin", "family_name": "Lane", "date_of_birth": "1991-01-01"},
    "contact": {
        "email": "robin@example.test",
        "phone": "5550101",
        "address": {
            "line": ["15 Bay St"],
            "city": "Oakland",
            "state": "CA",
            "postal_code": "94601",
            "country": "US",
        },
    },
}
CONTEXTS = (
    ("section", "h2", "About you", True),
    ("fieldset", "legend", "Applicant", True),
    ("section", "h2", "Emergency contact", False),
    ("fieldset", "legend", "Guardian", False),
    ("div", "h3", "Previous landlord", False),
)
LABELS = (
    '<label for="{i}">{label}</label><input id="{i}" {attr}>',
    '<label>{label}<input id="{i}" {attr}></label>',
    '<input id="{i}" aria-label="{label}" {attr}>',
    '<span id="s{i}">{label}</span><input id="{i}" aria-labelledby="s{i}" {attr}>',
)
HINTS = """() => Object.fromEntries(Array.from(document.querySelectorAll('input'), e => [
  e.id, [e.autocomplete, e.closest('fieldset,section,div')
    ?.querySelector('legend,h1,h2,h3,h4')?.textContent || '']
]))"""


class Inspector(Protocol):
    def inspect_form(self, page: Page) -> FormSchema: ...


class Schema(Protocol):
    fields: list[Field]


inspect_page = cast(Inspector, inspection).inspect_form
AUTOFILL = {
    "given-name": "First name",
    "family-name": "Last name",
    "bday": "Date of birth",
    "email": "Email",
    "tel": "Phone",
    "address-line1": "Street address",
    "address-level2": "City",
    "address-level1": "State",
    "postal-code": "Postal code",
    "country": "Country",
}
ALIASES = {canonical(label): label for label in AUTOFILL.values()}


def enriched(page: Page) -> FormSchema:
    schema = inspect_page(page)
    hints = page.evaluate(HINTS)
    fields = cast(Schema, schema).fields
    for field in fields:
        key = field.selector.removeprefix('[id="').removesuffix('"]')
        token, heading = hints[key]
        field.section = heading
        field.label = AUTOFILL.get(token) or ALIASES.get(canonical(field.label), field.label)
    return schema


def batch_cases(wrapper: str, heading: str, subject: str, own: bool) -> tuple[str, list[str]]:
    markup: list[str] = []
    expected: list[str] = []
    for token, labels in VARIANTS.items():
        for label, pattern, hint in product(labels, LABELS, (True, False)):
            attr = f'autocomplete="{token}"' if hint else ""
            markup.append(pattern.format(i=f"f{len(markup)}", label=label, attr=attr))
            expected.append(VALUES[token] if own else "")
    title = f"<{heading}>{subject}</{heading}>"
    return f"<{wrapper}>{title}{''.join(markup)}</{wrapper}>", expected


def observe(page: Page, config: Config, prototype: bool) -> dict[str, int]:
    counts: Counter[str] = Counter()
    inspect: Callable[[Page], FormSchema] = enriched if prototype else inspect_page
    with patch("formmatic.session.inspect_form", inspect):
        for context in CONTEXTS:
            html, expected = batch_cases(*context)
            page.goto("about:blank")
            page.set_content(html)
            result = cast(Flow, Session(config, page)).read()
            assert result["status"] in ("needs_answers", "done")
            actual: list[str] = page.evaluate(
                "() => Array.from(document.querySelectorAll('input'), e=>e.value)"
            )
            for wanted, got in zip(expected, actual, strict=True):
                if wanted:
                    counts["correct" if wanted == got else "wrong" if got else "missed"] += 1
                else:
                    counts["wrong_person" if got else "held"] += 1
    return dict(counts)


def evidence(name: str, values: object) -> None:
    print(name, json.dumps(values))
    if directory := os.environ.get("CHECK_ARTIFACTS_DIR"):
        Path(directory, name + ".json").write_text(json.dumps(values, indent=2))


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    monkeypatch.setenv("FORMMATIC_HOME", str(tmp_path))
    record = tmp_path / "record.json"
    record.write_text(json.dumps(RECORD))
    return Config(record=str(record), memory_db=str(tmp_path / "memory.db"))


def test_matrix(config: Config) -> None:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_default_timeout(2000)
        current = observe(page, config, False)
        proposed = observe(page, config, True)
        evidence("matrix", {"current": current, "prototype": proposed})
        assert sum(current.values()) == sum(proposed.values()) == 2000
        assert current.get("wrong", 0) == 0
        assert current["correct"] >= 368
        assert current.get("wrong_person", 0) <= (0 if os.getenv("FORMMATIC_STRICT") else 368)
        assert proposed.get("wrong_person", 0) == proposed.get("wrong", 0) == 0
        assert proposed["correct"] >= 600
        browser.close()


def test_scripting(config: Config) -> None:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        sizes = payload(page, config, 100)
        assert sizes["current"] <= (340 if os.getenv("FORMMATIC_STRICT") else 1928)
        assert sizes["scoped"] <= 340 and sizes["minimal"] < 65
        evidence("scripting", {"tokens": sizes, "writes": speed(page, 25, 3)})
        browser.close()
