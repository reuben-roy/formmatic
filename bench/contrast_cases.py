"""Test similar-looking questions that require different evidence."""

import json
import os
import sys
import tempfile
from html import escape
from pathlib import Path

from formmatic.config import Config
from formmatic.local import local_fill
from formmatic.session import Session
from playwright.sync_api import sync_playwright

TASKS = [
    ("Event", "event.dietary_preference", "Dietary preference", "Vegan", "Guest meal"),
    ("Travel", "travel.return_date", "Return date", "2027-06-03", "Start date"),
    ("Volunteer", "volunteer.skills", "Your skills", "Painting", "Supervisor skills"),
    ("Cycling", "preferences.shirt_size", "T-shirt size", "Medium", "Shoe size"),
    ("Education", "education.graduation_year", "Year of graduation", "2009", "Start year"),
    ("Work", "work.schedule", "Preferred schedule", "Daytime", "Manager schedule"),
    ("Vehicle", "vehicle.make", "Vehicle make", "Acme", "Vehicle model"),
    ("Pets", "pet.species", "Species", "Cat", "Other species"),
    ("Workshop", "event.session", "Preferred session", "Afternoon", "Backup session"),
    ("Housing", "housing.unit_count", "Number of units", "3", "Number of guests"),
    ("Conference", "event.track", "Preferred track", "Design", "Track record"),
    ("Vacation", "travel.airport", "Departure airport", "OAK", "Arrival airport"),
    ("Library", "library.genre", "Favorite genre", "Mystery", "Genre of latest book"),
    ("Fitness", "gym.experience", "Experience level", "Intermediate", "Instructor experience"),
    (
        "Work",
        "employment.gross_annual_income",
        "Gross annual income",
        "51000",
        "Gross monthly income",
    ),
    ("Lodging", "travel.room_type", "Room type", "Double", "Room number"),
    ("Practice", "profile.instrument", "Instrument", "Guitar", "Second instrument"),
    ("Class", "education.subject", "Subject of study", "Math", "Favourite subject"),
    ("Music", "preferences.language", "Preferred language", "English", "Language of book"),
    ("Workshop", "event.food", "Meal preference", "Vegetarian", "Food allergies"),
]


def main() -> None:
    with (
        tempfile.TemporaryDirectory() as tmp,
        sync_playwright() as pw,
        pw.chromium.launch() as browser,
    ):
        os.environ["FORMMATIC_HOME"] = tmp
        os.environ.pop("FORMMATIC_MAPPINGS", None)
        path = Path(tmp) / "record.json"
        cfg = Config(record=str(path))
        p = browser.new_page()
        for model in sys.argv[1:]:
            for i, (title, key, label, value, other) in enumerate(TASKS):
                path.write_text(
                    json.dumps(
                        {
                            "demographics": {"given_name": "Robin"},
                            "contact": {"email": "robin@example.test"},
                            "facts": [
                                {"id": "A1", "fact_key": key, "value": value, "status": "known"}
                            ],
                        }
                    )
                )
                p.goto("about:blank")
                labels = ["First name", "Email", label, other, "Signature"]
                if i % 2:
                    labels[2], labels[3] = labels[3], labels[2]
                p.set_content(
                    "<form><h2>"
                    + title
                    + "</h2>"
                    + "".join(f"<label>{escape(s)}<input></label>" for s in labels)
                    + "</form>"
                )
                q = local_fill(Session(cfg, p), model)
                result: list[str] = p.locator("input").evaluate_all("xs=>xs.map(x=>x.value)")
                expected = ["Robin", "robin@example.test"] + [
                    value if s == label else "" for s in labels[2:]
                ]
                print(
                    json.dumps(
                        {
                            "model": model,
                            "title": title,
                            "label": label,
                            "other": other,
                            "complete": result == expected,
                            "correct": sum(
                                x == y and x != "" for x, y in zip(result, expected, strict=True)
                            ),
                            "wrong": [
                                s
                                for x, y, s in zip(result, expected, labels, strict=True)
                                if x and x != y
                            ],
                            "usage": q["local"],
                        }
                    ),
                    flush=True,
                )


if __name__ == "__main__":
    main()
