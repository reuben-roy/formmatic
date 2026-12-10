"""answer_from_record: the person's own identity fields are answered in code, before any model call.

A field qualifies only when its whole label names one record field (``First name``, ``ZIP code``) and nothing around it
says the question is about someone or something else (an emergency contact, a pharmacy, a subscriber). Everything else
goes to the model as before. Answers still pass the validator, and one it rejects goes to the model instead.
"""

from __future__ import annotations

import re

# Whole-label patterns, matched after "your" / "patient's" / "applicant's" is dropped.
PATHS = [
    (r"(legal )?(first|given) name", "demographics.given_name"),
    (r"middle names?", "demographics.middle_names"),
    (r"(legal )?(last|family) name|surname", "demographics.family_name"),
    (r"date of birth|birth ?date|dob", "demographics.date_of_birth"),
    (r"(birth )?sex|sex assigned at birth", "demographics.birth_sex"),
    (r"marital status", "demographics.marital_status"),
    (r"race", "demographics.race"),
    (r"ethnicity", "demographics.ethnicity"),
    (r"(preferred|primary) language", "demographics.preferred_language"),
    (
        r"(street|home|mailing|current|residential|present) address|street( address)?|address( line 1)?",
        "contact.address.line",
    ),
    (r"city|town|town or city|city or town", "contact.address.city"),
    (r"state|state or province", "contact.address.state"),
    (r"country", "contact.address.country"),
    (r"zip|zip code|postal code|post code", "contact.address.postal_code"),
    (r"(home |cell |mobile )?phone( number)?|telephone|cell|mobile", "contact.phone"),
    (r"e-?mail( address)?", "contact.email"),
    (r"occupation|job title", "social.occupation"),
    (r"employer( name)?", "social.employer"),
    (
        r"last (4|four)( digits)? of (the )?(ssn|social security( number)?)",
        "demographics.ssn#last4",
    ),
]
SELF = re.compile(
    r"^(your|the (person|patient|applicant|customer|employee|member|individual|driver|student|renter|buyer)'?s|(person|patient|applicant|customer|employee|member|individual|driver|student|renter|buyer)'?s?)\s+",
    re.I,
)
# Words in the label's section, group or question that move it off the person filling in the form.
OTHER = re.compile(
    r"emergency|next of kin|\btheir\b|\bspouse|partner|guardian|parent|mother|father|child|dependent|relative|"
    r"subscriber|policy ?holder|insured|pharmac|physician|doctor|provider|landlord|reference|previous|prior|former",
    re.I,
)
# The same for the home and identity fields, which an employer, school or vehicle section also asks for.
ELSEWHERE = re.compile(r"employ|school|vehicle|office", re.I)
SEX = {"M": "Male", "F": "Female"}
STATES: dict[str, str] = dict(
    zip(
        "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split(),
        [
            "Alabama",
            "Alaska",
            "Arizona",
            "Arkansas",
            "California",
            "Colorado",
            "Connecticut",
            "Delaware",
            "District of Columbia",
            "Florida",
            "Georgia",
            "Hawaii",
            "Idaho",
            "Illinois",
            "Indiana",
            "Iowa",
            "Kansas",
            "Kentucky",
            "Louisiana",
            "Maine",
            "Maryland",
            "Massachusetts",
            "Michigan",
            "Minnesota",
            "Mississippi",
            "Missouri",
            "Montana",
            "Nebraska",
            "Nevada",
            "New Hampshire",
            "New Jersey",
            "New Mexico",
            "New York",
            "North Carolina",
            "North Dakota",
            "Ohio",
            "Oklahoma",
            "Oregon",
            "Pennsylvania",
            "Rhode Island",
            "South Carolina",
            "South Dakota",
            "Tennessee",
            "Texas",
            "Utah",
            "Vermont",
            "Virginia",
            "Washington",
            "West Virginia",
            "Wisconsin",
            "Wyoming",
        ],
    )
)
TYPES = {
    "text",
    "textarea",
    "email",
    "tel",
    "date",
    "select",
    "radio",
    "combobox",
    "ariaradio",
}


def _path(field) -> str | None:
    label = SELF.sub("", (field.label or "").strip().rstrip(":").strip()).lower()
    for pattern, path in PATHS:
        if re.fullmatch(pattern, label):
            return path
    return None


def _value(record, path: str) -> tuple[str, str] | None:
    """(value, evidence id) from the record's own fields, else from the one current fact with that key."""
    section, *rest = path.split(".")
    value = record.data.get(section) or {}
    for part in rest:
        value = value.get(part) if isinstance(value, dict) else None
    if isinstance(value, list):
        value = (
            " ".join(map(str, value))
            if path.endswith("middle_names")
            else (str(value[0]) if value else None)
        )
    if isinstance(value, str) and value:
        return value, path
    facts = [f for f in (record.data.get("facts") or []) if f.get("fact_key") == path]
    if (
        len(facts) == 1
        and facts[0].get("status", "known") == "known"
        and isinstance(facts[0].get("value"), str)
        and facts[0].get("value")
    ):
        return facts[0]["value"], facts[0].get("id", path)
    return None


def answer_from_record(field, record) -> dict | None:
    """A fill-plan entry, as the model would write it, or None when code should not answer this field."""
    if field.type not in TYPES:
        return None
    path = _path(field)
    if path is None:
        return None
    context = " ".join(
        part
        for part in (field.section, field.question, field.group, field.hint)
        if part
    )
    if OTHER.search(context) or (
        ELSEWHERE.search(context) and not path.startswith("social.")
    ):
        return None
    path, _, part = path.partition("#")
    found = _value(record, path)
    if found is None and path == "demographics.ssn":
        # Records written before the neutral rename stored this under the benchmark-era key.
        found = _value(record, "demographics.synthetic_ssn")
        if found is not None:
            path = "demographics.synthetic_ssn"
    if found is None:
        return None
    value, evidence = found
    # Another fact about the same thing (an alternate phone, a conflicted address) means the answer needs judgement.
    words = set(path.rsplit(".", 1)[1].split("_"))
    if any(
        words <= set((f.get("fact_key") or "").rsplit(".", 1)[-1].split("_"))
        and f.get("id") != evidence
        for f in (record.data.get("facts") or [])
    ):
        return None
    if path.endswith("birth_sex"):
        value = SEX.get(value, value)
    if part == "last4":  # only the four digits asked for ever leave the record
        digits = re.sub(r"\D", "", value)
        if len(digits) < 4:
            return None
        value = digits[-4:]
    # A choice must be offered word for word. Mapping one wording onto another ("Never Married" onto "Single") is left to the
    # model; only a state's code and a language's region are spelled out here.
    if field.options:
        wanted = {
            value.strip().lower(),
            STATES.get(value.strip().upper(), "").lower(),
            re.sub(r"\s*\(.*\)$", "", value).strip().lower(),
        } - {""}
        exact = [o for o in field.options if o.strip().lower() in wanted]
        if len(exact) != 1:
            return None
        value = exact[0]
    return {
        "decision": "fill",
        "value": value,
        "evidence_fact_ids": [evidence],
        "reason": f"from the record ({path})",
    }
