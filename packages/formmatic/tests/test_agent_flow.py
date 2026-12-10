"""What an agent does with formmatic, end to end, through the real CLI and MCP server. No model, no API calls.

    bench/.venv/bin/python packages/formmatic/tests/test_agent_flow.py

Uses a throwaway data folder and a headless Chrome of its own. Checks that code fills the record's own fields, that
the agent's answers are checked and applied, that a reloaded tab starts over, that the MCP server serves the same
flow, and that a second form reuses what the first one learned.
"""

import functools
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]


def _find_chrome() -> Path:
    """The browser to drive: $FORMMATIC_CHROME, else any Playwright-downloaded Chromium, else the macOS cache."""
    if os.environ.get("FORMMATIC_CHROME"):
        return Path(os.environ["FORMMATIC_CHROME"]).expanduser()
    for root in (
        Path.home() / "Library/Caches/ms-playwright",
        Path.home() / ".cache/ms-playwright",
    ):
        hits = (
            sorted(
                root.glob(
                    "chromium-*/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
                )
            )
            + sorted(root.glob("chromium-*/chrome-linux/chrome"))
            + sorted(
                root.glob(
                    "chromium-*/chrome-headless-shell-linux64/chrome-headless-shell"
                )
            )
        )
        if hits:
            return hits[-1]
    return (
        Path.home()
        / "Library/Caches/ms-playwright/chromium-1223/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
    )


CHROME = _find_chrome()
RECORD = {
    "demographics": {
        "given_name": "Corina",
        "family_name": "Rutherford",
        "date_of_birth": "1994-12-18",
    },
    "contact": {
        "phone": "555-397-6963",
        "address": {
            "line": ["436 McClure Junction"],
            "city": "Brockton",
            "state": "MA",
            "postal_code": "02302",
        },
    },
    "facts": [
        {
            "id": "P0001",
            "fact_key": "contact.email",
            "status": "known",
            "value": "corina@example.test",
        },
        {
            "id": "P0002",
            "fact_key": "emergency_contact",
            "status": "known",
            "value": {
                "name": "Jordan Rutherford",
                "phone": "555-384-9845",
                "relationship": "Friend",
            },
        },
    ],
}


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass


server = http.server.ThreadingHTTPServer(
    ("127.0.0.1", 0), functools.partial(Quiet, directory=str(HERE / "fixtures"))
)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_address[1]}"
home = Path(tempfile.mkdtemp())
(home / "record.json").write_text(json.dumps(RECORD))
with __import__("socket").socket() as s:
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
env = {
    **os.environ,
    "FORMMATIC_HOME": str(home),
    "FORMMATIC_HEADLESS": "1",
    "FORMMATIC_CDP": f"http://127.0.0.1:{port}",
    "FORMMATIC_CHROME": str(CHROME),
    "PYTHONPATH": ":".join(
        str(REPO / p)
        for p in ("packages/formmatic", "packages/fill-tools", "packages/form-memory")
    ),
}


def cli(*args, stdin=None) -> dict:
    done = subprocess.run(
        [sys.executable, "-m", "formmatic", *args],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout)


def answer_all(result: dict, known: dict) -> dict:
    """Stand-in for the agent: answers what it is told about, and says the record has no answer for the rest."""
    while result["status"] == "needs_answers":
        answers = []
        for q in result["questions"]:
            hit = next(
                (v for k, v in known.items() if k in q["question"].lower()), None
            )
            answers.append(
                {"id": q["id"], "decision": "fill", "value": hit[0], "evidence": hit[1]}
                if hit
                else {
                    "id": q["id"],
                    "decision": "needs_user_input",
                    "reason": "not in the record",
                }
            )
        result = cli("answer", "-", stdin=json.dumps(answers))
    return result


def page_values(form: str) -> dict:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(env["FORMMATIC_CDP"])
        page = next(
            p for c in browser.contexts for p in reversed(c.pages) if form in p.url
        )
        values = page.evaluate(
            "() => Object.fromEntries([...document.querySelectorAll('input,select,textarea')].filter(e => e.id).map(e => [e.id, e.value]))"
        )
        browser.close()
    return values


known = {
    "emergency contact name": ("Jordan Rutherford", ["P0002"]),
    "relationship": ("Friend", ["P0002"]),
    "emergency contact phone": ("555-384-9845", ["P0002"]),
    "reference contact": ("Dr. Who", ["P0099"]),
}
try:
    first = cli("fill", f"{base}/job_application/")
    assert (
        first["status"] == "needs_answers" and first["filled_so_far"]["record"] >= 8
    ), first["filled_so_far"]
    assert not any(
        w in q["question"].lower()
        for q in first["questions"]
        for w in ("first name", "last name", "date of birth", "email")
    ), first["questions"]
    assert "P0002" in first["record"], (
        "the emergency questions come with the line that answers them"
    )
    report = answer_all(first, known)
    assert (
        report["status"] == "done"
        and report["filled"]["agent"] == 3
        and not report["unconfirmed"]
    ), report
    assert any(
        r["label"] == "Reference contact" and "no evidence" in r["reason"]
        for r in report["needs_review"]
    ), "an invented citation is held"
    # A sign-off field is the person's and their agent's choice: it is asked like any other field, not blocked.
    assert not report["blocked"] and any(
        r["label"].startswith("Applicant signature") for r in report["needs_review"]
    ), report["needs_review"]
    values = page_values("job_application")
    assert (
        values["first_name"] == "Corina"
        and values["state"] == "Massachusetts"
        and values["emergency_contact_phone"] == "555-384-9845"
    ), values
    assert values["reference_contact"] == "", (
        "nothing reaches the page without evidence"
    )
    print(
        "cli flow    ",
        report["filled"],
        "questions for the agent:",
        report["questions_for_agent"],
    )

    again = cli("fill", f"{base}/job_application/", "--restart")
    assert (
        again["status"] == "needs_answers" and again["filled_so_far"]["memory"] >= 3
    ), again["filled_so_far"]
    print(
        "restart     ",
        again["filled_so_far"],
        "questions left:",
        len(again["questions"]),
    )

    fact = cli("fact", "work.employer", "Acme Corp")
    assert fact["cite"].startswith("P"), fact

    messages = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "fill_form",
                "arguments": {"url": f"{base}/rental_application/"},
            },
        },
    ]
    done = subprocess.run(
        [sys.executable, "-m", "formmatic", "mcp"],
        input="\n".join(map(json.dumps, messages)) + "\n",
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    replies = {r["id"]: r for r in map(json.loads, done.stdout.splitlines())}
    assert {t["name"] for t in replies[2]["result"]["tools"]} == {
        "fill_form",
        "answer_fields",
        "save_fact",
    }
    other = replies[3]["result"]["structuredContent"]
    assert not replies[3]["result"]["isError"] and other["status"] == "needs_answers", (
        replies[3]
    )
    asked = " ".join(q["question"].lower() for q in other["questions"])
    assert "given name" not in asked and "emergency contact name" not in asked, other[
        "questions"
    ]
    print(
        "mcp, 2nd form",
        other["filled_so_far"],
        "questions left:",
        len(other["questions"]),
    )
finally:
    subprocess.run(["pkill", "-f", f"remote-debugging-port={port}"])
    server.shutdown()
print("agent flow ok")
