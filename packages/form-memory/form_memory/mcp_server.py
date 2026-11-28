"""The memory as an MCP server on stdio, for harnesses that take tools over MCP instead of a shell.

Tools-only and dependency-free: newline-delimited JSON-RPC 2.0, as the MCP stdio transport specifies.
Register it with any MCP client as the command `form-memory mcp` (or `python -m form_memory mcp`).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from . import __version__
from .store import FormMemory

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")

FIELD = {"type": "object", "required": ["label"], "properties": {
    "label": {"type": "string", "description": "The field's own label or question, as shown"},
    "context": {"type": "string", "description": "Section heading or table question the field sits under"},
    "options": {"type": "array", "items": {"type": "string"}, "description": "The field's choices, if it has any"}}}
ANSWER = {"type": "object", "required": ["label"], "properties": {
    **FIELD["properties"],
    "value": {"description": "What was entered: a string, or a list for multi-choice fields"},
    "decision": {"type": "string", "enum": ["fill", "needs_user_input"], "default": "fill"},
    "evidence": {"type": "array", "items": {"type": "string"}, "description": "Record citations the value rests on"},
    "source": {"type": "string", "enum": ["user", "model"], "description": "user if the person typed or confirmed it"}}}
PROFILE = {"type": "string", "description": "Whose answers these are"}
RECORD = {"type": "string", "description": "Path to the person's record (JSON). Stale answers are then withheld."}

TOOLS = [
    {"name": "recall_answers",
     "description": "Look up answers this person already gave to these form fields. Call it before filling a form. "
                    "Fill each hit as given; work out misses yourself; treat candidates as hints, never as answers.",
     "inputSchema": {"type": "object", "required": ["profile", "fields"], "properties": {
         "profile": PROFILE, "record_path": RECORD, "fields": {"type": "array", "items": FIELD},
         "fuzzy": {"type": "boolean", "default": False}}}},
    {"name": "remember_answers",
     "description": "Save answers after they are entered and read back from the form, so later forms can reuse them. "
                    "Signatures, consent, staff fields, secrets and per-visit answers are refused.",
     "inputSchema": {"type": "object", "required": ["profile", "answers"], "properties": {
         "profile": PROFILE, "record_path": RECORD, "answers": {"type": "array", "items": ANSWER}}}},
    {"name": "forget_answer",
     "description": "Forget one remembered answer, or all of a profile's answers when label is omitted.",
     "inputSchema": {"type": "object", "required": ["profile"], "properties": {
         "profile": PROFILE, "label": {"type": "string"}, "context": {"type": "string"}}}},
    {"name": "list_answers",
     "description": "Every answer remembered for a profile, most used first.",
     "inputSchema": {"type": "object", "required": ["profile"], "properties": {"profile": PROFILE}}},
]


def _record(args: dict) -> dict | None:
    return json.loads(Path(args["record_path"]).read_text()) if args.get("record_path") else None


def call(memory: FormMemory, name: str, args: dict) -> dict:
    if name == "recall_answers":
        results = memory.recall(args["profile"], args["fields"], record=_record(args), level="fuzzy" if args.get("fuzzy") else "canonical")
        return {"hits": sum(r["status"] == "hit" for r in results), "results": results}
    if name == "remember_answers":
        return memory.remember(args["profile"], args["answers"], record=_record(args))
    if name == "forget_answer":
        return {"forgotten": memory.forget(args["profile"], args.get("label"), args.get("context") or "")}
    if name == "list_answers":
        return {"answers": memory.entries(args["profile"])}
    raise KeyError(name)


def handle(memory: FormMemory, message: dict) -> dict | None:
    method, mid = message.get("method"), message.get("id")
    if mid is None:  # a notification, such as notifications/initialized
        return None
    if method == "initialize":
        asked = (message.get("params") or {}).get("protocolVersion")
        result = {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0], "capabilities": {"tools": {}},
                  "serverInfo": {"name": "form-memory", "version": __version__}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        params = message.get("params") or {}
        try:
            data = call(memory, str(params.get("name")), params.get("arguments") or {})
            result = {"content": [{"type": "text", "text": json.dumps(data, default=str)}], "structuredContent": data, "isError": False}
        except KeyError as error:
            if params.get("name") not in {t["name"] for t in TOOLS}:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"unknown tool {error}"}}
            result = {"content": [{"type": "text", "text": f"missing argument {error}"}], "isError": True}
        except (OSError, ValueError, TypeError) as error:
            result = {"content": [{"type": "text", "text": str(error)}], "isError": True}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def serve(db: str | None = None) -> None:
    with FormMemory(db) as memory:
        for line in sys.stdin:
            if not line.strip():
                continue
            try:
                reply = handle(memory, json.loads(line))
            except ValueError:
                reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
            if reply is not None:
                sys.stdout.write(json.dumps(reply) + "\n")
                sys.stdout.flush()
