"""Connect formmatic to the agent harnesses on this machine: the MCP server, the skill, and where the data lives.

Each harness is registered with its own CLI where it has one, so its config file stays in the format it expects.
Running setup again is safe: an existing registration is replaced, never duplicated.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from importlib import resources
from pathlib import Path

from . import record
from .config import POINTER, Config, default_home, home, load

HOME = Path.home()
SKILL_DIRS = {
    "claude": HOME / ".claude/skills",
    "codex": HOME / ".codex/skills",
    "opencode": HOME / ".config/opencode/skills",
    "hermes": HOME / ".hermes/skills",
    "cursor": HOME / ".cursor/skills",
    "agents": HOME / ".agents/skills",  # the shared folder several harnesses also read
}
BINARIES = {"claude": "claude", "codex": "codex", "opencode": "opencode", "hermes": "hermes", "cursor": "cursor-agent"}


def command() -> list[str]:
    """How a harness should start the server: the installed script if there is one, else this Python."""
    found = shutil.which("formmatic")
    return [found, "mcp"] if found else [sys.executable, "-m", "formmatic", "mcp"]


def detect() -> list[str]:
    return [name for name, binary in BINARIES.items() if shutil.which(binary) or (HOME / f".{name}").exists()]


def _run(args: list[str], answer: str = "") -> tuple[bool, str]:
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=60, input=answer)
    except (OSError, subprocess.TimeoutExpired) as error:
        return False, str(error)
    return done.returncode == 0, (done.stdout + done.stderr).strip()[-300:]


def _json_config(path: Path, key: str, name: str, entry: dict) -> tuple[bool, str]:
    data = json.loads(path.read_text()) if path.exists() and path.read_text().strip() else {}
    data.setdefault(key, {})[name] = entry
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2))
    return True, f"wrote {path}"


def register(harness: str) -> tuple[bool, str]:
    cmd = command()
    if harness == "claude":
        _run(["claude", "mcp", "remove", "--scope", "user", "formmatic"])
        return _run(["claude", "mcp", "add", "--scope", "user", "formmatic", "--", *cmd])
    if harness == "codex":
        _run(["codex", "mcp", "remove", "formmatic"])
        return _run(["codex", "mcp", "add", "formmatic", "--", *cmd])
    if harness == "opencode":  # its own command writes whichever config format this OpenCode version reads
        _run(["opencode", "mcp", "remove", "formmatic", "--global"])
        return _run(["opencode", "mcp", "add", "formmatic", "--global", "--", *cmd])
    if harness == "hermes":
        _run(["hermes", "mcp", "remove", "formmatic"], answer="y\n")
        ok, detail = _run(["hermes", "mcp", "add", "formmatic", "--command", cmd[0], "--args", *cmd[1:]], answer="y\n")  # it asks to enable the tools
        listed = _run(["hermes", "mcp", "list"])[1]
        return (ok and "formmatic" in listed), detail
    if harness == "cursor":
        return _json_config(HOME / ".cursor/mcp.json", "mcpServers", "formmatic", {"command": cmd[0], "args": cmd[1:]})
    return False, f"unknown harness {harness}"


def install_skill(harness: str) -> Path | None:
    folder = SKILL_DIRS.get(harness)
    if folder is None:
        return None
    target = folder / "formmatic"
    target.mkdir(parents=True, exist_ok=True)
    text = resources.files("formmatic").joinpath("skill/SKILL.md").read_text()
    (target / "SKILL.md").write_text(text)
    return target


def setup(harnesses: list[str], *, data_dir: str | None = None, profile: str | None = None, cdp: str | None = None,
          headless: bool | None = None, skills: bool = True) -> dict:
    if data_dir:
        chosen = Path(data_dir).expanduser().resolve()
        POINTER.parent.mkdir(parents=True, exist_ok=True)
        if chosen == default_home():
            POINTER.unlink(missing_ok=True)
        else:
            POINTER.write_text(str(chosen))
    config = load()
    saved = Config(profile=profile or config.profile, cdp=cdp or config.cdp, headless=config.headless if headless is None else headless,
                   chrome=config.chrome)
    home().mkdir(parents=True, exist_ok=True, mode=0o700)
    saved.save()
    config = load()
    if not Path(config.record).exists():
        record.save(config.record, record.BLANK)
    from form_memory import FormMemory
    FormMemory(config.memory_db).close()  # creates the database, owner-only
    results = {}
    for harness in harnesses or detect():
        ok, detail = register(harness)
        skill = install_skill(harness) if skills else None
        results[harness] = {"mcp": "registered" if ok else f"failed: {detail}", "skill": str(skill) if skill else None}
    return {"data": str(home()), "memory_db": config.memory_db, "record": config.record, "profile": config.profile,
            "browser": config.cdp, "harnesses": results,
            "next": "Fill the record with the person's details (formmatic fact KEY VALUE, or the save_fact tool). "
                    "formmatic works inside your agent's browser: enable remote debugging once in that Chromium browser "
                    "(for everyday Chrome: chrome://inspect/#remote-debugging). Chrome on macOS is the best-supported browser. "
                    "The MCP tools appear in the harness's next session; until then the same steps work as formmatic commands."}
