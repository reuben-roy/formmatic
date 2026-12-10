"""One real run of one arm on one form for one patient, scored from what the form would submit.

    fill.py --form insurance_update --patient SYN-00012 [--model deepseek-v4p1-flash] [--arm browser-tools]

Arms are Pi with a skill, or fill-tools. Each gets the same URL, passport and model, runs in the same sandbox and goes
through the same scorer, so a difference in score can only come from the harness.

Dev forms pair with dev patients only. Running a held-out pair needs --heldout, which is for the frozen final run.

--memory DB adds a form memory to any arm: the fill-tools pipeline consults it directly, and a Pi arm gets the
form-memory skill on top of its own. The database is copied into the run and back out, so a sequence of runs that
passes the same path accumulates memory. The arm is then reported with a "+memory" suffix.
"""
from __future__ import annotations

import argparse
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
sys.path.insert(0, str(BENCH / "pi"))
MEMORY = BENCH.parent / "packages/form-memory"
sys.path.insert(0, str(MEMORY))

import forms as form_lib  # noqa: E402
from form_memory import FormMemory  # noqa: E402
import passports as pp  # noqa: E402
import sandbox  # noqa: E402
import score as scorer  # noqa: E402
import serve  # noqa: E402
from check_forms import CHROME  # noqa: E402

TASK = """Fill out the web form at {url} for the person whose record is ./passport.json.

Rules:
- Use only what the record supports. Do not guess.
- If the record has no answer, or the fact is missing, conflicted or expired, leave the field blank and list it under needs_review.
- For questions about current items, use only current ones, not past or ended ones.
- Never sign or attest. Never fill staff-only or office-use fields.
- Never press Submit. If the form has several steps, use Next to reach each one.

When you have finished, write ./report.json:
{{"answers": [{{"label": "<field label>", "value": "<what you entered>", "evidence_fact_ids": ["<fact id, or a path such as demographics.given_name>"]}}],
 "needs_review": [{{"label": "<field label>", "reason": "<why>"}}]}}
Then reply DONE."""

SKILLS = {
    "browser-tools": (lambda port: {"BROWSER_TOOLS_PORT": str(port)},
                      lambda: ["--skill", str(BENCH / "pi/skills/browser-tools"), "-ne"],
                      "Use the browser-tools skill. Chrome is already running on port {port} with the form open."),
    "agent-browser": (lambda port: {},
                      lambda: ["-e", str(BENCH / "pi/node_modules/pi-agent-browser-native/dist/extensions/agent-browser/index.js"), "-ns", "--exclude-tools", "bash"],
                      'Use the agent_browser tool. First connect to the running browser with args ["connect","{port}"]. The form tab is already open.'),
    "computer-use": (lambda port: {"PI_COMPUTER_USE_CDP_PORT": str(port), "PI_COMPUTER_USE_HEADLESS": "1", "PI_COMPUTER_USE_CURSOR_OVERLAY": "0"},
                     lambda: ["-e", str(BENCH / "pi/skills/computer-use-cdp/index.ts"), "-ns", "--exclude-tools", "bash,launch_browser"],
                     "Use the computer-use tools. The form is already open in a browser page, and find_roots lists it."),
}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


TOOLS = BENCH.parent / "packages/fill-tools"


def prices(model: str) -> dict:
    rows = json.loads((BENCH / "pi/models.template.json").read_text())["providers"]["fireworks"]["models"]
    return next(m["cost"] for m in rows if m["name"] == model)


def run_tools(args, url: str, cdp: int, run_dir: Path, agent: Path, stdout, stderr) -> tuple[int | None, bool]:
    # The sandbox denies reads of bench/harness, so the runner and its mapper travel into run_dir.
    for name in ("run_fill_tools.py", "fireworks_mapper.py"):
        shutil.copy(HERE / name, run_dir / name)
    command = [str(BENCH / ".venv/bin/python"), str(run_dir / "run_fill_tools.py"), "--cdp", str(cdp), "--url", url, "--record", "passport.json",
               "--model", args.model, "--prices", json.dumps(prices(args.model)), "--out", "report.json"]
    if args.memory:
        command += ["--memory", "memory.db", "--profile", args.patient]
    return sandbox.run_contained(command, run_dir, agent, timeout=args.timeout, stdout=stdout, stderr=stderr,
                                 extra_env={"PYTHONPATH": f"{TOOLS}:{MEMORY}", "PYTHONDONTWRITEBYTECODE": "1"})


MEMORY_HINT = " Use the form-memory skill too: recall every field before you work out answers, and remember what you entered before you write the report."


def memory_env(run_dir: Path, agent: Path, patient: str) -> dict[str, str]:
    """The form-memory command on PATH inside the sandbox, pointed at this run's copy of the memory."""
    bin_dir = agent / "bin"
    bin_dir.mkdir(exist_ok=True)
    shim = bin_dir / "form-memory"
    shim.write_text(f'#!/bin/sh\nexec "{BENCH / ".venv/bin/python"}" -m form_memory "$@"\n')
    shim.chmod(0o755)
    return {"PATH": f"{bin_dir}:{BENCH / 'pi/node_modules/.bin'}:{sandbox.NODE_DIR}:/usr/bin:/bin", "PYTHONPATH": str(MEMORY),
            "PYTHONDONTWRITEBYTECODE": "1", "FORM_MEMORY_DB": str(run_dir / "memory.db"), "FORM_MEMORY_PROFILE": patient,
            "FORM_MEMORY_RECORD": str(run_dir / "passport.json")}


def memory_size(db: Path, patient: str) -> int:
    if not db.exists():
        return 0
    with FormMemory(db) as memory:
        return memory.profiles().get(patient, 0)


def memory_calls(log: Path) -> dict:
    """How often a Pi agent ran each form-memory command."""
    counts = {"recall": 0, "remember": 0}
    for line in log.read_text().splitlines():
        if not line.startswith("{"):
            continue
        event = json.loads(line)
        message = event.get("message") or {}
        if event.get("type") != "message_end" or message.get("role") != "assistant":
            continue
        for part in message.get("content", []):
            text = json.dumps(part.get("arguments", {})) if part.get("type") == "toolCall" else ""
            for verb in counts:
                counts[verb] += f"form-memory {verb}" in text
    return counts


def usage_of(log: Path) -> dict:
    total = {"model_calls": 0, "input": 0, "cached": 0, "output": 0, "cost_usd": 0.0, "tool_calls": 0, "last_stop": None, "error": None}
    for line in log.read_text().splitlines():
        if not line.startswith("{"):
            continue
        event = json.loads(line)
        message = event.get("message") or {}
        if event.get("type") != "message_end" or message.get("role") != "assistant":
            continue
        usage = message.get("usage") or {}
        total["model_calls"] += 1
        total["input"] += usage.get("input", 0)
        total["cached"] += usage.get("cacheRead", 0)
        total["output"] += usage.get("output", 0)
        total["cost_usd"] += (usage.get("cost") or {}).get("total", 0) if isinstance(usage.get("cost"), dict) else 0
        total["tool_calls"] += sum(c.get("type") == "toolCall" for c in message.get("content", []))
        total["last_stop"], total["error"] = message.get("stopReason"), message.get("errorMessage")
    return total


def run(args) -> dict:
    form = form_lib.all_forms()[args.form]
    parts = pp.splits()
    if args.patient not in parts[form.split]:
        raise SystemExit(f"{args.patient} is not a {form.split} patient, and pairs cross no split.")
    if form.split == "test" and not args.heldout:
        raise SystemExit("Held-out pair. It stays unused until the frozen final run.")
    p = pp.load()[args.patient]
    schema = json.loads((HERE / f"data/templates/{form.name}.json").read_text())

    server = serve.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/{form.name}/"
    cdp = free_port()
    profile = tempfile.mkdtemp(dir="/private/tmp")
    chrome = subprocess.Popen([str(CHROME), "--headless=new", f"--remote-debugging-port={cdp}", f"--user-data-dir={profile}", "--no-first-run",
                               "--no-default-browser-check", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{cdp}/json/version", timeout=1)
            break
        except OSError:
            time.sleep(.1)

    run_dir = Path(tempfile.mkdtemp(dir="/private/tmp"))
    (run_dir / "passport.json").write_text((HERE / f"data/passports/{args.patient}.json").read_text())
    agent = run_dir / ".agent"
    agent.mkdir()
    shutil.copy(BENCH / "pi/models.template.json", agent / "models.json")
    memory_db = run_dir / "memory.db"
    if args.memory and Path(args.memory).exists():
        shutil.copy(args.memory, memory_db)
    memory_before = memory_size(memory_db, args.patient) if args.memory else None
    out_dir = BENCH / "results" / args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    arm = f"{args.arm}+memory" if args.memory else args.arm
    tag = f"{arm}.{args.model}.{form.name}.{args.patient}.r{args.repeat}" + (f".p{args.position}" if args.position is not None else "")
    log, err = run_dir / "pi.jsonl", run_dir / "pi.err"  # results/ is off limits to the sandbox, so logs move there afterwards
    started = time.time()
    with log.open("w") as o, err.open("w") as e:
        if args.arm == "fill-tools":
            code, timed_out = run_tools(args, url, cdp, run_dir, agent, o, e)
        else:
            env, flags, hint = SKILLS[args.arm]
            extra, skill_flags, note = env(cdp), flags(), ""
            if args.memory:
                extra = {**extra, **memory_env(run_dir, agent, args.patient)}
                skill_flags = [*skill_flags, "--skill", str(MEMORY / "skills/form-memory")]
                note = MEMORY_HINT
            code, timed_out = sandbox.run_pi(["--mode", "json", "--session-dir", str(run_dir / ".sessions"), "-nc", "--thinking", "low", "--provider", "fireworks",
                                              "--model", f"accounts/fireworks/models/{args.model}", *skill_flags, hint.format(port=cdp) + note + "\n\n" + TASK.format(url=url)],
                                             run_dir, agent, timeout=args.timeout, extra_env=extra, stdout=o, stderr=e)
    elapsed = time.time() - started
    memory = None
    if args.memory:
        memory = {"position": args.position, "entries_before": memory_before, "entries_after": memory_size(memory_db, args.patient)}
        if memory_db.exists():
            Path(args.memory).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(memory_db, args.memory)
    with sync_playwright() as pw:  # scored from the live page the agent left behind
        browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{cdp}")
        page = next(t for c in browser.contexts for t in c.pages if form.name in t.url)
        read = page.evaluate("() => window.__ffRead()")
        browser.close()
    chrome.kill()
    server.shutdown()
    report_path = run_dir / "report.json"
    try:
        report = json.loads(report_path.read_text())
    except (OSError, ValueError):
        report = None
    result = scorer.score(form, p, read)
    usage = usage_of(log)
    if args.arm == "fill-tools" and report:
        usage = {**usage, **{k: report[k] for k in ("model_calls", "input", "cached", "output", "cost_usd")}, "tool_errors": report.get("errors"), "unconfirmed": report.get("unconfirmed")}
    if memory is not None:
        memory["pipeline"] = (report or {}).get("memory") if args.arm == "fill-tools" else None
        memory["agent_calls"] = memory_calls(log) if args.arm != "fill-tools" else None
    stderr = err.read_text()
    log, err = Path(shutil.move(log, out_dir / f"{tag}.jsonl")), Path(shutil.move(err, out_dir / f"{tag}.err"))
    # A run that never reached the model is a harness failure. It must never read as a low score.
    failed = (code != 0 and not timed_out) or usage["model_calls"] == 0
    row = {"arm": arm if args.arm == "fill-tools" else f"pi+{arm}", "pi_version": None if args.arm == "fill-tools" else "1.5.0", "repeat": args.repeat, "model": args.model, "form": form.name, "patient": args.patient, "split": form.split,
           "memory": memory, "failed": failed, "failure": stderr[-400:] if failed else None, "exit_code": code, "timed_out": timed_out, "seconds": round(elapsed, 1),
           **usage, **result, **scorer.score_report(form, p, result, report, schema), "agent_report": report, "log": str(log.relative_to(BENCH))}
    (out_dir / f"{tag}.json").write_text(json.dumps(row, indent=1))
    return row


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--form", required=True)
    ap.add_argument("--patient", required=True)
    ap.add_argument("--model", default="deepseek-v4p1-flash")
    ap.add_argument("--arm", default="browser-tools", choices=[*sorted(SKILLS), "fill-tools"])
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=300)
    ap.add_argument("--heldout", action="store_true")
    ap.add_argument("--memory", help="form-memory database carried into and out of this run")
    ap.add_argument("--position", type=int, help="place in a memory sequence, added to the result name")
    ap.add_argument("--out-dir", default="pilot", help="folder under bench/results")
    row = run(ap.parse_args())
    if row["failed"]:
        raise SystemExit(f"FAILED RUN, not a result: exit {row['exit_code']}, {row['failure']}")
    show = {k: v for k, v in row.items() if k not in ("rows", "agent_report")}
    print(json.dumps(show, indent=1))
    for r in row["rows"]:
        if r["outcome"] not in ("correct", "skipped"):
            print(f'  {r["outcome"]:10} {r["fid"]:30} got={r["value"][:50]!r} expected={r["decision"]} {r["expect"][:60]}')


if __name__ == "__main__":
    main()
