"""Where formmatic keeps its files, chosen once at setup and overridable per process.

Everything lives in one data folder (default ~/.local/share/formmatic, or $FORMMATIC_HOME):
  config.json   the choices made at setup
  memory.db     remembered answers (SQLite, owner-only)
  record.json   the person's record: the facts answers are checked against
  sessions/     the state of each form being filled, so separate calls can continue it
  chrome/       the browser profile used only when a managed browser is explicitly requested

Each setting can be overridden with an environment variable, which is how a harness or a benchmark run points one
process somewhere else without touching the saved choices.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

DEFAULT_PORT = 9333
MANAGED_CDP = f"http://127.0.0.1:{DEFAULT_PORT}"
ENV = {"memory_db": "FORMMATIC_DB", "record": "FORMMATIC_RECORD", "profile": "FORMMATIC_PROFILE", "cdp": "FORMMATIC_CDP",
       "headless": "FORMMATIC_HEADLESS", "chrome": "FORMMATIC_CHROME"}


POINTER = Path.home() / ".config/formmatic/home"  # written by setup when the data folder is not the default


def default_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "formmatic"


def home() -> Path:
    if os.environ.get("FORMMATIC_HOME"):
        return Path(os.environ["FORMMATIC_HOME"]).expanduser()
    if POINTER.exists() and POINTER.read_text().strip():
        return Path(POINTER.read_text().strip()).expanduser()
    return default_home()


@dataclass
class Config:
    memory_db: str = ""
    record: str = ""
    profile: str = "me"
    cdp: str = "auto"
    headless: bool = False
    chrome: str = ""  # a browser executable; empty means find one

    @property
    def home(self) -> Path:
        return home()

    @property
    def sessions(self) -> Path:
        return home() / "sessions"

    def save(self) -> Path:
        path = home() / "config.json"
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_text(json.dumps(asdict(self), indent=1))
        path.chmod(0o600)
        return path


def load() -> Config:
    saved = {}
    path = home() / "config.json"
    if path.exists():
        saved = {k: v for k, v in json.loads(path.read_text()).items() if k in Config.__dataclass_fields__}
    config = Config(**saved)
    for key, name in ENV.items():
        if os.environ.get(name) not in (None, ""):
            value = os.environ[name]
            setattr(config, key, value.lower() in ("1", "true", "yes") if key == "headless" else value)
    config.memory_db = config.memory_db or str(home() / "memory.db")
    config.record = config.record or str(home() / "record.json")
    return config
