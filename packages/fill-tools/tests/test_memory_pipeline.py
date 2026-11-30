"""The pipeline with a form memory, end to end on two dev forms, with a stub in place of the model. No API calls.

    bench/.venv/bin/python packages/fill-tools/tests/test_memory_pipeline.py

Checks that the record's identity fields are answered in code, that a second visit asks the model only the per-visit question, that a
paraphrased form reuses what it can, and that a changed record changes the answer. The record is a tiny inline one, not benchmark data.
"""
import copy
import functools
import http.server
import json
import re
import sys
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path[:0] = [str(HERE.parent), str(REPO / "packages/form-memory")]
from fill_tools import map_fields as mapper  # noqa: E402
from fill_tools.passport import Passport  # noqa: E402
from fill_tools.pipeline import fill_form  # noqa: E402
from form_memory import FormMemory  # noqa: E402

CHROME = Path.home() / "Library/Caches/ms-playwright/chromium-1223/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
RECORD = {"synthetic_id": "SYN-STUB", "demographics": {"given_name": "Corina", "family_name": "Rutherford", "date_of_birth": "1994-12-18"},
          "contact": {"email": "corina@example.test"}, "facts": []}
KNOWN = [(r"first name|given name", "demographics.given_name"), (r"last name|family name", "demographics.family_name"),
         (r"date of birth|birthdate", "demographics.date_of_birth"), (r"e-?mail", "contact.email")]
asked: list[str] = []
current = {"record": RECORD}


def stub_ask(client, model, user, usage):
    """Answers the four identity questions from the record and abstains on the rest, like a careful model would."""
    usage.calls += 1
    assert user.startswith("Record:\n"), "the record leads the message, so its lines can be a cached prefix"
    rows = json.loads(user.split("\n\nQuestions:\n", 1)[1])
    record = current["record"]
    out = []
    for row in rows:
        asked.append(row["question"])
        ref = next((r for pattern, r in KNOWN if re.search(pattern, row["question"], re.I)), None)
        if ref and "emergency" not in row["question"].lower():
            section, name = ref.split(".")
            out.append({"field_key": row["field_key"], "decision": "fill", "value": record[section][name], "evidence_fact_ids": [ref]})
        else:
            out.append({"field_key": row["field_key"], "decision": "needs_user_input", "value": None, "evidence_fact_ids": []})
    return out


mapper.ask = stub_ask
class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass


handler = functools.partial(Quiet, directory=str(REPO / "bench/site"))
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_address[1]}"
memory = FormMemory(Path(tempfile.mkdtemp()) / "memory.db")


def visit(browser, form: str, record: dict, direct: bool = True) -> tuple[dict, list[str]]:
    asked.clear()
    current["record"] = record
    page = browser.new_page()
    page.goto(f"{base}/{form}/")
    page.wait_for_timeout(200)
    report = fill_form(page, Passport(copy.deepcopy(record)), "stub", {"input": 0, "cacheRead": 0, "output": 0}, memory=memory, profile="SYN-STUB", direct=direct)
    assert not page.evaluate("() => window.submitted || false"), "the pipeline must never submit"
    page.close()
    return report, list(asked)


with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=str(CHROME), headless=True)

    first, first_asked = visit(browser, "primary_care_registration", RECORD)
    print("first visit  ", {k: v for k, v in first["memory"].items() if k != "recalled"}, f"model calls {first['model_calls']}, questions {len(first_asked)}")
    assert first["memory"]["hits"] == 0 and first["memory"]["stored"] > 0 and first["model_calls"] > 0
    assert first["direct"] >= 4 and not any(re.search(r"first name|last name|date of birth|e-?mail", q, re.I) for q in first_asked), first_asked
    filled = {a["label"]: a["value"] for a in first["answers"]}
    assert filled.get("First name") == "Corina" and filled.get("Date of birth") == "1994-12-18", filled

    again, again_asked = visit(browser, "primary_care_registration", RECORD)
    print("second visit ", {k: v for k, v in again["memory"].items() if k != "recalled"}, f"model calls {again['model_calls']}, questions {len(again_asked)}")
    assert again["model_calls"] == 1 and again_asked == ["Health summary / Reason for today's visit"], again_asked
    assert {a["label"]: a["value"] for a in again["answers"]} == filled
    assert set(again["memory"]["by_match"]) == {"exact"}

    other, other_asked = visit(browser, "insurance_update", RECORD)
    print("other form   ", {k: v for k, v in other["memory"].items() if k != "recalled"}, f"model calls {other['model_calls']}, questions {len(other_asked)}")
    print("              reused:", ", ".join(f"{r['label']} ({r['decision']})" for r in other["memory"]["recalled"]))
    reused = {a["label"] for a in other["answers"]}
    assert {"Given name", "Family name", "Date of birth", "Email"} <= reused, reused
    assert not any(re.search(r"given name|family name|date of birth|e-?mail", q, re.I) for q in other_asked), other_asked

    moved = copy.deepcopy(RECORD)
    moved["demographics"]["given_name"] = "Cora"
    changed, changed_asked = visit(browser, "primary_care_registration", moved)
    print("record edited", {k: v for k, v in changed["memory"].items() if k != "recalled"}, f"model calls {changed['model_calls']}, questions {len(changed_asked)}")
    assert not any("First name" in q for q in changed_asked), "a record field is read from the record, not asked"
    assert {a["label"]: a["value"] for a in changed["answers"]}["First name"] == "Cora"

    # Without direct answers, memory holds no identity answers (they were read from the record), so the model is asked.
    plain, plain_asked = visit(browser, "primary_care_registration", moved, direct=False)
    print("no direct    ", {k: v for k, v in plain["memory"].items() if k != "recalled"}, f"model calls {plain['model_calls']}, questions {len(plain_asked)}")
    assert plain["direct"] == 0 and any("First name" in q for q in plain_asked), plain_asked
    changed = plain
    assert {a["label"]: a["value"] for a in changed["answers"]}["First name"] == "Cora"
    assert {a["label"]: a["value"] for a in changed["answers"]}["Last name"] == "Rutherford"

    browser.close()
server.shutdown()
print("memory pipeline ok")
