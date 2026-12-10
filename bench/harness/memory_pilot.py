"""Memory over time: each patient fills the same sequence of dev forms twice per arm, once with a form memory that
persists along the sequence and once without. Same model, forms, sandbox and scorer, so the gap is the memory.

    memory_pilot.py --plan                     list the runs and an estimated cost; runs nothing
    memory_pilot.py [--arms browser-tools fill-tools] [--models deepseek-v4p1-flash] [--patients ...] [--repeats 1] [--workers 3]
    memory_pilot.py --summary

A chain is one (arm, memory on or off, model, patient, repeat). Its forms run in order, because each one can use what
the earlier ones left in memory; chains run side by side in a seeded shuffle. The last form repeats the first, which
shows the most memory can save. A chain left half done is restarted from an empty memory, so every row in a chain saw
the same history.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import random
import statistics
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "results/memory"
SEQUENCE = ["primary_care_registration", "urgent_care_history", "insurance_update", "rental_application", "primary_care_registration"]
PATIENTS = ["SYN-00015", "SYN-00037"]
# Mean cost per form from the 12-run dev pilot (SUPERVISION_STATUS.md). Memory should only lower it, so this is a ceiling.
COST = {"browser-tools": 0.0269, "fill-tools": 0.0054}
SECONDS = {"browser-tools": 97.8, "fill-tools": 17.3}


def chain_name(arm, memory, model, patient, repeat) -> str:
    return f"{arm}{'+memory' if memory else ''}.{model}.{patient}.r{repeat}"


def row_path(chain, position) -> Path:
    arm, memory, model, patient, repeat = chain
    form = SEQUENCE[position]
    return OUT / f"{arm}{'+memory' if memory else ''}.{model}.{form}.{patient}.r{repeat}.p{position}.json"


def run_chain(chain) -> str:
    arm, memory, model, patient, repeat = chain
    paths = [row_path(chain, i) for i in range(len(SEQUENCE))]
    if all(p.exists() for p in paths):
        return f"kept {chain_name(*chain)}"
    db = OUT / f"{chain_name(*chain)}.db"
    for path in [db, *paths]:
        path.unlink(missing_ok=True)
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    lines = []
    for position, form in enumerate(SEQUENCE):
        command = [sys.executable, str(HERE / "fill.py"), "--arm", arm, "--model", model, "--form", form, "--patient", patient,
                   "--repeat", str(repeat), "--position", str(position), "--out-dir", "memory"]
        if memory:
            command += ["--memory", str(db)]
        done = subprocess.run(command, capture_output=True, text=True, env=env, timeout=420)
        lines.append(f"  p{position} {form}: {'ok' if done.returncode == 0 else 'FAILED ' + (done.stdout[-160:] + done.stderr[-200:])}")
    return f"{chain_name(*chain)}\n" + "\n".join(lines)


def plan(chains) -> None:
    runs = len(chains) * len(SEQUENCE)
    cost = sum(COST[c[0]] for c in chains) * len(SEQUENCE)
    print(f"{len(chains)} chains x {len(SEQUENCE)} forms = {runs} runs")
    for chain in chains:
        print(f"  {chain_name(*chain)}: {' -> '.join(SEQUENCE)}")
    print(f"estimated cost at most ${cost:.2f}, from dev pilot means on deepseek-v4p1-flash; other models cost more")
    print(f"estimated time {sum(SECONDS[c[0]] for c in chains) * len(SEQUENCE) / 60:.0f} run-minutes before parallelism")


def summary(files: list[Path]) -> None:
    groups = defaultdict(list)
    for path in files:
        row = json.loads(path.read_text())
        position = int(path.stem.rsplit(".p", 1)[1])
        groups[(row["arm"], row["model"], position)].append(row)
    print(f"{'arm':34} {'pos':>3} {'form':26} {'n':>2} {'seconds':>8} {'cost':>8} {'calls':>6} {'correct':>9} {'wrong+fab':>9} {'memory':>14}")
    for (arm, model, position), rows in sorted(groups.items()):
        good = [r for r in rows if not r["failed"]]
        if not good:
            print(f"{arm:34} {position:>3} {SEQUENCE[position]:26} {len(rows):>2}  all failed")
            continue
        mean = lambda key: statistics.mean(r[key] for r in good)
        correct = f"{sum(r['correct'] for r in good)}/{sum(r['fields'] for r in good)}"
        bad = sum(r["wrong"] + r["fabricated"] for r in good)
        mem = [r.get("memory") or {} for r in good]
        if any(m.get("pipeline") for m in mem):
            used = f"{sum((m.get('pipeline') or {}).get('hits', 0) for m in mem)} hits"
        elif any(m.get("agent_calls") for m in mem):
            used = f"{sum(m['agent_calls']['recall'] for m in mem)}r/{sum(m['agent_calls']['remember'] for m in mem)}w calls"
        else:
            used = "-"
        failed = f"  ({len(rows) - len(good)} failed)" if len(good) < len(rows) else ""
        print(f"{arm:34} {position:>3} {SEQUENCE[position]:26} {len(good):>2} {mean('seconds'):>8.1f} {mean('cost_usd'):>8.4f} "
              f"{mean('model_calls'):>6.1f} {correct:>9} {bad:>9} {used:>14}{failed}")
    print(f"\ntotal cost ${sum(json.loads(p.read_text())['cost_usd'] for p in files):.4f} across {len(files)} runs")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arms", nargs="+", default=["browser-tools", "fill-tools"], choices=sorted(COST))
    ap.add_argument("--models", nargs="+", default=["deepseek-v4p1-flash"])
    ap.add_argument("--patients", nargs="+", default=PATIENTS)
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--summary", action="store_true")
    args = ap.parse_args()
    chains = [(arm, memory, model, patient, repeat) for arm in args.arms for memory in (False, True) for model in args.models
              for patient in args.patients for repeat in range(1, args.repeats + 1)]
    if args.plan:
        plan(chains)
        return
    OUT.mkdir(parents=True, exist_ok=True)
    if not args.summary:
        random.Random(args.seed).shuffle(chains)
        with concurrent.futures.ThreadPoolExecutor(args.workers) as pool:
            for line in pool.map(run_chain, chains):
                print(line, flush=True)
    summary([p for c in chains for i in range(len(SEQUENCE)) if (p := row_path(c, i)).exists()])


if __name__ == "__main__":
    main()
