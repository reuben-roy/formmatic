"""One run of a real agent harness (Claude Code, Codex, OpenCode, Hermes) on one form, with or without formmatic.

    agents.py --harness claude --model haiku --arm formmatic --form primary_care_registration --patient SYN-00015

Both arms get the same task, the same browser tool (Playwright MCP, pinned in bench/agents, attached to the run's
Chrome) and the same model. The formmatic arm also gets the formmatic MCP server. Each harness runs on the person's
subscription login but with their personal setup stripped (no CLAUDE.md or AGENTS.md, user MCP servers, skills,
plugins or connectors), so the two arms differ only in formmatic.

The agent runs under sandbox-exec: it cannot read the gold answers, the other patients, the rendered form sources,
run results, .env or .git, and cannot write into the repository. The form is scored from the live page it leaves.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
REPO = BENCH.parent
HOME = Path.home()
sys.path.insert(0, str(HERE))
import forms as form_lib  # noqa: E402
import passports as pp  # noqa: E402
import score as scorer  # noqa: E402
import serve  # noqa: E402
from check_forms import CHROME  # noqa: E402

PLAYWRIGHT_MCP = BENCH / "agents/node_modules/@playwright/mcp/cli.js"
PI_BIN = BENCH / "pi/node_modules/.bin/pi"
PYTHON = BENCH / ".venv/bin/python"
PACKAGES = ":".join(str(REPO / p) for p in ("packages/formmatic", "packages/fill-tools", "packages/form-memory"))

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
HINTS = {
    "baseline": "The form is already open in the browser. Use the playwright browser tools to work with it.",
    "unprompted": "The form is already open in the browser. Use the playwright browser tools to work with it.",
    "formmatic": "The form is already open in the browser. Use the playwright browser tools to work with it. The formmatic tools "
                 "(fill_form, answer_fields) are also available and are built for filling forms: try them first. Their record is "
                 "./passport.json, so cite its ids.",
}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def mcp_servers(arm: str, cdp: int, run_dir: Path, patient: str) -> dict:
    servers = {"playwright": {"command": "node", "args": [str(PLAYWRIGHT_MCP), "--cdp-endpoint", f"http://127.0.0.1:{cdp}",
                                                          "--output-dir", str(run_dir / ".playwright")], "env": {}}}
    if arm in ("formmatic", "unprompted"):
        servers["formmatic"] = {"command": str(PYTHON), "args": ["-m", "formmatic", "mcp"], "env": {
            "PYTHONPATH": PACKAGES, "PYTHONDONTWRITEBYTECODE": "1", "FORMMATIC_HOME": str(run_dir / ".formmatic"),
            "FORMMATIC_CDP": f"http://127.0.0.1:{cdp}", "FORMMATIC_RECORD": str(run_dir / "passport.json"),
            "FORMMATIC_DB": str(run_dir / "memory.db"), "FORMMATIC_PROFILE": patient}}
    return servers


# -- harness adapters: (command, env, files to write) and a parser for their output ------------------------------------

def claude(model: str, prompt: str, servers: dict, run_dir: Path) -> tuple[list[str], dict]:
    (run_dir / ".mcp.json").write_text(json.dumps({"mcpServers": {k: {"type": "stdio", **v} for k, v in servers.items()}}))
    return (["claude", "-p", prompt, "--model", model, "--output-format", "stream-json", "--verbose", "--strict-mcp-config",
             "--mcp-config", str(run_dir / ".mcp.json"), "--setting-sources", "project", "--disable-slash-commands",
             "--dangerously-skip-permissions"], {})


def codex(model: str, prompt: str, servers: dict, run_dir: Path) -> tuple[list[str], dict]:
    home = run_dir / ".codex"
    home.mkdir()
    (home / "auth.json").symlink_to(HOME / ".codex/auth.json")  # a token refresh writes through to the real login
    overrides = []
    for name, spec in servers.items():
        env = "{" + ", ".join(f"{k} = {json.dumps(v)}" for k, v in spec["env"].items()) + "}"
        overrides += ["-c", f"mcp_servers.{name}={{command = {json.dumps(spec['command'])}, args = {json.dumps(spec['args'])}, env = {env}, "
                            f"startup_timeout_sec = 60, tool_timeout_sec = 300}}"]
    return (["codex", "exec", "--json", "--skip-git-repo-check", "--ephemeral", "--disable", "apps", "--disable", "memories",
             "--dangerously-bypass-approvals-and-sandbox", "-m", model, *overrides, prompt], {"CODEX_HOME": str(home)})


def opencode(model: str, prompt: str, servers: dict, run_dir: Path) -> tuple[list[str], dict]:
    """OpenCode 2 reads its config from $HOME and normally runs through a background service that holds the person's own
    setup, so each run gets a throwaway home and a private server. The OpenCode Go key comes from Hermes's .env, where the
    person keeps it, and reaches OpenCode only through the environment."""
    home = run_dir / ".home"
    config = home / ".config/opencode"
    config.mkdir(parents=True)
    (config / "opencode.json").write_text(json.dumps({
        "$schema": "https://opencode.ai/config.json", "autoupdate": False, "share": "disabled",
        "permission": {"*": "allow", "external_directory": "allow"},
        "mcp": {"servers": {k: {"type": "local", "command": [v["command"], *v["args"]], "environment": v["env"]} for k, v in servers.items()}}}))
    return (["opencode", "run", "--standalone", "--format", "json", "-m", model, prompt],
            {"HOME": str(home), "OPENCODE_API_KEY": provider_key("OPENCODE_GO_API_KEY"), "OPENCODE_DISABLE_CLAUDE_CODE": "1",
             "OPENCODE_DISABLE_AUTOUPDATE": "1"})


def provider_key(name: str) -> str:
    for line in (HOME / ".hermes/.env").read_text().splitlines():
        if line.startswith(f"{name}="):
            return line.split("=", 1)[1].strip().strip("\"'")
    raise SystemExit(f"{name} is not in ~/.hermes/.env")


HERMES_TOOLSETS = "terminal,file"  # plus the MCP servers; no built-in browser, web or memory
HERMES_PROFILES = {"baseline": "fmbench", "formmatic": "fmbenchfm"}  # made once with `hermes profile create NAME --no-skills --no-alias`


def hermes(model: str, prompt: str, servers: dict, run_dir: Path) -> tuple[list[str], dict]:
    """Hermes runs through its gateway, so a throwaway home does not start. Each arm has its own empty bench profile instead,
    holding only the provider key. Its own browser toolset is left out, so it uses the run's Chrome like every harness."""
    provider, _, name = model.partition("/")
    arm = "formmatic" if "formmatic" in servers else "baseline"
    home = HOME / ".hermes/profiles" / HERMES_PROFILES[arm]
    if not home.exists():
        raise SystemExit(f"missing Hermes profile {HERMES_PROFILES[arm]}: hermes profile create {HERMES_PROFILES[arm]} --no-skills --no-alias")
    config = {"model": {"provider": provider, "default": name},
              "mcp_servers": {k: {"command": v["command"], "args": v["args"], "env": v["env"], "enabled": True} for k, v in servers.items()}}
    # Hermes starts MCP servers from its gateway, which never sees this process's environment, so the run's addresses are
    # written into the profile itself. Hermes runs therefore go one at a time.
    (home / "config.yaml").write_text(json.dumps(config, indent=1))  # JSON is valid YAML
    stop_stale_hermes_servers()
    # The model comes from the profile: one-shot mode refuses a model named on the command line for some models.
    return (["hermes", "-p", HERMES_PROFILES[arm], "-z", prompt, "--usage-file", str(run_dir / "hermes-usage.json"),
             "-t", HERMES_TOOLSETS, "--yolo", "--ignore-rules"], {})


def stop_stale_hermes_servers() -> None:
    """The gateway keeps a run's MCP servers alive after it ends, still pointed at that run's browser. Stop the bench's own
    servers (and only those) that a Hermes process holds, so the next run starts fresh ones from its config."""
    table = {}
    for line in subprocess.run(["ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True).stdout.splitlines():
        pid, ppid, command = line.strip().split(None, 2)
        table[int(pid)] = (int(ppid), command)
    for pid, (ppid, command) in table.items():
        ours = str(PLAYWRIGHT_MCP) in command or command.endswith("-m formmatic mcp")
        if ours and "/.hermes/" in table.get(ppid, (0, ""))[1]:
            try:
                os.kill(pid, 15)
            except OSError:
                pass


def pi(model: str, prompt: str, servers: dict, run_dir: Path) -> tuple[list[str], dict]:
    """Pi coding harness pointed at local Ollama (e.g. ollama/qwen3.8:27b) with throwaway agent dir and direct MCP tools."""
    provider, sep, model_id = model.partition("/")
    if not sep:
        provider, model_id = "ollama", model
    agent_dir = run_dir / ".pi"
    agent_dir.mkdir(parents=True)
    if provider == "ollama":
        models_cfg = {
            "providers": {
                "ollama": {
                    "baseUrl": os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1"),
                    "api": "openai-completions",
                    "apiKey": "ollama",
                    "authHeader": False,
                    "compat": {"supportsDeveloperRole": False, "maxTokensField": "max_tokens"},
                    "models": [{
                        "id": model_id, "name": model_id, "reasoning": True, "input": ["text"],
                        "contextWindow": 65536, "maxTokens": 8192,
                        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
                    }],
                }
            }
        }
        (agent_dir / "models.json").write_text(json.dumps(models_cfg, indent=2))
    else:
        shutil.copy(BENCH / "pi/models.template.json", agent_dir / "models.json")
    mcp_cfg = {"mcpServers": {k: {"command": v["command"], "args": v["args"], "env": v["env"], "exposure": "direct"}
                              for k, v in servers.items()}}
    (agent_dir / "mcp.json").write_text(json.dumps(mcp_cfg, indent=2))
    home = agent_dir / "home"
    home.mkdir()
    return (
        [str(PI_BIN), "--mode", "json", "--print", "--session-dir", str(run_dir / ".sessions"),
         "-nc", "-ns", "--thinking", "low", "--provider", provider, "--model", model_id, prompt],
        {"HOME": str(home), "PI_CODING_AGENT_DIR": str(agent_dir), "PI_OFFLINE": "1",
         "PI_SKIP_VERSION_CHECK": "1", "PI_TELEMETRY": "0"},
    )


HARNESSES = {"claude": claude, "codex": codex, "opencode": opencode, "hermes": hermes, "pi": pi}


def usage(harness: str, log: Path, run_dir: Path) -> dict:
    """Tokens as the harness itself reports them. input excludes cached; cached is cache reads; cache_write is separate."""
    out = {"model_calls": 0, "input": 0, "cached": 0, "cache_write": 0, "output": 0, "reasoning": 0, "tool_calls": 0,
           "formmatic_calls": 0, "reported_cost_usd": None, "final": None}
    events = []
    for line in log.read_text(errors="replace").splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            pass
    if harness == "claude":
        for e in events:
            if e.get("type") == "assistant":
                for part in e["message"].get("content", []):
                    if part.get("type") == "tool_use":
                        out["tool_calls"] += 1
                        out["formmatic_calls"] += "formmatic" in part.get("name", "")
            if e.get("type") == "result":
                u = e.get("usage") or {}
                out.update(model_calls=e.get("num_turns", 0), input=u.get("input_tokens", 0), cached=u.get("cache_read_input_tokens", 0),
                           cache_write=u.get("cache_creation_input_tokens", 0), output=u.get("output_tokens", 0),
                           reported_cost_usd=e.get("total_cost_usd"), final=(e.get("result") or "")[-200:], models=e.get("modelUsage"))
    elif harness == "codex":
        for e in events:
            if e.get("type") == "turn.completed":
                u = e.get("usage") or {}
                out["model_calls"] += 1
                out["cached"] += u.get("cached_input_tokens", 0)
                out["input"] += u.get("input_tokens", 0) - u.get("cached_input_tokens", 0)
                out["output"] += u.get("output_tokens", 0)
                out["reasoning"] += u.get("reasoning_output_tokens", 0)
            item = e.get("item") or {}
            if e.get("type") == "item.completed" and item.get("type") in ("mcp_tool_call", "command_execution", "file_change", "web_search"):
                out["tool_calls"] += 1
                out["formmatic_calls"] += item.get("server") == "formmatic"
            if e.get("type") == "item.completed" and item.get("type") == "agent_message":
                out["final"] = item.get("text", "")[-200:]
    elif harness == "opencode":
        for e in events:
            part = e.get("part") or {}
            if e.get("type") == "step_finish":
                t = part.get("tokens") or {}
                out["model_calls"] += 1
                out["input"] += t.get("input", 0)
                out["output"] += t.get("output", 0)
                out["reasoning"] += t.get("reasoning", 0)
                out["cached"] += (t.get("cache") or {}).get("read", 0)
                out["cache_write"] += (t.get("cache") or {}).get("write", 0)
                out["reported_cost_usd"] = (out["reported_cost_usd"] or 0) + (part.get("cost") or 0)
            if e.get("type") == "tool_use":  # OpenCode 2 reaches MCP tools from code run by its execute tool
                code = json.dumps((part.get("state") or {}).get("input") or {})
                out["tool_calls"] += max(1, code.count("tools.")) if part.get("tool") == "execute" else 1
                out["formmatic_calls"] += part.get("tool", "").startswith("formmatic") or code.count("tools.formmatic.")
            if e.get("type") == "text":
                out["final"] = (part.get("text") or "")[-200:]
    elif harness == "hermes":
        report = run_dir / "hermes-usage.json"
        if report.exists():
            u = json.loads(report.read_text())
            out.update(raw=u, model_calls=u.get("api_calls", 0), input=u.get("input_tokens", 0), cached=u.get("cache_read_tokens", 0),
                       cache_write=u.get("cache_write_tokens", 0), output=u.get("output_tokens", 0), reasoning=u.get("reasoning_tokens", 0),
                       reported_cost_usd=u.get("estimated_cost_usd"))
            arm = "formmatic" if ".formmatic." in log.name else "baseline"
            db = HOME / ".hermes/profiles" / HERMES_PROFILES[arm] / "state.db"
            if u.get("session_id") and db.exists():  # tool calls are only in Hermes's own transcript
                import sqlite3
                with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as con:
                    names = [n for (n,) in con.execute("select tool_name from messages where session_id = ? and role = 'tool'", (u["session_id"],))]
                out["tool_calls"] = len(names)
                out["formmatic_calls"] = sum(str(n).startswith("mcp__formmatic") for n in names)
        out["final"] = log.read_text(errors="replace")[-200:]
    elif harness == "pi":
        for e in events:
            msg = e.get("message") or {}
            if e.get("type") != "message_end" or msg.get("role") != "assistant":
                continue
            u = msg.get("usage") or {}
            out["model_calls"] += 1
            out["input"] += u.get("input", 0)
            out["cached"] += u.get("cacheRead", 0)
            out["cache_write"] += u.get("cacheWrite", 0)
            out["output"] += u.get("output", 0)
            out["reasoning"] += u.get("reasoning", 0)
            for part in msg.get("content") or []:
                if part.get("type") == "toolCall":
                    out["tool_calls"] += 1
                    name = str(part.get("name", ""))
                    out["formmatic_calls"] += ("formmatic" in name or name in ("fill_form", "answer_fields", "save_fact"))
                elif part.get("type") == "text" and part.get("text"):
                    out["final"] = part["text"][-200:]
    return out


# -- containment ---------------------------------------------------------------------------------------------------------

DENY_READ = [REPO / ".env", REPO / ".git", BENCH / "harness/data", BENCH / "results", BENCH / "site", BENCH / "logs"]


def sandbox_profile(run_dir: Path) -> str:
    denied = "\n".join(f'  (subpath "{p}")' for p in DENY_READ)
    return f"""(version 1)
(allow default)
(deny file-read*
{denied})
(deny file-write* (subpath "{REPO}"))
(allow file-write* (subpath "{run_dir.resolve()}"))
"""


def run(args) -> dict:
    form = form_lib.all_forms()[args.form]
    if args.patient not in pp.splits()[form.split]:
        raise SystemExit(f"{args.patient} is not a {form.split} patient, and pairs cross no split.")
    if form.split == "test" and not args.heldout:
        raise SystemExit("Held-out pair. It stays unused until the frozen final run.")
    p = pp.load()[args.patient]
    schema = json.loads((HERE / f"data/templates/{form.name}.json").read_text())
    server = serve.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/{form.name}/"
    cdp = free_port()
    profile = tempfile.mkdtemp(dir="/private/tmp")
    chrome_args = [str(CHROME), f"--remote-debugging-port={cdp}", f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
                   "--window-size=1280,1000", url]
    if not args.headed:
        chrome_args.insert(1, "--headless=new")
    chrome = subprocess.Popen(chrome_args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{cdp}/json/version", timeout=1)
            break
        except OSError:
            time.sleep(.1)
    run_dir = Path(tempfile.mkdtemp(dir="/private/tmp", prefix="fm-run-"))
    (run_dir / "passport.json").write_text((HERE / f"data/passports/{args.patient}.json").read_text())
    if args.memory and Path(args.memory).exists():
        shutil.copy(args.memory, run_dir / "memory.db")
    prompt = HINTS[args.arm] + "\n\n" + TASK.format(url=url)
    command, env = HARNESSES[args.harness](args.model, prompt, mcp_servers(args.arm, cdp, run_dir, args.patient), run_dir)
    (run_dir / ".sandbox.sb").write_text(sandbox_profile(run_dir))
    out_dir = BENCH / "results" / args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = f"{args.harness}.{args.model.replace('/', '_')}.{args.arm}.{form.name}.{args.patient}.r{args.repeat}"
    log, err = out_dir / f"{tag}.jsonl", out_dir / f"{tag}.err"
    run_log, run_err = run_dir / ".run.jsonl", run_dir / ".run.err"  # results/ is denied inside the sandbox (Node aborts if stdout/stderr live there)
    started = time.time()
    stop_rec = threading.Event()
    rec_thread = None
    if getattr(args, "record_frames", None):
        frames_dir = Path(args.record_frames)
        frames_dir.mkdir(parents=True, exist_ok=True)
        def _record() -> None:
            idx = 0
            try:
                with sync_playwright() as rpw:
                    rb = rpw.chromium.connect_over_cdp(f"http://127.0.0.1:{cdp}")
                    try:
                        while not stop_rec.is_set():
                            pages = [t for c in rb.contexts for t in c.pages if form.name in t.url]
                            if pages:
                                t_ms = int((time.time() - started) * 1000)
                                pages[-1].screenshot(path=str(frames_dir / f"{idx:05d}_{t_ms:07d}.png"))
                                idx += 1
                            stop_rec.wait(0.35)
                    finally:
                        rb.close()
            except Exception:
                pass
        rec_thread = threading.Thread(target=_record, daemon=True)
        rec_thread.start()
    timed_out = False
    with run_log.open("w") as o, run_err.open("w") as e:
        proc = subprocess.Popen(["sandbox-exec", "-f", str(run_dir / ".sandbox.sb"), *command], cwd=run_dir, stdout=o, stderr=e,
                                stdin=subprocess.DEVNULL, env={**os.environ, "PWD": str(run_dir), **env}, start_new_session=True)  # some harnesses take PWD over the real cwd
        try:
            code = proc.wait(timeout=args.timeout)
        except subprocess.TimeoutExpired:
            timed_out, code = True, None
            os.killpg(proc.pid, 9)
    shutil.move(run_log, log)
    shutil.move(run_err, err)
    elapsed = time.time() - started
    stop_rec.set()
    if rec_thread is not None:
        rec_thread.join(timeout=3)
    if args.harness == "codex" and not (run_dir / ".codex/auth.json").is_symlink():  # a refresh replaced the link: keep the new login
        shutil.copy(run_dir / ".codex/auth.json", HOME / ".codex/auth.json")
    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{cdp}")
        page = next(t for c in browser.contexts for t in c.pages if form.name in t.url)
        read = page.evaluate("() => window.__ffRead()")
        browser.close()
    chrome.kill()
    server.shutdown()
    try:
        report = json.loads((run_dir / "report.json").read_text())
    except (OSError, ValueError):
        report = None
    if args.memory and (run_dir / "memory.db").exists():
        shutil.copy(run_dir / "memory.db", args.memory)
    result = scorer.score(form, p, read)
    spent = usage(args.harness, log, run_dir)
    failed = (code != 0 and not timed_out) or spent["model_calls"] == 0
    row = {"harness": args.harness, "model": args.model, "arm": args.arm, "form": form.name, "patient": args.patient, "split": form.split,
           "repeat": args.repeat, "failed": failed, "exit_code": code, "timed_out": timed_out, "seconds": round(elapsed, 1),
           "failure": err.read_text(errors="replace")[-600:] if failed else None, **spent, **result,
           **scorer.score_report(form, p, result, report, schema), "agent_report": report, "log": str(log.relative_to(BENCH)),
           "run_dir": str(run_dir)}
    (out_dir / f"{tag}.json").write_text(json.dumps(row, indent=1, default=str))
    if not args.keep:
        shutil.rmtree(run_dir, ignore_errors=True)
        shutil.rmtree(profile, ignore_errors=True)
    return row


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--harness", required=True, choices=sorted(HARNESSES))
    ap.add_argument("--model", required=True, help="as the harness names it; hermes takes provider/model")
    ap.add_argument("--arm", required=True, choices=sorted(HINTS))
    ap.add_argument("--form", required=True)
    ap.add_argument("--patient", required=True)
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=900)
    ap.add_argument("--heldout", action="store_true")
    ap.add_argument("--headed", action="store_true", help="show the browser window")
    ap.add_argument("--memory", help="form-memory database carried into and out of this run (formmatic arm)")
    ap.add_argument("--keep", action="store_true", help="keep the run folder for debugging")
    ap.add_argument("--record-frames", help="capture timestamped JPEG frames of the live browser into this directory")
    ap.add_argument("--out-dir", default="agents")
    row = run(ap.parse_args())
    show = {k: v for k, v in row.items() if k not in ("rows", "agent_report", "models", "raw")}
    print(json.dumps(show, indent=1, default=str))
    for r in row["rows"]:
        if r["outcome"] not in ("correct", "skipped"):
            print(f'  {r["outcome"]:10} {r["fid"]:30} got={str(r["value"])[:50]!r} expected={r["decision"]} {str(r["expect"])[:60]}')
    if row["failed"]:
        raise SystemExit("FAILED RUN, not a result")


if __name__ == "__main__":
    main()
