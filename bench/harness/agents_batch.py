"""Run the agent benchmark matrix: every harness and model, both arms, over a set of forms and patients.

    agents_batch.py --plan                       # what would run, and how many runs
    agents_batch.py --run --parallel 3           # run it; finished runs are skipped, so it can be resumed
    agents_batch.py --run --only claude:haiku --forms primary_care_registration --patients 1

Runs go in a shuffled order (fixed seed), so neither arm always meets a warm or a cold provider first.
"""
from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
sys.path.insert(0, str(HERE))
import forms as form_lib  # noqa: E402
import passports as pp  # noqa: E402

MATRIX = {
    "claude": ["haiku", "sonnet", "opus"],
    "codex": ["gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol"],
    "opencode": ["opencode-go/muse-spark-1.3-contributor", "opencode-go/deepseek-v4.1-flash"],
    "pi": ["ollama/qwen3.8:27b"],
}
ARMS = ("baseline", "formmatic", "unprompted")
_LOCAL_LOCK = threading.Lock()


def tag(job: dict) -> str:
    return f"{job['harness']}.{job['model'].replace('/', '_')}.{job['arm']}.{job['form']}.{job['patient']}.r{job['repeat']}"


def plan(args) -> list[dict]:
    split = "test" if args.heldout else "dev"
    forms = args.forms or [f.name for f in form_lib.all_forms().values() if f.split == split]
    patients = sorted(pp.splits()[split])[: args.patients]
    only = {tuple(o.split(":", 1)) for o in args.only} if args.only else None
    arms = tuple(args.arms) if args.arms else ARMS
    jobs = []
    for harness, models in MATRIX.items():
        for model in models:
            if only and (harness, model) not in only and (harness, "*") not in only:
                continue
            for form in forms:
                for patient in patients:
                    for repeat in range(1, args.repeats + 1):
                        jobs += [{"harness": harness, "model": model, "arm": arm, "form": form, "patient": patient, "repeat": repeat} for arm in arms]
    random.Random(args.seed).shuffle(jobs)
    return jobs


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--only", nargs="*", help="harness:model pairs, or harness:*")
    ap.add_argument("--arms", nargs="*", choices=ARMS, help="subset of arms to run (default: all)")
    ap.add_argument("--forms", nargs="*")
    ap.add_argument("--patients", type=int, default=2, help="how many patients of the split, per form")
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--heldout", action="store_true", help="the frozen test split: only for the final run")
    ap.add_argument("--parallel", type=int, default=3)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out-dir", default="agents")
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    jobs = plan(args)
    out = BENCH / "results" / args.out_dir
    todo = [j for j in jobs if not (out / f"{tag(j)}.json").exists()]
    print(f"{len(jobs)} runs planned, {len(jobs) - len(todo)} already done, {len(todo)} to go")
    if not args.run:
        for harness in MATRIX:
            n = sum(j["harness"] == harness for j in todo)
            if n:
                print(f"  {harness:9} {n}")
        return
    done = {"n": 0, "failed": 0}

    def one(job: dict) -> None:
        command = [sys.executable, str(HERE / "agents.py"), "--harness", job["harness"], "--model", job["model"], "--arm", job["arm"],
                   "--form", job["form"], "--patient", job["patient"], "--repeat", str(job["repeat"]), "--out-dir", args.out_dir]
        command += ["--heldout"] if args.heldout else []
        command += ["--headed"] if args.headed else []
        if job["harness"] == "pi":
            with _LOCAL_LOCK:
                result = subprocess.run(command, capture_output=True, text=True)
        else:
            result = subprocess.run(command, capture_output=True, text=True)
        done["n"] += 1
        row = out / f"{tag(job)}.json"
        status = "ok"
        if result.returncode != 0 or not row.exists():
            done["failed"] += 1
            status = "FAILED " + (result.stderr or result.stdout)[-200:].replace("\n", " ")
        else:
            r = json.loads(row.read_text())
            status = f"{r['correct']}/{r['fields']} in {r['seconds']}s"
        print(f"[{done['n']}/{len(todo)}] {tag(job)}: {status}", flush=True)

    with ThreadPoolExecutor(args.parallel) as pool:
        list(pool.map(one, todo))
    print(f"finished: {done['n']} runs, {done['failed']} failed")


if __name__ == "__main__":
    main()
