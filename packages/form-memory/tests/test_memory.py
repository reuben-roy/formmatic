"""python -m unittest discover -s packages/form-memory/tests"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE))

from form_memory import FormMemory  # noqa: E402

RECORD = {
    "synthetic_id": "SYN-TEST",
    "demographics": {
        "given_name": "Corina",
        "family_name": "Rutherford",
        "date_of_birth": "1994-12-18",
    },
    "contact": {"phone": "555-0100"},
    "facts": [
        {
            "id": "F0001",
            "fact_key": "social.smoking_status",
            "status": "known",
            "value": "never",
            "valid_until": None,
        },
        {
            "id": "F0002",
            "fact_key": "medication.active",
            "status": "known",
            "value": {"name": "Lisinopril 10 mg"},
            "valid_until": None,
        },
        {
            "id": "F0003",
            "fact_key": "insurance.member_id",
            "status": "known",
            "value": "M-123",
            "valid_until": "2099-01-01",
        },
        {
            "id": "F0004",
            "fact_key": "emergency_contact",
            "status": "known",
            "value": {"name": "Sam", "phone": "555-0199"},
        },
    ],
}


class Memory(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.memory = FormMemory(Path(self.dir.name) / "m.db")
        self.memory.remember(
            "p",
            [
                {
                    "label": "First name",
                    "context": "About you",
                    "value": "Corina",
                    "evidence": ["demographics.given_name"],
                },
                {
                    "label": "Date of birth",
                    "context": "About you",
                    "value": "1994-12-18",
                    "evidence": ["demographics.date_of_birth"],
                },
                {
                    "label": "Phone number",
                    "context": "How to reach you",
                    "value": "555-0100",
                    "evidence": ["contact.phone"],
                },
                {
                    "label": "Emergency contact phone",
                    "context": "How to reach you",
                    "value": "555-0199",
                    "evidence": ["F0004"],
                },
                {
                    "label": "Tobacco use",
                    "context": "Health summary",
                    "value": "Never",
                    "evidence": ["F0001"],
                },
                {
                    "label": "List the medications you take now",
                    "context": "Health summary",
                    "value": "Lisinopril 10 mg",
                    "evidence": ["F0002"],
                },
                {
                    "label": "Member ID",
                    "context": "Coverage",
                    "value": "M-123",
                    "evidence": ["F0003"],
                },
                {
                    "label": "Could you be pregnant?",
                    "context": "Medical history",
                    "decision": "needs_user_input",
                },
            ],
            record=RECORD,
        )

    def tearDown(self):
        self.memory.close()
        self.dir.cleanup()

    def one(self, field, record=RECORD, **kw):
        return self.memory.recall("p", [field], record=record, **kw)[0]

    def test_same_form_again_is_an_exact_hit(self):
        hit = self.one({"label": "First name", "context": "About you"})
        self.assertEqual(
            (hit["status"], hit["match"], hit["value"]), ("hit", "exact", "Corina")
        )
        self.assertTrue(hit["checked_against_record"])

    def test_paraphrased_label_is_a_canonical_hit(self):
        hit = self.one({"label": "Given name", "context": "Who is updating"})
        self.assertEqual(
            (hit["status"], hit["match"], hit["value"]), ("hit", "canonical", "Corina")
        )
        self.assertEqual(
            self.one({"label": "Birthdate", "context": "Patient"})["value"],
            "1994-12-18",
        )

    def test_a_question_about_someone_else_never_matches(self):
        self.assertEqual(
            self.one({"label": "Phone number", "context": "How to reach you"})["value"],
            "555-0100",
        )
        self.assertEqual(
            self.one({"label": "Their phone number", "context": "Contact"})["status"],
            "miss",
        )
        self.assertEqual(
            self.one({"label": "Phone", "context": "Emergency contact"})["status"],
            "miss",
        )
        self.assertEqual(
            self.one({"label": "Phone", "context": "Your pharmacy"})["status"], "miss"
        )

    def test_changed_conflicted_or_expired_evidence_is_stale(self):
        changed = copy.deepcopy(RECORD)
        changed["facts"][1]["value"] = {"name": "Metformin 500 mg"}
        hit = self.one(
            {"label": "List the medications you take now", "context": "Health summary"},
            record=changed,
        )
        self.assertEqual(hit["status"], "stale")
        self.assertNotIn("value", hit)
        conflicted = copy.deepcopy(RECORD)
        conflicted["facts"][0]["status"] = "conflicted"
        self.assertEqual(
            self.one(
                {"label": "Tobacco use", "context": "Health summary"}, record=conflicted
            )["status"],
            "stale",
        )
        expired = copy.deepcopy(RECORD)
        expired["facts"][2]["valid_until"] = "2001-01-01"
        self.assertEqual(
            self.one({"label": "Member ID", "context": "Coverage"}, record=expired)[
                "status"
            ],
            "stale",
        )

    def test_an_abstention_holds_only_for_the_same_record(self):
        hit = self.one(
            {"label": "Could you be pregnant?", "context": "Medical history"}
        )
        self.assertEqual(
            (hit["status"], hit["decision"], hit["value"]),
            ("hit", "needs_user_input", None),
        )
        changed = copy.deepcopy(RECORD)
        changed["facts"].append(
            {
                "id": "F0005",
                "fact_key": "pregnancy.status",
                "status": "known",
                "value": "not pregnant",
            }
        )
        self.assertEqual(
            self.one(
                {"label": "Could you be pregnant?", "context": "Medical history"},
                record=changed,
            )["status"],
            "stale",
        )
        self.assertEqual(
            self.one(
                {"label": "Could you be pregnant?", "context": "Medical history"},
                record=None,
            )["status"],
            "miss",
        )

    def test_value_must_fit_the_new_fields_options(self):
        hit = self.one(
            {
                "label": "Tobacco use",
                "context": "Health summary",
                "options": ["Have never smoked", "Quit smoking", "Smoke now"],
            }
        )
        self.assertEqual(hit["value"], "Have never smoked")
        miss = self.one(
            {
                "label": "Tobacco use",
                "context": "Health summary",
                "options": ["Yes", "No"],
            }
        )
        self.assertEqual(miss["status"], "miss")
        self.assertEqual(miss["candidates"][0]["value"], "Never")

    def test_signatures_secrets_and_per_visit_answers_are_refused(self):
        result = self.memory.remember(
            "p",
            [
                {
                    "label": "Patient signature (type full name to sign)",
                    "value": "Corina Rutherford",
                },
                {"label": "Reason for today's visit", "value": "cough"},
                {"label": "Portal password", "value": "hunter2"},
                {"label": "Card number", "value": "4111"},
            ],
        )
        self.assertEqual(result["stored"], 0)
        self.assertEqual(len(result["skipped"]), 4)
        self.assertEqual(
            self.one({"label": "Signature", "context": ""})["status"], "miss"
        )

    def test_the_date_itself_is_per_occasion_but_other_today_fields_store(self):
        result = self.memory.remember(
            "p",
            [
                {"label": "Date today", "value": "2026-12-09"},
                {"label": "Today", "value": "2026-12-09"},
                {"label": "How did you hear about us?", "value": "Search"},
            ],
        )
        self.assertEqual(result["stored"], 0)
        self.assertEqual(
            self.one({"label": "Date today", "context": ""})["status"], "miss"
        )
        self.assertEqual(
            self.one({"label": "How did you hear about us?", "context": ""})["status"],
            "miss",
        )
        stored = self.memory.remember(
            "p",
            [
                {"label": "Today's preferred contact method", "value": "email"},
                {"label": "Today's availability", "value": "afternoons"},
            ],
        )
        self.assertEqual(stored["stored"], 2)

    def test_a_persons_answer_outranks_the_models(self):
        self.memory.remember(
            "p",
            [
                {
                    "label": "Preferred pharmacy",
                    "value": "Main St Pharmacy",
                    "source": "user",
                }
            ],
        )
        result = self.memory.remember(
            "p",
            [{"label": "Preferred pharmacy", "value": "Elm Pharmacy"}],
            source="model",
        )
        self.assertEqual(result["skipped"][0]["reason"], "kept the person's own answer")
        self.assertEqual(
            self.one({"label": "Preferred pharmacy"}, record=None)["value"],
            "Main St Pharmacy",
        )

    def test_disagreeing_memories_are_not_served(self):
        self.memory.remember(
            "p", [{"label": "Given name", "context": "Applicant", "value": "Cori"}]
        )
        hit = self.one({"label": "First name", "context": "Registration"}, record=None)
        self.assertEqual(hit["status"], "miss")
        self.assertEqual(len(hit["candidates"]), 2)

    def test_profiles_are_separate(self):
        self.assertEqual(
            self.memory.recall(
                "other", [{"label": "First name", "context": "About you"}]
            )[0]["status"],
            "miss",
        )

    def test_strict_level_needs_the_same_wording(self):
        self.assertEqual(
            self.one(
                {"label": "Given name", "context": "Who is updating"}, level="exact"
            )["status"],
            "miss",
        )


def run(*args, stdin=None, env=None):
    done = subprocess.run(
        [sys.executable, "-m", "form_memory", *args],
        input=stdin,
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(PACKAGE), **(env or {})},
        check=True,
    )
    return done.stdout


class Interfaces(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.env = {
            "FORM_MEMORY_DB": str(Path(self.dir.name) / "m.db"),
            "FORM_MEMORY_PROFILE": "p",
        }
        self.record = Path(self.dir.name) / "record.json"
        self.record.write_text(json.dumps(RECORD))

    def tearDown(self):
        self.dir.cleanup()

    def test_cli_round_trip(self):
        report = {
            "answers": [
                {
                    "label": "Last name",
                    "value": "Rutherford",
                    "evidence_fact_ids": ["demographics.family_name"],
                }
            ]
        }
        stored = json.loads(
            run(
                "remember",
                "--record",
                str(self.record),
                "-",
                stdin=json.dumps(report),
                env=self.env,
            )
        )
        self.assertEqual(stored["stored"], 1)
        out = json.loads(
            run(
                "recall",
                "--record",
                str(self.record),
                "--label",
                "Family name",
                env=self.env,
            )
        )
        self.assertEqual((out["hits"], out["results"][0]["value"]), (1, "Rutherford"))
        listed = json.loads(run("list", env=self.env))
        self.assertEqual(listed["answers"][0]["times_used"], 1)

    def test_mcp_server(self):
        messages = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "t", "version": "0"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "remember_answers",
                    "arguments": {
                        "profile": "p",
                        "record_path": str(self.record),
                        "answers": [
                            {
                                "label": "Date of birth",
                                "context": "About you",
                                "value": "1994-12-18",
                                "evidence": ["demographics.date_of_birth"],
                            }
                        ],
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "recall_answers",
                    "arguments": {
                        "profile": "p",
                        "record_path": str(self.record),
                        "fields": [{"label": "DOB", "context": "Patient"}],
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "no_such_tool", "arguments": {}},
            },
        ]
        lines = run(
            "mcp", stdin="".join(json.dumps(m) + "\n" for m in messages), env=self.env
        ).splitlines()
        replies = {r["id"]: r for r in map(json.loads, lines)}
        self.assertEqual(sorted(replies), [1, 2, 3, 4, 5])
        self.assertEqual(replies[1]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(
            {t["name"] for t in replies[2]["result"]["tools"]},
            {"recall_answers", "remember_answers", "forget_answer", "list_answers"},
        )
        self.assertEqual(replies[3]["result"]["structuredContent"]["stored"], 1)
        self.assertEqual(
            replies[4]["result"]["structuredContent"]["results"][0]["value"],
            "1994-12-18",
        )
        self.assertEqual(replies[5]["error"]["code"], -32602)


if __name__ == "__main__":
    unittest.main()
