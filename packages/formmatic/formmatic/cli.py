"""formmatic: command line. Every command prints JSON, so an agent can drive it from a shell as well as over MCP.

formmatic setup [--harness claude codex opencode hermes cursor] [--data-dir DIR] [--profile NAME] [--headless]
formmatic fill URL [--restart]          open a form; code fills what it can and prints the questions left for you
formmatic answer FILE|-  [--url URL]    answers to those questions (JSON list); prints the next questions or the report
formmatic fact KEY VALUE [--status S]   add a fact the person told you to their record; prints the id to cite
formmatic record                        print the record
formmatic doctor                        check the browser, the database and the harness registrations
formmatic browser                       print the attached browser's CDP address (starts one only in explicit managed/explicit-endpoint modes)
formmatic install-browser               download Playwright's Chromium, for machines with no Chrome, Chromium or Edge
formmatic mcp                           the MCP server on stdio
"""

from __future__ import annotations

import argparse
import contextlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any, cast

from . import __version__, record
from .config import load
from .documents import attach
from .local import read_form


def _print(data) -> None:
    print(json.dumps(data, indent=1, default=str))


def _session(url: str | None, restart: bool = False):
    from .browser import page_for
    from .session import Session, open_memory

    config = load()
    stack = contextlib.ExitStack()
    memory = stack.enter_context(contextlib.closing(open_memory(config)))
    page = stack.enter_context(page_for(config, url, navigate=restart))
    session = Session(config, page, memory)
    if restart:
        session.reset()
    return stack, session


def doctor() -> dict:
    from .browser import find_chrome, find_everyday_browser, reachable, resolve
    from .setup import BINARIES, SKILL_DIRS

    config = load()
    everyday = find_everyday_browser()
    try:
        browser_mode, browser_endpoint = resolve(config)
    except RuntimeError as error:
        browser_mode, browser_endpoint = "error", str(error)
    report = {
        "version": __version__,
        "data": str(config.home),
        "memory_db": config.memory_db,
        "memory_db_exists": Path(config.memory_db).exists(),
        "record": config.record,
        "record_facts": None,
        "browser": browser_endpoint,
        "browser_mode": browser_mode,
        "browser_target": config.cdp,
        "browser_running": reachable(config.cdp),
        "everyday_browser": everyday[0] if everyday else None,
        "chrome": find_chrome(config),
        "harnesses": {},
    }
    if not everyday and config.cdp in ("auto", "chrome", "edge", "brave"):
        report["tip"] = (
            "Enable chrome://inspect/#remote-debugging in Chrome to fill forms in your everyday browser (with existing logins)."
        )
    if Path(config.record).exists():
        data = record.load(config.record)
        report["record_facts"] = (
            len(data["facts"])
            + sum(1 for _ in _leaves(data.get("demographics")))
            + sum(1 for _ in _leaves(data.get("contact")))
        )
    for name, binary in BINARIES.items():
        if shutil.which(binary):
            skill = SKILL_DIRS[name] / "formmatic/SKILL.md"
            report["harnesses"][name] = {"installed": True, "skill": skill.exists()}
    report["ok"] = bool(report["browser_running"]) and report["memory_db_exists"]
    return report


def _leaves(node):
    if isinstance(node, dict):
        for value in node.values():
            yield from _leaves(value)
    elif node not in (None, "", []):
        yield node


def _answer_batch(file: str) -> dict[str, Any]:
    data = json.loads(sys.stdin.read() if file == "-" else Path(file).read_text())
    if isinstance(data, list):
        return {"answers": data}
    if not isinstance(data, dict) or not isinstance(data.get("answers"), list):
        raise ValueError("Expected a list or an object containing an answers list")
    return cast(dict[str, Any], data)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        prog="formmatic",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="command", required=True)
    s = sub.add_parser("setup")
    s.add_argument(
        "--harness",
        nargs="*",
        default=[],
        help="default: every harness found on this machine",
    )
    s.add_argument("--data-dir", help="where the memory, record and browser profile live")
    s.add_argument("--profile", help="whose answers these are (default: me)")
    s.add_argument(
        "--cdp",
        help="auto (attach to your/agent's running Chromium with remote debugging on), chrome, edge, brave, managed (explicit opt-in: formmatic's own Chrome), or a CDP URL",
    )
    s.add_argument(
        "--headless",
        action="store_true",
        help="headless window for an explicitly managed/local browser",
    )
    s.add_argument("--no-skill", action="store_true")
    f = sub.add_parser("fill")
    f.add_argument("url", nargs="?")
    f.add_argument("--restart", action="store_true")
    f.add_argument("--local-model", help="Resolve label matches with an installed Ollama model")
    a = sub.add_parser("answer")
    for command in (a, f):
        command.add_argument(
            "--compact", action="store_true", help="Omit instructions, layout and completed values"
        )
    a.add_argument("file", help="JSON list of answers, or - for stdin")
    a.add_argument("--url")
    upload = sub.add_parser("attach", help="Attach one approved document to the current page")
    upload.add_argument("id", help="Upload ID from the latest read")
    upload.add_argument("file", type=Path)
    upload.add_argument("--origin", required=True)
    upload.add_argument(
        "--yes", action="store_true", required=True, help="Authorize immediate disclosure"
    )
    t = sub.add_parser("fact")
    t.add_argument("key")
    t.add_argument("value")
    t.add_argument("--status", default="known", choices=record.STATUSES)
    sub.add_parser("record")
    sub.add_parser("doctor")
    sub.add_parser("browser")
    sub.add_parser("install-browser")
    sub.add_parser("mcp")
    args = ap.parse_args(argv)

    if args.command == "mcp":
        from .mcp import serve

        serve()
        return
    try:
        if args.command == "setup":
            from .setup import setup

            _print(
                setup(
                    args.harness,
                    data_dir=args.data_dir,
                    profile=args.profile,
                    cdp=args.cdp,
                    headless=args.headless or None,
                    skills=not args.no_skill,
                )
            )
        elif args.command == "fill":
            stack, session = _session(args.url, args.restart)
            with stack:
                session.compact = args.compact
                _print(read_form(session, args.local_model))
        elif args.command == "answer":
            envelope = _answer_batch(args.file)
            stack, session = _session(args.url)
            with stack:
                session.compact = args.compact
                _print(session.answer(envelope["answers"], revision=envelope.get("revision")))
        elif args.command == "attach":
            stack, session = _session(None)
            with stack:
                _print(attach(session.page, session.path.name, args.id, args.file, args.origin))
        elif args.command == "fact":
            _print(record.set_fact(load().record, args.key, args.value, args.status))
        elif args.command == "record":
            _print(record.load(load().record))
        elif args.command == "doctor":
            _print(doctor())
        elif args.command == "install-browser":
            import subprocess

            done = subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"])
            _print({"installed": done.returncode == 0})
        elif args.command == "browser":
            from .browser import start

            _print({"browser": start(load())})
    except Exception as error:
        _print({"error": f"{type(error).__name__}: {error}"})
        sys.exit(1)
