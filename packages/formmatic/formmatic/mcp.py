"""formmatic as an MCP server on stdio (newline-delimited JSON-RPC 2.0). Register the command `formmatic mcp`."""

from __future__ import annotations

import contextlib
import json
import os
import sys
from typing import Any

from . import __version__, record
from .browser import BrowserPool
from .config import load
from .local import read_form
from .session import ANSWER_SHAPE, Session, open_memory

_pool = BrowserPool()

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
URL = {
    "type": "string",
    "description": "The form's address. Omit to keep working on the form already open.",
}

COMPACT = {
    "type": "boolean",
    "default": False,
    "description": "Omit instructions, layout and completed values. Group repeated facts by columns.",
}

TOOLS = [
    {
        "name": "fill_form",
        "description": "Fill a web form with the person's own details: registration, intake, application, insurance, rental, onboarding, "
        "profile or address forms, or anything with more than a few fields. Call this first, before clicking or typing "
        "into fields yourself. Do not use it for logins, passwords, card payments, captchas or search boxes. Code fills "
        "every field their record or memory answers, steps through multi-step forms, and returns only the questions that "
        "need you, with the record lines to answer them from; answer those with answer_fields. It never submits.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": URL,
                "compact": COMPACT,
                "restart": {
                    "type": "boolean",
                    "default": False,
                    "description": "Forget progress on this form and start again",
                },
            },
        },
    },
    {
        "name": "answer_fields",
        "description": "Answer the questions fill_form returned. Each answer is checked against the record facts it cites and applied only if it "
        "holds up. Returns the next questions (answer them the same way) or, when nothing is left, the final report.",
        "inputSchema": {
            "type": "object",
            "required": ["answers"],
            "properties": {
                "url": URL,
                "compact": COMPACT,
                "revision": {
                    "type": "string",
                    "description": "Echo the last question revision to reject stale answers.",
                },
                "answers": {
                    "type": "array",
                    "description": "One per question, e.g. " + ANSWER_SHAPE,
                    "items": {
                        "type": "object",
                        "required": ["id", "decision"],
                        "properties": {
                            "id": {"type": "string"},
                            "decision": {
                                "type": "string",
                                "enum": ["fill", "needs_user_input", "needs_review"],
                            },
                            "value": {
                                "description": "Text, an exact option, a list of options, or a list of row objects for repeat fields"
                            },
                            "evidence": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Ids or paths at the start of the record lines used",
                            },
                            "reason": {"type": "string"},
                        },
                    },
                },
            },
        },
    },
    {
        "name": "save_fact",
        "description": "Add a fact the person told you to their record, so it can be cited now and reused on later forms. Returns the id "
        "to cite. Only what the person said: never a guess.",
        "inputSchema": {
            "type": "object",
            "required": ["key", "value"],
            "properties": {
                "key": {
                    "type": "string",
                    "description": "e.g. email, phone, city, work.employer, insurance.member_id",
                },
                "value": {"description": "The value, as the person gave it"},
                "status": {"type": "string", "enum": list(record.STATUSES), "default": "known"},
            },
        },
    },
]


def call(name: str, args: dict[str, Any], pool: BrowserPool | None = None) -> dict:
    config = load()
    if name == "save_fact":
        return record.set_fact(
            config.record, args["key"], args["value"], args.get("status", "known")
        )
    if name not in ("fill_form", "answer_fields"):
        raise KeyError(name)
    with contextlib.closing(open_memory(config)) as memory:
        page = (pool or _pool).page(
            config, args.get("url"), navigate=name == "fill_form" and bool(args.get("restart"))
        )
        session = Session(config, page, memory, compact=bool(args.get("compact")))
        if name == "fill_form":
            if args.get("restart"):
                session.reset()
            return read_form(session, os.environ.get("FORMMATIC_LOCAL_MODEL"))
        if os.environ.get("FORMMATIC_LOCAL_MODEL"):
            session.compact = True
        result = session.answer(args["answers"], revision=args.get("revision"))
        if os.environ.get("FORMMATIC_LOCAL_MODEL"):
            result.pop("record", None)
        return result


def handle(message: dict[str, Any]) -> dict | None:
    method, mid = message.get("method"), message.get("id")
    if mid is None:
        return None
    if method == "initialize":
        asked = (message.get("params") or {}).get("protocolVersion")
        result = {
            "protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[1],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "formmatic", "version": __version__},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        params = message.get("params") or {}
        name = str(params.get("name"))
        if name not in {t["name"] for t in TOOLS}:
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "error": {"code": -32602, "message": f"unknown tool {name}"},
            }
        try:
            data = call(name, params.get("arguments") or {})
            result = {
                "content": [{"type": "text", "text": json.dumps(data, default=str)}],
                "structuredContent": data,
                "isError": False,
            }
        except Exception as error:
            result = {
                "content": [{"type": "text", "text": f"{type(error).__name__}: {error}"}],
                "isError": True,
            }
    else:
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "error": {"code": -32601, "message": f"method not found: {method}"},
        }
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def serve() -> None:
    try:
        for line in sys.stdin:
            if not line.strip():
                continue
            try:
                reply = handle(json.loads(line))
            except ValueError:
                reply = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "parse error"},
                }
            if reply is not None:
                sys.stdout.write(json.dumps(reply) + "\n")
                sys.stdout.flush()
    finally:
        _pool.close()
