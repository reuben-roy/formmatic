"""What the person types into a field that was left for them is saved and reused, without the agent doing anything.

    bench/.venv/bin/python packages/formmatic/tests/test_autosave_user_answers.py

Fills a form whose record has no pharmacy, types a pharmacy into the page the way a person would, and calls fill again:
the value must land in record.json and memory.db, be reported as filled by the user, and come back on a restart and on
a second form with no question for the agent. Empty fields must not be captured.
"""

import functools
import http.server
import json
import os
import sqlite3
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
EMPLOYER = "Northgate Systems, Boston"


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


def agent(result: dict, *url: str) -> dict:
    """An agent that answers the emergency contact from the record and says the record has no answer for the rest."""
    known = {
        "emergency contact name": ("Jordan Rutherford", ["P0002"]),
        "relationship": ("Friend", ["P0002"]),
        "emergency contact phone": ("555-384-9845", ["P0002"]),
    }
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
        result = cli(
            "answer",
            "-",
            *(("--url", url[0]) if url else ()),
            stdin=json.dumps(answers),
        )
    return result


def on_page(form: str, action):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(env["FORMMATIC_CDP"])
        page = next(
            p for c in browser.contexts for p in reversed(c.pages) if form in p.url
        )
        out = action(page)
        browser.close()
    return out


def memory_rows() -> list[dict]:
    db = sqlite3.connect(home / "memory.db")
    db.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in db.execute("SELECT * FROM answers")]
    finally:
        db.close()


try:
    form = f"{base}/job_application/"
    first = cli("fill", form)
    report = agent(first)
    assert report["status"] == "done", report
    held = [r for r in report["needs_review"] if r["label"] == "Current employer"]
    assert held and held[0]["decision"] == "needs_user_input", report["needs_review"]
    assert report["filled"]["user"] == 0, report["filled"]
    assert not any(
        "employer" in json.dumps(f).lower()
        for f in json.loads((home / "record.json").read_text())["facts"]
    ), "nothing saved yet"

    # Nothing typed yet: a second read must not capture anything.
    idle = cli("fill")
    assert idle["filled"]["user"] == 0 and any(
        r["label"] == "Current employer" for r in idle["needs_review"]
    ), idle

    # The person types the employer, and a blank into the reference field, straight into the page.
    on_page(
        "job_application",
        lambda page: (
            page.fill("#current_employer", EMPLOYER),
            page.fill("#reference_contact", "   "),
        ),
    )
    after = cli("fill")
    assert after["status"] == "done" and after["filled"]["user"] == 1, after["filled"]
    assert not any(r["label"] == "Current employer" for r in after["needs_review"]), (
        after["needs_review"]
    )
    assert any(
        a["label"] == "Current employer"
        and a["value"] == EMPLOYER
        and a["source"] == "user"
        for a in after["answers"]
    ), after["answers"]
    assert any(r["label"] == "Reference contact" for r in after["needs_review"]), (
        "a blank is not captured"
    )

    data = json.loads((home / "record.json").read_text())
    saved = [f for f in data["facts"] if f["value"] == EMPLOYER]
    assert (
        len(saved) == 1
        and saved[0]["status"] == "known"
        and saved[0]["fact_key"] == "employment.current_employer"
    ), data["facts"]
    assert not any(f["value"] in ("", "   ") for f in data["facts"]), data["facts"]
    rows = [r for r in memory_rows() if json.loads(r["value"]) == EMPLOYER]
    assert (
        len(rows) == 1
        and rows[0]["source"] == "user"
        and json.loads(rows[0]["evidence"]) == [saved[0]["id"]]
    ), rows

    again = cli("fill")  # calling again does not save it twice
    assert (
        again["filled"]["user"] == 1
        and len(
            [
                f
                for f in json.loads((home / "record.json").read_text())["facts"]
                if f["value"] == EMPLOYER
            ]
        )
        == 1
    )

    # A restart of the same form fills the employer by itself, with no question for the agent.
    restart = cli("fill", form, "--restart")
    asked = " ".join(q["question"].lower() for q in restart.get("questions", []))
    assert "employer" not in asked, restart.get("questions")
    restart = agent(restart)
    assert not any(
        r["label"] == "Current employer" for r in restart["needs_review"]
    ), restart["needs_review"]
    assert (
        on_page(
            "job_application",
            lambda page: page.input_value("#current_employer"),
        )
        == EMPLOYER
    )

    # A second form with its own wording finds it too, through the record fact or memory.
    other = cli("fill", f"{base}/rental_application/", "--restart")
    assert other["status"] == "needs_answers", other
    assert not any("employer" in q["question"].lower() for q in other["questions"]), (
        other["questions"]
    )
    final = agent(
        other, f"{base}/rental_application/"
    )  # steps through to the Employment page, where "Employer name" lives
    assert final["status"] == "done", final
    assert not any(r["label"] == "Employer name" for r in final["needs_review"]), (
        final["needs_review"]
    )
    assert any(
        a["label"] == "Employer name" and a["value"] == EMPLOYER
        for a in final["answers"]
    ), final["answers"]
    print(
        "autosave      user answers saved:",
        after["filled"],
        "| 2nd form asks:",
        len(other.get("questions", [])),
    )
finally:
    subprocess.run(["pkill", "-f", f"remote-debugging-port={port}"])
    server.shutdown()
print("autosave ok")
