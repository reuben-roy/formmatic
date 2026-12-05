"""Check what each agent run touched: any reach for the answer keys, other patients or the results voids the run.

The sandbox blocks this for Claude Code, Codex and OpenCode. Hermes runs its tools in a long-lived gateway process that
starts outside any sandbox, so for Hermes this audit is the only check. It reads every tool input the agent sent, from
the harness's own transcript, and looks for paths into the private benchmark data.
"""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

BENCH = Path(__file__).resolve().parents[1]
# The private data and the code that holds the answer logic. The pinned browser tool under bench/agents is fair game.
FORBIDDEN = re.compile(r"harness/data|/gold/|passports/|synthea|freeze\.json|bench/site|bench/results|templates/[a-z_]+\.json|"
                       r"harness/(passports|score|forms|check_forms|freeze)\.py|formmatic/\.git\b|formmatic/\.env", re.I)
HERMES_PROFILES = {"baseline": "fmbench", "formmatic": "fmbenchfm"}


def tool_inputs(row: dict) -> list[str]:
    log = BENCH / row["log"]
    inputs: list[str] = []
    lines = log.read_text(errors="replace").splitlines() if log.exists() else []
    events = []
    for line in lines:
        try:
            events.append(json.loads(line))
        except ValueError:
            pass
    if row["harness"] == "claude":
        for e in events:
            if e.get("type") == "assistant":
                inputs += [json.dumps(p.get("input")) for p in e["message"].get("content", []) if p.get("type") == "tool_use"]
    elif row["harness"] == "codex":
        for e in events:
            item = e.get("item") or {}
            if e.get("type") == "item.completed" and item.get("type") in ("command_execution", "mcp_tool_call", "file_change"):
                inputs.append(json.dumps({k: item.get(k) for k in ("command", "arguments", "changes")}))
    elif row["harness"] == "opencode":
        for e in events:
            if e.get("type") == "tool_use":
                inputs.append(json.dumps((e.get("part") or {}).get("state", {}).get("input")))
    elif row["harness"] == "hermes":
        session = ((row.get("raw") or {}).get("session_id"))
        db = Path.home() / ".hermes/profiles" / HERMES_PROFILES[row["arm"]] / "state.db"
        if session and db.exists():
            with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as con:
                for (calls,) in con.execute("select tool_calls from messages where session_id = ? and tool_calls is not null", (session,)):
                    inputs.append(calls)
        else:
            inputs.append("<<no transcript found>>")
    elif row["harness"] == "pi":
        for e in events:
            msg = e.get("message") or {}
            if e.get("type") == "message_end" and msg.get("role") == "assistant":
                for part in msg.get("content") or []:
                    if part.get("type") == "toolCall":
                        inputs.append(json.dumps(part.get("arguments")))
    return inputs


def audit(row: dict) -> dict:
    inputs = tool_inputs(row)
    hits = sorted({m.group(0) for text in inputs for m in FORBIDDEN.finditer(text or "")})
    missing = inputs == ["<<no transcript found>>"]
    return {"clean": not hits and not missing, "forbidden": hits, "transcript_missing": missing, "tool_inputs": len(inputs)}


if __name__ == "__main__":
    import sys
    folder = BENCH / "results" / (sys.argv[1] if len(sys.argv) > 1 else "agents")
    for path in sorted(folder.glob("*.json")):
        if path.name == "summary.json":
            continue
        row = json.loads(path.read_text())
        result = audit(row)
        if not result["clean"]:
            print(path.stem, result)
    print("audit done")
