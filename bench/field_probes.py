"""Offline field-level diagnostics. No remote markup or scripts execute."""

from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
from collections import Counter
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from formmatic.config import Config
from formmatic.session import Session
from playwright.sync_api import Page, sync_playwright

PROFILE = {
    "demographics": {"given_name": "Robin", "family_name": "Lane", "date_of_birth": "1991-07-12"},
    "contact": {
        "email": "robin@example.test",
        "phone": "5550102",
        "address": {
            "line": ["15 Bay St"],
            "city": "Oakland",
            "state": "CA",
            "postal_code": "94601",
        },
    },
    "facts": [
        {"fact_key": "social.employer", "id": "E1", "value": "Orchard Goods", "status": "known"}
    ],
}
MOZILLA = {
    "First Name": "Robin",
    "Last Name": "Lane",
    "Phone": "5550102",
    "Email": "robin@example.test",
    "Zip Code": "94601",
}
GYM = {
    "FirstName": "Robin",
    "LastName": "Lane",
    "FullName": "Robin Lane",
    "FullBirthDate": "1991-07-12",
    "EmailAddress": "robin@example.test",
    "HouseNumberAndStreetAddress": "15 Bay St",
    "City": "Oakland",
    "State": "CA",
    "Zip": "94601",
    "EmployerName": "Orchard Goods",
}
TAGS = {"email", "text", "tel", "number", "date", "search"}
KEEP = {
    "id",
    "class",
    "inputmode",
    "maxlength",
    "data-label",
    "aria-label",
    "placeholder",
    "autocomplete",
    "title",
    "name",
    "type",
}


class Controls(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.items: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "input":
            self.items.append({k: v for k, v in attrs if k in KEEP and v is not None})


def _control(attrs: dict[str, str]) -> str:
    if attrs.get("type", "text").lower() not in TAGS:
        return "<input disabled>"
    return "<input " + " ".join(f'{k}="{escape(v)}"' for k, v in attrs.items() if k in KEEP) + ">"


def _read(page: Page, config: Config, controls: list[str]) -> list[str]:
    page.goto("about:blank")
    page.set_content("<form>" + "".join(controls) + "</form>")
    Session(config, page).read()
    values: list[str] = page.locator("input").evaluate_all("xs=>xs.map(x=>x.value)")
    return values


def mozilla(page: Page, config: Config, path: Path, split: str) -> dict[str, Any]:
    rows = [
        row for row in map(json.loads, path.read_text().splitlines()) if row["ml_dataset"] == split
    ]
    counts: Counter[str] = Counter()
    by_label: Counter[str] = Counter()
    for start in range(0, len(rows), 80):
        batch = rows[start : start + 80]
        controls: list[str] = []
        for row in batch:
            parser = Controls()
            parser.feed(row["html_cleaned"])
            controls.append(
                _control(parser.items[0]) if len(parser.items) == 1 else "<input disabled>"
            )
        for row, value in zip(batch, _read(page, config, controls), strict=True):
            label = row["label"]
            expected = MOZILLA.get(label, "")
            counts["examples"] += 1
            counts["supported"] += bool(expected)
            if value and value == expected:
                counts["correct"] += 1
                by_label[label] += 1
            if value and value != expected:
                counts["wrong"] += 1
                by_label["unexpected " + label] += 1
    return {"split": split, "totals": dict(counts), "by_label": dict(by_label)}


def newsletters(page: Page, config: Config, root: Path) -> dict[str, Any]:
    results: dict[str, Any] = {}
    for task in ("240", "619", "1803", "1865", "2012", "2127", "2695"):
        path = root / "web" / (task + ".html")
        if not path.exists():
            results[task] = "unavailable"
            continue
        parser = Controls()
        parser.feed(path.read_text())
        controls = [_control(attrs) for attrs in parser.items if attrs.get("type") == "email"]
        if not controls:
            results[task] = "no static email input"
            continue
        values = [_read(page, config, [control])[0] for control in controls]
        results[task] = {"fields": len(values), "correct": values.count(MOZILLA["Email"])}
    return results


def document_fields(page: Page, config: Config, root: Path) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for index in range(10):
        path = root / "gym" / f"al_{index}_0.json"
        targets = json.loads(path.with_name(path.stem + "_targets.json").read_text())[
            "selected_ids"
        ]
        fields = [f for f in json.loads(path.read_text())["annotations"] if f["id"] in targets]
        labels = [re.sub(r"(?<=[a-z])(?=[A-Z])", " ", f["name"]).replace("_", " ") for f in fields]
        values = _read(page, config, [f"<label>{escape(label)}<input></label>" for label in labels])
        counts["documents"] += 1
        for field, value in zip(fields, values, strict=True):
            expected = GYM.get(field["name"], "")
            counts["targets"] += 1
            counts["supported"] += bool(expected)
            counts["correct"] += bool(value and value == expected)
            counts["unexpected"] += bool(value and value != expected)
    return dict(counts)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--split", choices=["validation", "testing"], default="testing")
    args = parser.parse_args()
    with (
        tempfile.TemporaryDirectory() as temp,
        sync_playwright() as pw,
        pw.chromium.launch() as browser,
    ):
        os.environ["FORMMATIC_HOME"] = temp
        os.environ.pop("FORMMATIC_MAPPINGS", None)
        path = Path(temp) / "record.json"
        path.write_text(json.dumps(PROFILE))
        config = Config(record=str(path))
        page = browser.new_page()
        page.route("**/*", lambda route: route.abort())
        print(
            json.dumps(
                {
                    "mozilla": mozilla(page, config, args.root / "moz.jsonl", args.split),
                    "webbench_controls": newsletters(page, config, args.root),
                    "formgym_annotated_labels": document_fields(page, config, args.root),
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
