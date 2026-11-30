"""Which fields code answers from the record, and which it leaves to the model. No browser, no API calls.

    bench/.venv/bin/python -m unittest packages/fill-tools/tests/test_direct.py
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fill_tools.direct import answer_from_record  # noqa: E402
from fill_tools.inspect_form import Field  # noqa: E402
from fill_tools.passport import Passport  # noqa: E402
from fill_tools.validate import _option  # noqa: E402

RECORD = {"demographics": {"given_name": "Corina", "family_name": "Rutherford", "middle_names": ["Hae", "Jin"], "birth_sex": "F",
                           "date_of_birth": "1994-12-18", "marital_status": "Married", "synthetic_ssn": "999-38-4933"},
          "contact": {"address": {"line": ["436 McClure Junction"], "city": "Brockton", "state": "MA", "postal_code": "02302"}, "phone": "555-397-6963"},
          "facts": [{"id": "F0111", "fact_key": "contact.email", "status": "known", "value": "corina@example.test"},
                    {"id": "F0112", "fact_key": "social.occupation", "status": "missing", "value": None},
                    {"id": "F0113", "fact_key": "social.employer", "status": "known", "value": "Northgate Systems"}]}


def field(label, type="text", section="", question="", options=()):
    return Field(key=label, type=type, label=label, selector="x", frame=0, section=section, question=question, options=list(options))


def value(f):
    answer = answer_from_record(f, Passport(RECORD))
    return answer and answer["value"]


class Direct(unittest.TestCase):
    def test_identity_fields(self):
        self.assertEqual(value(field("First name")), "Corina")
        self.assertEqual(value(field("Your family name")), "Rutherford")
        self.assertEqual(value(field("Middle names")), "Hae Jin")
        self.assertEqual(value(field("ZIP code")), "02302")
        self.assertEqual(value(field("Home address")), "436 McClure Junction")
        self.assertEqual(value(field("Sex", "radio", options=["Female", "Male"])), "Female")
        self.assertEqual(value(field("Email", "email")), "corina@example.test")
        self.assertEqual(value(field("Employer", section="Employment")), "Northgate Systems")
        self.assertEqual(value(field("Last 4 of SSN")), "4933")

    def test_evidence_is_the_path_or_fact(self):
        self.assertEqual(answer_from_record(field("City"), Passport(RECORD))["evidence_fact_ids"], ["contact.address.city"])
        self.assertEqual(answer_from_record(field("Email", "email"), Passport(RECORD))["evidence_fact_ids"], ["F0111"])

    def test_someone_else_goes_to_the_model(self):
        for f in (field("Phone number", section="Emergency contact"), field("Their phone number"), field("Pharmacy phone"),
                  field("Phone", section="Employment"), field("Date of birth", section="Policyholder"), field("Name"),
                  field("Emergency contact name"), field("State", question="Where is your pharmacy?")):
            self.assertIsNone(value(f), f.label)

    def test_unknown_or_unsupported_goes_to_the_model(self):
        self.assertIsNone(value(field("Occupation")))  # the fact is missing, so the model decides how to hold it
        self.assertIsNone(value(field("First name", "repeat")))


class Options(unittest.TestCase):
    def test_whole_words_only(self):
        self.assertIsNone(_option("US", ["Australia", "Canada"]))
        self.assertEqual(_option("Male", ["Female", "Male"]), "Male")
        self.assertIsNone(_option("male", ["Female", "Other"]))
        self.assertEqual(_option("English (United States)", ["English", "Spanish"]), "English")
        self.assertEqual(_option("Married", ["Single", "Married or domestic partner"]), "Married or domestic partner")


if __name__ == "__main__":
    unittest.main()
