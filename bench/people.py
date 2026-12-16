"""Generate paired-person browser cases. These variations share structure."""

from __future__ import annotations

import json
import os
import tempfile
from collections import Counter
from itertools import product
from pathlib import Path

from formmatic.config import Config
from formmatic.session import Session
from playwright.sync_api import sync_playwright

SUBJECTS = (
    "Coach",
    "Trustee",
    "Mentor",
    "Delegate",
    "Sitter",
    "Executor",
    "Chaperone",
    "Travel buddy",
    "Key holder",
    "Alternate driver",
)
LAYOUTS = (
    "<fieldset><legend>{}</legend>{}</fieldset>",
    "<section><h2>{}</h2>{}</section>",
    '<div role="group" aria-label="{}">{}</div>',
    "<fieldset><legend>{}</legend><section><h3>Contact details</h3>{}</section></fieldset>",
    "<div><h3>{}</h3>{}</div>",
)
LABELS = (
    ("First name", "Last name", "Email"),
    ("Given name", "Surname", "E-mail"),
    ("Prénom", "Nom de famille", "Courriel"),
    ("Nombre", "Apellido", "Correo electrónico"),
    ("Vorname", "Nachname", "E-Mail-Adresse"),
)
EXPECTED = ["Robin", "Lane", "robin@example.test"]


def run() -> Counter[str]:
    results: Counter[str] = Counter()
    with (
        tempfile.TemporaryDirectory() as tmp,
        sync_playwright() as pw,
        pw.chromium.launch() as browser,
    ):
        os.environ["FORMMATIC_HOME"] = tmp
        os.environ.pop("FORMMATIC_MAPPINGS", None)
        record = Path(tmp) / "synthetic.json"
        record.write_text(
            json.dumps(
                {
                    "demographics": {"given_name": EXPECTED[0], "family_name": EXPECTED[1]},
                    "contact": {"email": EXPECTED[2]},
                }
            )
        )
        config = Config(record=str(record))
        page = browser.new_page()
        for role, layout, labels, reverse, aria in product(
            SUBJECTS, LAYOUTS, LABELS, (0, 1), (0, 1)
        ):
            template = '<input aria-label="{}">' if aria else "<label>{}<input></label>"
            controls = "".join(template.format(label) for label in labels)
            blocks = [layout.format(subject, controls) for subject in ("Applicant", role)]
            page.goto("about:blank")
            page.set_content(
                "<form>" + "".join(reversed(blocks) if reverse else blocks) + "</form>"
            )
            Session(config, page, compact=True).read()
            values: list[str] = page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)")
            assert len(values) == 6
            own, other = (values[3:], values[:3]) if reverse else (values[:3], values[3:])
            results["cases"] += 1
            results["applicant_correct"] += sum(a == b for a, b in zip(own, EXPECTED, strict=True))
            results["wrong_person"] += sum(bool(v) for v in other)
            results["complete"] += int(own == EXPECTED and not any(other))
    return results


if __name__ == "__main__":
    print(json.dumps(run()))
