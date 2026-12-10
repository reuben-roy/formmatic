"""python -m fill_tools --cdp PORT --url URL --record FILE --out FILE [--memory DB --profile ID] [--no-direct]

Runs the deterministic pipeline (direct record answers, memory, validation)
with no model mapper: fields code and memory cannot answer are reported for
review. A host that wants model answers calls fill_tools.pipeline.fill_form
with its own mapper injected. --passport is accepted as an alias of --record.

--memory needs the form-memory package (packages/form-memory) on the path."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

from .pipeline import fill_form
from .record import Record

ap = argparse.ArgumentParser()
ap.add_argument("--cdp", required=True)
ap.add_argument("--url", required=True)
ap.add_argument(
    "--record",
    "--passport",
    dest="record",
    required=True,
    help="the person's record JSON",
)
ap.add_argument("--out", required=True)
ap.add_argument(
    "--memory", help="form-memory database; answers found there skip the mapper"
)
ap.add_argument("--profile", default="default", help="whose answers, within the memory")
ap.add_argument(
    "--no-direct",
    action="store_true",
    help="do not answer record identity fields in code",
)
args = ap.parse_args()
memory = None
if args.memory:
    from form_memory import FormMemory

    memory = FormMemory(args.memory)
with sync_playwright() as pw:
    browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{args.cdp}")
    page = next(
        p for c in browser.contexts for p in c.pages if p.url.startswith(args.url)
    )
    report = fill_form(
        page,
        Record(json.loads(Path(args.record).read_text())),
        memory=memory,
        profile=args.profile,
        direct=not args.no_direct,
    )
    browser.close()
if memory is not None:
    memory.close()
Path(args.out).write_text(json.dumps(report, indent=1))
print(
    "filled",
    len(report["answers"]),
    "held",
    len(report["needs_review"]),
    "blocked",
    len(report["blocked"]),
    "errors",
    len(report["errors"]),
)
