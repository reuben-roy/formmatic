"""Match whole labels to cited record fields while keeping different subjects separate."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

from form_memory.text import canonical, refuse_reason

from .inspect_form import Field
from .mappings import mapped, normalized
from .projections import birth_part, measurement, projection, smoking_field
from .record_lists import list_answer
from .related import contact_answer

# Whole-label patterns, matched after "your" / "patient's" / "applicant's" is dropped.
PATHS = [
    (r"(legal )?(first|given) name", "demographics.given_name"),
    (r"middle( names?)?", "demographics.middle_names"),
    (r"(legal )?((last|family) name|surname)", "demographics.family_name"),
    (r"date of birth|birth ?date|full birth date|birthday|dob", "demographics.date_of_birth"),
    (r"(birth )?sex|(sex|gender)( assigned)? at birth", "demographics.birth_sex"),
    (r"(current )?marital( status)?|relationship status", "demographics.marital_status"),
    (r"race( category)?", "demographics.race"),
    (r"ethnicity", "demographics.ethnicity"),
    (r"(preferred|primary) language( spoken)?", "demographics.preferred_language"),
    (
        r"(street|home|mailing|current|residential|present) address|street( address)?|address( line 1)?",
        "contact.address.line",
    ),
    (r"house number and street address", "contact.address.line"),
    (r"city|town|town or city|city or town", "contact.address.city"),
    (r"state|state or province", "contact.address.state"),
    (r"country", "contact.address.country"),
    (r"zip|zip code|postal code|post code", "contact.address.postal_code"),
    (
        r"(best |primary |home |cell |mobile )?phone( number)?|telephone|cell|mobile",
        "contact.phone",
    ),
    (r"e-?mail( address)?", "contact.email"),
    (
        r"(current )?(occupation( or trade)?|job title)|what do you do for work|line of work",
        "social.occupation",
    ),
    (
        r"(current )?employer( name)?|where do you work|company you work for( now)?",
        "social.employer",
    ),
    (
        r"(primary )?((health )?insurance( company| carrier| payer)?|health plan)",
        "insurance.primary.payer",
    ),
    (r"(health )?insurance member (id|number)", "insurance.member_id"),
    (r"(health )?insurance group (no\.?|number|id)", "insurance.group_number"),
    (r"(current )?monthly rent \(usd\)", "housing.monthly_rent_usd"),
    (r"(gross )?monthly income \(usd\)", "finance.monthly_income_usd"),
    (r"(year of graduation|graduation year)", "education.graduation_year"),
    (r"last school( attended)?", "education.last_school"),
    (r"(car|vehicle) (make|manufacturer)", "vehicle.make"),
    (r"(car|vehicle) model", "vehicle.model"),
    (r"(car|vehicle) year", "vehicle.year"),
    (r"(car |vehicle )?license plate( number)?", "vehicle.plate"),
    (
        r"(last|final) (4|four)( digits)? of ((the|your) )?(ssn|social security( number)?)",
        "demographics.ssn#last4",
    ),
]
SELF = re.compile(
    r"^(your|the (person|patient|applicant|customer|employee|member|individual|driver|student|renter|buyer|travell?er)'?s|(person|patient|applicant|customer|employee|member|individual|driver|student|renter|buyer|travell?er)'?s?)\s+",
    re.I,
)
# Words in the label's section, group or question that move it off the person filling in the form.
OTHER = re.compile(
    r"family history|other person|someone else|emergency|next of kin|\btheir\b|\bspouse|partner|guardian|parent|mother|father|child|dependent|relative|"
    r"guarantor|co[ -]?(applicant|signer|borrower)|beneficiary|manager|supervisor|caregiver|tutor legal|contacto de emergencia|urgence|conjoint|subscriber|policy ?holder|insured|pharmac|physician|doctor|provider|landlord|\breference|previous|prior|former",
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
    "number",
    "textarea",
    "email",
    "tel",
    "date",
    "select",
    "radio",
    "combobox",
    "listbox",
    "url",
    "repeat",
    "ariaradio",
}


AUTOFILL = {
    "name": "demographics.full_name",
    "given-name": "demographics.given_name",
    "additional-name": "demographics.middle_names",
    "family-name": "demographics.family_name",
    "bday": "demographics.date_of_birth",
    "email": "contact.email",
    "tel": "contact.phone",
    "address-line1": "contact.address.line",
    "address-level2": "contact.address.city",
    "address-level1": "contact.address.state",
    "postal-code": "contact.address.postal_code",
    "country": "contact.address.country",
    "country-name": "contact.address.country",
}
TRANSLATIONS = {
    "vorname": "given-name",
    "nachname": "family-name",
    "familienname": "family-name",
    "geburtsdatum": "bday",
    "telefonnummer": "tel",
    "e-mail-adresse": "email",
    "postleitzahl": "postal-code",
    "stadt": "address-level2",
    "cognome": "family-name",
    "data di nascita": "bday",
    "indirizzo email": "email",
    "città": "address-level2",
    "sobrenome": "family-name",
    "data de nascimento": "bday",
    "cidade": "address-level2",
    "telefone": "tel",
    "correo electrónico de contacto": "email",
    "nombre": "given-name",
    "prénom": "given-name",
    "apellido": "family-name",
    "nom de famille": "family-name",
    "fecha de nacimiento": "bday",
    "date de naissance": "bday",
    "correo electrónico": "email",
    "courriel": "email",
    "teléfono": "tel",
    "téléphone": "tel",
    "dirección": "address-line1",
    "adresse": "address-line1",
    "ciudad": "address-level2",
    "ville": "address-level2",
    "estado": "address-level1",
    "province": "address-level1",
    "código postal": "postal-code",
    "code postal": "postal-code",
    "país": "country",
    "pays": "country",
}
COMMON = {
    canonical(label): AUTOFILL[token]
    for label, token in [
        ("first name", "given-name"),
        ("last name", "family-name"),
        ("date of birth", "bday"),
        ("phone", "tel"),
        ("postal code", "postal-code"),
        ("email", "email"),
        ("street address", "address-line1"),
    ]
}


@lru_cache(maxsize=512)
def _label_path(label: str) -> str | None:
    for pattern, path in PATHS:
        if re.fullmatch(pattern, label):
            return path
    if label in TRANSLATIONS:
        return AUTOFILL[TRANSLATIONS[label]]
    return COMMON.get(canonical(label)) if label.isascii() else None


CONTACT_USE = re.compile(
    r" (on file|for ((text |appointment |visit |interview )?"
    r"(reminders|calls|summaries|confirmations|correspondence|receipts|notifications|updates)"
    r"|your policy documents))$"
)
ADDRESS = re.compile(
    r"(?:(?:home|mailing|residential|current) )?"
    r"(street(?: address)?|city|state|zip(?: code)?|postal code)"
    r"(?: (?:of residence|you live (?:on|in)|(?:at|for) your home(?: address)?))?"
)


def _normalized_label(raw: str) -> str:
    label = SELF.sub("", raw.rstrip("?"))
    label = re.sub(r" (of|by) the (patient|applicant|student|customer)$", "", label)
    label = re.sub(r" \((mm/dd/yyyy|yyyy-mm-dd)\)$", "", label)
    if ADDRESS.fullmatch(label):
        return ADDRESS.sub(r"\1", label)
    if re.fullmatch(r"(birth ?date|date of birth) (from the chart|used to verify your age)", label):
        return "date of birth"
    if re.fullmatch(r"street and (apartment|unit) number", label):
        return "street address"
    label = CONTACT_USE.sub("", label)
    if re.fullmatch(
        r"(personal |home |daytime |primary |best )?(telephone|phone|mobile)( number)?|callback number",
        label,
    ):
        return "phone"
    if re.fullmatch(r"(personal |primary )?e-?mail( address)?", label):
        return "email"
    return label


def _path(field: Field) -> str | None:
    raw = field.label.strip().rstrip(":").strip().casefold()
    label = _normalized_label(raw)
    if re.fullmatch(r"contact (phone|telephone|mobile)( number)?", label):
        sections = {
            "",
            "contact information",
            "contact details",
            "applicant",
            "personal information",
        }
        if field.hint or field.group or field.question or field.section.casefold() not in sections:
            return None
        label = "phone"
    tokens = field.autocomplete.lower().split()
    hint = AUTOFILL.get(tokens[-1]) if tokens else None
    path = "demographics.date_of_birth" if birth_part(field) else _label_path(label)
    if label == "full name" or (label == "name" and SELF.match(field.label)):
        path = "demographics.full_name"
    path = _insurance_path(field, raw, label) or path
    resolved = _reconcile_hint(tokens, hint, path, label)
    if field.phone_channel and resolved == "contact.phone":
        return "contact." + field.phone_channel + "_phone"
    return resolved


def _insurance_path(field: Field, raw: str, label: str) -> str | None:
    path = None
    if re.search(r"insurance|health plan|coverage", field.section, re.I):
        if raw in {"member id", "member number"} or label in {"member id", "member number"}:
            path = "insurance.member_id"
        if label in {"group number", "group id", "group"}:
            path = "insurance.group_number"
        if label in {"carrier", "payer"}:
            path = "insurance.primary.payer"
        if label == "id number on card":
            path = "insurance.member_id"
    return path


def _reconcile_hint(
    tokens: list[str], hint: str | None, path: str | None, label: str
) -> str | None:
    if hint and path and hint != path:
        return None
    if any(t in tokens for t in ("shipping", "billing", "work", "fax")):
        return None
    if path is None and hint:
        ambiguous = {
            "nom": "family-name",
            "naissance": "bday",
            "rue": "address-line1",
            "locality": "address-level2",
            "region": "address-level1",
            "région": "address-level1",
            "nation": "country",
        }
        return hint if ambiguous.get(label) in tokens else None
    return path


def identity_source(field: Field) -> str | None:
    if field.phone_channel:
        return "contact." + field.phone_channel + "_phone"
    path = _path(field)
    if (
        path
        and path.startswith(("contact.", "demographics."))
        and "#" not in path
        and path != "demographics.full_name"
    ):
        return path
    return None


def other_person(field: Field) -> bool:
    return field.separate or bool(OTHER.search(field.asked() + " " + field.hint))


def _value(record: Any, path: str) -> tuple[str, str] | None:
    """(value, evidence id) from the record's own fields, else from the one current fact with that key."""
    section, *rest = path.split(".")
    value = record.data.get(section) or {}
    for part in rest:
        value = value.get(part) if isinstance(value, dict) else None
    if isinstance(value, list):
        if path.endswith(".address.line") and len(value) != 1:
            return None
        value = (
            " ".join(map(str, value))
            if path.endswith("middle_names")
            else (str(value[0]) if value else None)
        )
    if isinstance(value, (str, int, float)) and not isinstance(value, bool) and str(value):
        return str(value), path
    parent, _, leaf = path.rpartition(".")
    facts = record.by_key.get(path, [])
    nested = record.by_key.get(parent, [])
    if len(facts) + len(nested) != 1:
        return None
    fact = (facts or nested)[0]
    value = fact.get("value")
    if nested:
        if not isinstance(value, dict) or value.get("uninsured"):
            return None
        value = value.get(leaf)
    if fact.get("status", "known") == "known" and type(value) in (str, int, float) and str(value):
        return str(value), fact.get("id", path)
    return None


def _full_name(field: Field, record: Any) -> dict[str, Any] | None:
    if field.type not in {"text", "textarea"}:
        return None
    names = ["demographics.given_name", "demographics.family_name"]
    if any(record.by_key.get(k) or not isinstance(record.base.get(k), str) for k in names):
        return None
    return {
        "decision": "fill",
        "value": " ".join(record.base[k] for k in names),
        "evidence_fact_ids": names,
        "reason": "from the record (given and family names)",
    }


def _read_path(record: Any, path: str) -> tuple[str, str] | None:
    found = _value(record, path)
    if found is None and path == "demographics.ssn":
        return _value(record, "demographics.synthetic_ssn")
    return found


def _project_fact(field: Field, record: Any, key: str) -> tuple[str, str] | None:
    facts = record.by_key.get(key, [])
    if len(facts) != 1 or not facts[0].get("id"):
        return None
    result = projection(field, key, facts[0].get("value"))
    return (result, facts[0]["id"]) if result else None


def _configured_answer(field: Field, record: Any, path: str | None) -> dict[str, Any] | None:
    if (
        normalized(field.label) == "current job title"
        and path == "social.occupation"
        and (record.by_key.get(path) or record.base.get(path))
    ):
        if record.by_key.get("work.title") or record.base.get("work.title"):
            return None
        return _plan_value(field, record, path, False)
    return mapped(field, record, path)


def answer_from_record(field: Field, record: Any) -> dict[str, Any] | None:
    """A fill-plan entry, as the model would write it, or None when code should not answer this field."""
    if field.type not in TYPES or field.occupied() or refuse_reason(field.label, field.section):
        return None
    if field.separate or field.incomplete_group or (field.component_group and field.edited):
        return None
    contact = contact_answer(field, record)
    if contact:
        return contact
    path = _path(field)
    measure = measurement(field)
    if measure or smoking_field(field):
        if field.autocomplete not in {"", "off"}:
            return None
        path = measure[0] if measure else "social.smoking_status"
    context = " ".join(
        part
        for part in (field.section, field.question, field.group, field.hint, field.label)
        if part
    )
    if field.type == "repeat":
        return None if OTHER.search(context) else mapped(field, record, path)
    if OTHER.search(context) or (
        ELSEWHERE.search(context) and (not path or path.startswith(("contact.", "demographics.")))
    ):
        return None
    if normalized(field.label) in record.rules:
        return _configured_answer(field, record, path)
    if path is None:
        return list_answer(field, record) if field.autocomplete in {"", "off"} else None
    return _plan_value(field, record, path, bool(measure) or smoking_field(field))


def _plan_value(field: Field, record: Any, path: str, project: bool) -> dict[str, Any] | None:
    if path == "demographics.full_name":
        return _full_name(field, record)
    path, _, part = path.partition("#")
    found = _project_fact(field, record, path) if project else _read_path(record, path)
    if found is None:
        return None
    value, evidence = found
    value = projection(field, path, value) or value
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
