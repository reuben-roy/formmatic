"""Side-by-side comparison of two arms on the same runs: tokens, approximate price, time and accuracy.

    compare.py                 write bench/results/compare.html from every results folder and open it
    compare.py --no-open       write it only

Runs pair up when they share folder, model, form, patient, repeat and sequence position. Pick the baseline and the
candidate arm on the page. Prices are the Fireworks list prices in bench/pi/models.template.json, so costs are
approximate: they are tokens times list price, not an invoice. The page is local only; it holds synthetic patient
values and stays under the gitignored results folder.
"""
from __future__ import annotations

import argparse
import json
import webbrowser
from pathlib import Path

BENCH = Path(__file__).resolve().parents[1]
RESULTS = BENCH / "results"
KEEP = ("arm", "model", "form", "patient", "repeat", "split", "failed", "failure", "timed_out", "seconds", "model_calls", "input",
        "cached", "output", "cost_usd", "tool_calls", "fields", "correct", "wrong", "missed", "fabricated", "unsafe", "full_form",
        "submitted", "memory")


def calls_of(log: Path) -> list[dict]:
    """Tokens and cost of each model call in a Pi log. The fill-tools log keeps totals only, so it returns []."""
    calls = []
    if not log.exists():
        return calls
    for line in log.read_text().splitlines():
        if not line.startswith("{") or '"message_end"' not in line[:40]:
            continue
        message = json.loads(line).get("message") or {}
        if message.get("role") != "assistant":
            continue
        usage = message.get("usage") or {}
        cost = usage.get("cost")
        cost = cost if isinstance(cost, dict) else {}
        calls.append({"input": usage.get("input", 0), "cached": usage.get("cacheRead", 0), "output": usage.get("output", 0),
                      "cost": cost.get("total", 0)})
    return calls


def load() -> list[dict]:
    rows = []
    for path in sorted(RESULTS.glob("*/*.json")):
        row = json.loads(path.read_text())
        if "arm" not in row:
            continue
        last = path.stem.rsplit(".", 1)[-1]
        out = {k: row.get(k) for k in KEEP}
        out["folder"] = path.parent.name
        out["position"] = int(last[1:]) if last[:1] == "p" and last[1:].isdigit() else None
        out["rows"] = [{k: r.get(k) for k in ("fid", "decision", "outcome", "value", "expect")} for r in row.get("rows") or []]
        out["calls"] = calls_of(BENCH / row["log"]) if row.get("log") else []
        rows.append(out)
    return rows


def prices() -> dict:
    models = json.loads((BENCH / "pi/models.template.json").read_text())["providers"]["fireworks"]["models"]
    return {m["name"]: m["cost"] for m in models}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=RESULTS / "compare.html")
    ap.add_argument("--no-open", action="store_true")
    args = ap.parse_args()
    data = json.dumps({"runs": load(), "prices": prices()}).replace("</", "<\\/")
    page = (Path(__file__).with_name("compare.html")).read_text().replace("/*DATA*/null", data)
    args.out.write_text(page)
    print(args.out)
    if not args.no_open:
        webbrowser.open(args.out.as_uri())


if __name__ == "__main__":
    main()
