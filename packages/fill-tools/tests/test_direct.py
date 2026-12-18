"""Which fields code answers from the record, and which it leaves to the model. No browser, no API calls.

bench/.venv/bin/python -m unittest packages/fill-tools/tests/test_direct.py
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fill_tools.direct import answer_from_record  # noqa: E402
from fill_tools.inspect_form import Field  # noqa: E402
from fill_tools.record import Record  # noqa: E402
from fill_tools.validate import _option, validate  # noqa: E402

RECORD = {
    "demographics": {
        "given_name": "Corina",
        "family_name": "Rutherford",
        "middle_names": ["Hae", "Jin"],
        "birth_sex": "F",
        "date_of_birth": "1994-12-18",
        "marital_status": "Married",
        "ssn": "999-38-4933",
    },
    "contact": {
        "address": {
            "line": ["436 McClure Junction"],
            "city": "Brockton",
            "state": "MA",
            "postal_code": "02302",
        },
        "phone": "555-397-6963",
    },
    "facts": [
        {
            "id": "F0111",
            "fact_key": "contact.email",
            "status": "known",
            "value": "corina@example.test",
        },
        {
            "id": "F0112",
            "fact_key": "social.occupation",
            "status": "missing",
            "value": None,
        },
        {
            "id": "F0113",
            "fact_key": "social.employer",
            "status": "known",
            "value": "Northgate Systems",
        },
    ],
}


def field(label, type="text", section="", question="", options=()):
    return Field(
        key=label,
        type=type,
        label=label,
        selector="x",
        frame=0,
        section=section,
        question=question,
        options=list(options),
    )


def value(f):
    answer = answer_from_record(f, Record(RECORD))
    return answer and answer["value"]


class Direct(unittest.TestCase):
    def test_identity_fields(self):
        self.assertEqual(value(field("First name")), "Corina")
        self.assertEqual(value(field("Your family name")), "Rutherford")
        self.assertEqual(value(field("Middle names")), "Hae Jin")
        self.assertEqual(value(field("ZIP code")), "02302")
        self.assertEqual(value(field("Home address")), "436 McClure Junction")
        self.assertEqual(
            value(field("Sex", "radio", options=["Female", "Male"])), "Female"
        )
        self.assertEqual(value(field("Email", "email")), "corina@example.test")
        self.assertEqual(
            value(field("Employer", section="Employment")), "Northgate Systems"
        )
        self.assertEqual(value(field("Last 4 of SSN")), "4933")

    def test_evidence_is_the_path_or_fact(self):
        self.assertEqual(
            answer_from_record(field("City"), Record(RECORD))["evidence_fact_ids"],
            ["contact.address.city"],
        )
        self.assertEqual(
            answer_from_record(field("Email", "email"), Record(RECORD))[
                "evidence_fact_ids"
            ],
            ["F0111"],
        )

    def test_someone_else_goes_to_the_model(self):
        for f in (
            field("Phone number", section="Emergency contact"),
            field("Their phone number"),
            field("Pharmacy phone"),
            field("Phone", section="Employment"),
            field("Date of birth", section="Policyholder"),
            field("Name"),
            field("Emergency contact name"),
            field("State", question="Where is your pharmacy?"),
        ):
            self.assertIsNone(value(f), f.label)

    def test_unknown_or_unsupported_goes_to_the_model(self):
        self.assertIsNone(
            value(field("Occupation"))
        )  # the fact is missing, so the model decides how to hold it
        self.assertIsNone(value(field("First name", "repeat")))


class Options(unittest.TestCase):
    def test_whole_words_only(self):
        self.assertIsNone(_option("US", ["Australia", "Canada"]))
        self.assertEqual(_option("Male", ["Female", "Male"]), "Male")
        self.assertIsNone(_option("male", ["Female", "Other"]))
        self.assertEqual(
            _option("English (United States)", ["English", "Spanish"]), "English"
        )
        self.assertEqual(
            _option("Married", ["Single", "Married or domestic partner"]),
            "Married or domestic partner",
        )


class RecordRetrieve(unittest.TestCase):
    RECORD = {
        "demographics": {"given_name": "Corina"},
        "finance": {"bank_account": "123456789", "pin": "4242", "loan_amount": "5000"},
        "facts": [
            {"id": "P1", "fact_key": "loan.amount", "status": "known", "value": "5000"},
            {
                "id": "P2",
                "fact_key": "emergency_contact",
                "status": "known",
                "value": {"name": "Jordan", "phone": "555-0100"},
            },
        ],
    }

    def test_arbitrary_fact_key_surfaced_by_token_match(self):
        lines = Record(self.RECORD).retrieve(["What is the loan amount?"])
        self.assertIn("P1", lines)
        self.assertIn("demographics.given_name", lines)

    def test_secrets_never_reach_the_prompt(self):
        for question in (
            "What is the loan amount?",
            "What is the name of your bank?",
            "Tell me about yourself",
        ):
            lines = Record(self.RECORD).retrieve([question])
            self.assertNotIn("bank_account", lines, question)
            self.assertNotIn("finance.pin", lines, question)
            self.assertNotIn("123456789", lines, question)

    def test_generic_value_keys_do_not_match_alone(self):
        lines = Record(self.RECORD).retrieve(["What is the name of your bank?"])
        self.assertNotIn("P2", lines)
        self.assertNotIn("Jordan", lines)
        lines2 = Record(self.RECORD).retrieve(
            ["What is the name and phone of your bank?"]
        )
        self.assertNotIn("P2", lines2)

    def test_flattens_arbitrary_sections_and_mixed_batch_falls_back(self):
        rec = Record(
            {
                "demographics": {"given_name": "Corina"},
                "work": {"employer": "Acme", "title": "Engineer"},
                "facts": [
                    {
                        "id": "P3",
                        "fact_key": "pet.breed",
                        "status": "known",
                        "value": "Labrador",
                    },
                ],
            }
        )
        lines = rec.retrieve(["First name", "What is your pet's breed?"])
        self.assertIn("demographics.given_name = Corina", lines)
        self.assertIn("work.employer = Acme", lines)
        self.assertIn("P3", lines)

    def test_cited_blocks_secrets(self):
        rec = Record(self.RECORD)
        self.assertIsNone(rec.cited("finance.pin"))
        self.assertIsNone(rec.cited("finance.bank_account"))
        self.assertEqual(rec.cited("finance.loan_amount"), ("known", "5000"))


class RecordRobustness(unittest.TestCase):
    def test_none_and_null_facts(self):
        self.assertEqual(Record(None).retrieve(["anything"]), "")
        record = Record(
            {
                "demographics": {"given_name": "Corina"},
                "facts": [None, {"bad": 1}, {"id": "F1", "fact_key": "x.y", "value": "z"}],
            }
        )
        self.assertIn("F1", record.retrieve(["x y"]))
        null_facts = Record({"demographics": {"given_name": "Corina"}, "facts": None})
        answer = answer_from_record(field("First name"), null_facts)
        self.assertEqual(answer["value"], "Corina")

    def test_ssn_legacy_key_fallback(self):
        record = Record({"demographics": {"synthetic_ssn": "999-38-4933"}, "facts": []})
        self.assertEqual(
            answer_from_record(field("Last 4 of SSN"), record)["value"], "4933"
        )

    def test_country_from_record(self):
        record = Record({"contact": {"address": {"country": "US"}}, "facts": []})
        self.assertEqual(answer_from_record(field("Country"), record)["value"], "US")


class ValidateGrounding(unittest.TestCase):
    def test_numeric_and_signoff_validation(self):
        rec = Record(RECORD)
        office = field("Office use ID")
        bad = validate(
            office,
            {"decision": "fill", "value": "12345", "evidence_fact_ids": ["demographics.given_name"]},
            rec,
        )
        self.assertEqual(bad["decision"], "needs_review")
        partial_digits = validate(
            office,
            {"decision": "fill", "value": "999-8888", "evidence_fact_ids": ["demographics.ssn"]},
            rec,
        )
        self.assertEqual(partial_digits["decision"], "needs_review")
        good_digits = validate(
            office,
            {"decision": "fill", "value": "4933", "evidence_fact_ids": ["demographics.ssn"]},
            rec,
        )
        self.assertEqual(good_digits["decision"], "fill")
        sig = validate(
            field("Applicant signature"),
            {
                "decision": "fill",
                "value": "Corina Rutherford",
                "evidence_fact_ids": ["demographics.given_name", "demographics.family_name"],
            },
            rec,
        )
        self.assertEqual(sig["decision"], "fill")


if __name__ == "__main__":
    unittest.main()


def test_contact_phone_requires_self_context():
    assert value(field("Contact Phone Number", "tel")) == "555-397-6963"
    assert value(field("Your contact telephone", "tel")) == "555-397-6963"
    for role in ["Emergency contact", "Guest", "Witness", "Previous employer", "Guardian"]:
        assert value(field("Contact phone number", "tel", section=role)) is None
    assert value(field("Backup contact phone", "tel")) is None
