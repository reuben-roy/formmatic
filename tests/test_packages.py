"""Script suites execute on import, so launch them separately from pytest discovery."""

import json
import os
import shutil
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

import pytest
from formmatic import setup
from playwright.sync_api import sync_playwright

SCRIPTS = [
    "packages/fill-tools/tests/test_memory_pipeline.py",
    "packages/fill-tools/tests/test_widgets.py",
    "packages/formmatic/tests/test_agent_flow.py",
    "packages/formmatic/tests/test_autosave_user_answers.py",
]


@pytest.mark.parametrize("script", SCRIPTS)
def test_browser_script(script: str, tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FORMMATIC_", "FORM_MEMORY_"))}
    env["FORMMATIC_HOME"] = str(tmp_path)
    chrome = shutil.which("google-chrome") if sys.platform == "linux" else None
    if chrome is None:
        with sync_playwright() as pw:
            chrome = pw.chromium.executable_path
    env["FORMMATIC_CHROME"] = chrome
    assert Path(env["FORMMATIC_CHROME"]).is_file()
    env["PYTHONPATH"] = os.pathsep.join(
        str(Path("packages", name).resolve()) for name in ("formmatic", "fill-tools", "form-memory")
    )
    subprocess.run([sys.executable, script], env=env, check=True, timeout=150)


@pytest.mark.parametrize("name", ["agents", "pi"])
def test_benchmark_lock(name: str) -> None:
    root = Path("bench", name)
    deps = json.loads((root / "package.json").read_text())["dependencies"]
    locked = json.loads((root / "package-lock.json").read_text())["packages"]
    assert deps and deps == locked[""]["dependencies"]
    for key, pin in deps.items():
        assert locked[f"node_modules/{key}"]["version"] == pin


def test_browser_tools() -> None:
    folder = Path("bench/pi/skills/browser-tools")
    assert json.loads((folder / "package.json").read_text())["type"] == "module"
    files = sorted(folder.glob("*.js"))
    assert len(files) >= 7
    for script in files:
        subprocess.run(["node", "--check", script], check=True)


def test_requirements() -> None:
    for line in Path("bench/harness/requirements.txt").read_text().splitlines():
        name, pin = line.split("==")
        assert version(name.split("[")[0]) == pin


def test_isolated_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup, "HOME", tmp_path)
    monkeypatch.setitem(setup.SKILL_DIRS, "cursor", tmp_path / ".cursor/skills")
    other = {"mcpServers": {"unrelated": {"command": "keep"}}}
    config = tmp_path / ".cursor/mcp.json"
    config.parent.mkdir()
    config.write_text(json.dumps(other))
    for _ in range(2):
        assert setup.register("cursor")[0]
        folder = setup.install_skill("cursor")
        assert folder and "fill_form" in (folder / "SKILL.md").read_text()
    saved = json.loads(config.read_text())["mcpServers"]
    assert saved["unrelated"] == {"command": "keep"}
    assert saved["formmatic"]["args"][-1] == "mcp"
