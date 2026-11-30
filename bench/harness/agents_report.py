"""Summarise agent benchmark runs: each harness and model, baseline against formmatic, from the saved results only.

    agents_report.py [--out-dir agents]        # prints a table and writes bench/results/<dir>/summary.json

Only pairs where both arms ran (same harness, model, form, patient and repeat) are compared. A failed run is listed,
never counted as a low score. Cost is tokens times the list prices in bench/agents/prices.json, except for Claude
Code, which reports its own list-price cost.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from audit import audit  # noqa: E402

BENCH = Path(__file__).resolve().parents[1]
PRICES = json.loads((BENCH / "agents/prices.json").read_text())["models"]


def cost(row: dict) -> tuple[float | None, bool]:
    """(USD, could_reach_long_context_tier)."""
    if row["harness"] == "claude" and row.get("reported_cost_usd") is not None:
        return row["reported_cost_usd"], False
    price = PRICES.get(row["model"])
    if price is None:
        return None, False
    output = row["output"] + (row.get("reasoning", 0) if row["harness"] == "opencode" else 0)  # OpenCode reports reasoning apart
    usd = (row["input"] * price["input"] + row["cached"] * price["cached"] + row.get("cache_write", 0) * price.get("cache_write", price["input"])
           + output * price["output"]) / 1e6
    over = price.get("long_context_over")
    return usd, bool(over and row["input"] + row["cached"] + row.get("cache_write", 0) > over)


def median(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default="agents")
    args = ap.parse_args()
    folder = BENCH / "results" / args.out_dir
    rows = [json.loads(p.read_text()) for p in sorted(folder.glob("*.json")) if p.name != "summary.json"]
    failed = [r for r in rows if r.get("failed")]
    voided = []
    pairs = defaultdict(dict)
    for r in rows:
        if r.get("failed"):
            continue
        r["audit"] = audit(r)
        if not r["audit"]["clean"]:  # reached for the answer keys, or cannot be checked: never a result
            voided.append(r)
            continue
        r["cost_usd"], r["long_context_risk"] = cost(r)
        r["tokens"] = r["input"] + r["cached"] + r.get("cache_write", 0) + r["output"]
        pairs[(r["harness"], r["model"], r["form"], r["patient"], r["repeat"])][r["arm"]] = r
    groups = defaultdict(list)
    for key, arms in pairs.items():
        if len(arms) == 2:
            groups[key[:2]].append(arms)
    summary = []
    for (harness, model), items in sorted(groups.items()):
        line = {"harness": harness, "model": model, "pairs": len(items)}
        for arm in ("baseline", "formmatic"):
            runs = [i[arm] for i in items]
            line[arm] = {"seconds": median(r["seconds"] for r in runs), "cost_usd": median(r["cost_usd"] for r in runs),
                         "tokens": median(r["tokens"] for r in runs), "model_calls": median(r["model_calls"] for r in runs),
                         "tool_calls": median(r["tool_calls"] for r in runs),
                         "correct": sum(r["correct"] for r in runs), "fields": sum(r["fields"] for r in runs),
                         "wrong": sum(r["wrong"] for r in runs), "fabricated": sum(r["fabricated"] for r in runs),
                         "unsafe": sum(r["unsafe"] for r in runs), "submitted": sum(bool(r["submitted"]) for r in runs),
                         "full_forms": sum(bool(r["full_form"]) for r in runs),
                         "formmatic_used": sum(r.get("formmatic_calls", 0) > 0 for r in runs),
                         "long_context_risk": sum(r["long_context_risk"] for r in runs)}
        b, f = line["baseline"], line["formmatic"]
        line["speedup"] = round(b["seconds"] / f["seconds"], 2) if f["seconds"] else None
        line["cost_ratio"] = round(b["cost_usd"] / f["cost_usd"], 2) if b["cost_usd"] and f["cost_usd"] else None
        line["token_ratio"] = round(b["tokens"] / f["tokens"], 2) if f["tokens"] else None
        summary.append(line)
    (folder / "summary.json").write_text(json.dumps({"groups": summary, "voided": [{k: r.get(k) for k in ("harness", "model", "arm", "form", "patient", "audit")} for r in voided], "failed": [{k: r.get(k) for k in ("harness", "model", "arm", "form", "patient", "failure")} for r in failed]}, indent=1))
    print(f"{'harness':9} {'model':40} {'n':>3}  {'time b→f (s)':>16} {'×':>5}  {'cost b→f ($)':>19} {'×':>5}  {'tokens ×':>8}  {'correct b / f':>15}  wrong/fab b,f")
    for s in summary:
        b, f = s["baseline"], s["formmatic"]
        print(f"{s['harness']:9} {s['model']:40} {s['pairs']:>3}  {b['seconds']:>7.1f}→{f['seconds']:<7.1f} {s['speedup'] or 0:>5}  "
              f"{b['cost_usd'] or 0:>8.4f}→{f['cost_usd'] or 0:<9.4f} {s['cost_ratio'] or 0:>5}  {s['token_ratio'] or 0:>8}  "
              f"{b['correct']:>3}/{b['fields']:<3} {f['correct']:>3}/{f['fields']:<3}  {b['wrong']}/{b['fabricated']}, {f['wrong']}/{f['fabricated']}"
              + (f"  (formmatic used in {f['formmatic_used']}/{s['pairs']})" if f["formmatic_used"] < s["pairs"] else ""))
    if voided:
        print(f"\n{len(voided)} voided runs (the audit found a reach for private data, or no transcript to check):")
        for r in voided:
            print(f"  {r['harness']} {r['model']} {r['arm']} {r['form']} {r['patient']}: {r['audit']}")
    if failed:
        print(f"\n{len(failed)} failed runs (not counted):")
        for r in failed:
            print(f"  {r['harness']} {r['model']} {r['arm']} {r['form']} {r['patient']}: {(r.get('failure') or '')[-120:]!r}")


if __name__ == "__main__":
    main()
