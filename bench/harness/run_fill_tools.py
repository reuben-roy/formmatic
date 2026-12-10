"""Bench runner for the fill-tools pipeline with the Fireworks mapper injected.

    python run_fill_tools.py --cdp PORT --url URL --passport FILE --model NAME --prices JSON --out FILE [--memory DB --profile ID] [--no-direct]

Bench-only: the shipped fill_tools CLI takes no model; the benchmark injects
its provider here. --memory needs the form-memory package on the path.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fireworks_mapper import FireworksMapper  # noqa: E402
from fill_tools.pipeline import fill_form  # noqa: E402
from fill_tools.record import Record  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--cdp", required=True)
ap.add_argument("--url", required=True)
ap.add_argument("--record", "--passport", dest="record", required=True)
ap.add_argument("--model", required=True)
ap.add_argument("--prices", required=True)
ap.add_argument("--out", required=True)
ap.add_argument(
    "--memory", help="form-memory database; answers found there skip the model"
)
ap.add_argument("--profile", default="default", help="whose answers, within the memory")
ap.add_argument(
    "--no-direct",
    action="store_true",
    help="send record identity fields to the model too, as before",
)
args = ap.parse_args()

memory = None
if args.memory:
    from form_memory import FormMemory

    memory = FormMemory(args.memory)
mapper = FireworksMapper(args.model, json.loads(args.prices))
with sync_playwright() as pw:
    browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{args.cdp}")
    page = next(
        p for c in browser.contexts for p in c.pages if p.url.startswith(args.url)
    )
    report = fill_form(
        page,
        Record(json.loads(Path(args.record).read_text())),
        mapper=mapper,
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
