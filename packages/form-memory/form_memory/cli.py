"""form-memory: the same memory from any shell, so any agent harness can use it.

    form-memory recall   --profile ID [--record FILE] [--fuzzy] [FILE|-]      fields in, answers out
    form-memory recall   --profile ID --label "Date of birth" [--context "About you"]
    form-memory remember --profile ID [--record FILE] [--source user|model] [FILE|-]
    form-memory remember --profile ID --label "Preferred pharmacy" --value "Walgreens, Main St" --source user
    form-memory forget   --profile ID [--label L --context C]
    form-memory list     --profile ID
    form-memory profiles
    form-memory mcp                                                           MCP server on stdio

Input files are JSON: a list of fields, or an object with "fields" or "answers" (a fill report works as is).
FORM_MEMORY_DB, FORM_MEMORY_PROFILE and FORM_MEMORY_RECORD set defaults. Output is always JSON.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .store import FormMemory


def _items(args: argparse.Namespace, key: str) -> list[dict[str, Any]]:
    if args.label:
        item = {"label": args.label, "context": args.context or ""}
        if key == "answers":
            item.update(
                value=_value(args.value), evidence=args.evidence or [], decision=args.decision
            )
        else:
            item["options"] = args.options or []
        return [item]
    raw = sys.stdin.read() if args.file in (None, "-") else Path(args.file).read_text()
    data = json.loads(raw)
    if isinstance(data, dict):
        data = data.get(key) or data.get("fields") or data.get("answers") or []
    return data


def _value(text):
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return text


def _record(args: argparse.Namespace) -> dict[str, Any] | None:
    path = args.record or os.environ.get("FORM_MEMORY_RECORD")
    return json.loads(Path(path).read_text()) if path else None


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        prog="form-memory",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument(
        "--db",
        default=None,
        help="memory file (default $FORM_MEMORY_DB or ~/.local/share/form-memory/memory.db)",
    )
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("recall", "remember", "forget", "list"):
        p = sub.add_parser(name)
        p.add_argument("--profile", default=os.environ.get("FORM_MEMORY_PROFILE", "default"))
        if name in ("recall", "remember"):
            p.add_argument("file", nargs="?")
            p.add_argument(
                "--record", help="the person's record (JSON), so cited facts can be checked"
            )
        if name in ("recall", "remember", "forget"):
            p.add_argument("--label")
            p.add_argument("--context", default="")
        if name == "recall":
            p.add_argument("--options", nargs="*")
            p.add_argument(
                "--fuzzy", action="store_true", help="also accept near-identical wording"
            )
            p.add_argument(
                "--strict", action="store_true", help="only the exact same question and context"
            )
        if name == "remember":
            p.add_argument("--value")
            p.add_argument("--evidence", nargs="*")
            p.add_argument("--decision", default="fill", choices=["fill", "needs_user_input"])
            p.add_argument("--source", default="model", choices=["user", "model", "import"])
    sub.add_parser("profiles")
    sub.add_parser("mcp")
    args = ap.parse_args(argv)

    if args.command == "mcp":
        from .mcp_server import serve

        serve(args.db)
        return
    with FormMemory(args.db) as memory:
        if args.command == "recall":
            level = "exact" if args.strict else "fuzzy" if args.fuzzy else "canonical"
            results = memory.recall(
                args.profile, _items(args, "fields"), record=_record(args), level=level
            )
            out = {"hits": sum(r["status"] == "hit" for r in results), "results": results}
        elif args.command == "remember":
            out = memory.remember(
                args.profile, _items(args, "answers"), record=_record(args), source=args.source
            )
        elif args.command == "forget":
            out = {"forgotten": memory.forget(args.profile, args.label, args.context)}
        elif args.command == "list":
            out = {"profile": args.profile, "answers": memory.entries(args.profile)}
        else:
            out = {"profiles": memory.profiles()}
    json.dump(out, sys.stdout, indent=1, default=str)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
