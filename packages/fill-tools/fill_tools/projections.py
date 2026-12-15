"""Field-specific projections of a single citation, shared by planning and validation."""

from __future__ import annotations

import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from .inspect_form import Field

BIRTH = re.compile(r"\b(date of birth|birth ?date|birthday|dob|when were you born)\b", re.I)
PARTS = {"month", "day", "year"}
MEASURES = {
    "vitals.height": ("value", {"cm", "centimeter", "centimeters"}),
    "vitals.weight": ("value", {"kg", "kilogram", "kilograms"}),
    "vitals.bmi": ("value", {"kg/m2", "kg/m²"}),
    "vitals.heart_rate": ("value", {"/min", "bpm", "beats/min"}),
    "vitals.blood_pressure": ("", {"mm[hg]", "mmhg"}),
}
UNITS = (
    (r"(height|stature) (cm|centimeters?)", "height", "cm"),
    (r"(height|stature) (ft|feet)", "height", "ft"),
    (r"(height|stature) (inches|in)", "height", "in"),
    (r"(weight|mass) (kg|kilograms?)", "weight", "kg"),
    (r"(weight|mass) (lbs?|pounds?)", "weight", "lb"),
    (r"(body mass index|bmi)( kg/m[²2])?", "bmi", "bmi"),
    (r"(heart rate|pulse)( bpm| beats per minute)?", "heart_rate", "bpm"),
    (
        r"((bp|blood pressure) )?systolic( bp| pressure| blood pressure)?"
        r"|top blood pressure number",
        "blood_pressure",
        "systolic",
    ),
    (
        r"((bp|blood pressure) )?diastolic( bp| pressure| blood pressure)?"
        r"|bottom blood pressure number",
        "blood_pressure",
        "diastolic",
    ),
)


def birth_part(field: Field) -> bool:
    return (
        field.type == "select"
        and field.label.casefold() in PARTS
        and bool(BIRTH.search(field.group or field.section))
    )


def _date_option(field: Field, value: str) -> str | None:
    try:
        dob = date.fromisoformat(value)
    except ValueError:
        return None
    part = field.label.casefold()
    number = getattr(dob, part)
    options = {str(number), f"{number:02d}"}
    if part == "month":
        options.update((dob.strftime("%B").casefold(), dob.strftime("%b").casefold()))
    choices = [o for o in field.options if o.strip().casefold() in options]
    return choices[0] if len(choices) == 1 else None


@lru_cache(maxsize=256)
def _unit(label: str) -> tuple[str, str] | None:
    label = re.sub(r"[:(),]|\bin (?=\w)", " ", label.casefold())
    label = " ".join(label.split()).removeprefix("your ").removesuffix(" mmhg")
    for pattern, kind, target in UNITS:
        if re.fullmatch(pattern, label):
            return "vitals." + kind, target
    return None


def measurement(field: Field) -> tuple[str, str] | None:
    if field.type not in {"text", "number"}:
        return None
    unit = _unit(field.label)
    if unit == ("vitals.height", "in") and not field.paired:
        return "vitals.height", "total_inches"
    return unit


def _component(field: Field) -> str | None:
    if birth_part(field):
        return field.label.casefold()
    if (
        field.type in {"text", "number"}
        and (unit := _unit(field.label))
        and unit[1] in {"ft", "in"}
    ):
        return unit[1]
    return None


def mark_components(fields: list[Field]) -> None:
    groups: dict[tuple[str, str, str], list[tuple[Field, str]]] = {}
    for field in fields:
        if part := _component(field):
            kind = "date" if part in PARTS else "height"
            key = (field.scope, field.section, kind)
            groups.setdefault(key, []).append((field, part))
    for group in groups.values():
        parts = {p for _, p in group}
        complete = len(group) == len(parts) and parts in (PARTS, {"ft", "in"})
        for field, part in group:
            field.paired = complete
            field.component_group = tuple(item.key for item, _ in group) if complete else ()
            field.incomplete_group = not complete and (part != "in" or len(group) > 1)


def _whole(value: Decimal) -> int:
    return int(value.to_integral_value(rounding=ROUND_HALF_UP))


def _measure_value(key: str, target: str, obj: dict[str, Any]) -> str | None:
    component, units = MEASURES[key]
    if str(obj.get("unit", "")).casefold() not in units:
        return None
    raw = str(obj.get(component or target, ""))
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw):
        return None
    if target == "total_inches":
        return str(_whole(Decimal(raw) / Decimal("2.54")))
    if target in {"ft", "in"}:
        feet, inches = divmod(_whole(Decimal(raw) / Decimal("2.54")), 12)
        return str(feet if target == "ft" else inches)
    if target == "lb":
        return str(_whole(Decimal(raw) / Decimal("0.45359237")))
    return raw


SMOKING = (
    {"never", "never smoked", "never smoker", "never smoked tobacco", "have never smoked"},
    {"former", "former smoker", "ex-smoker", "quit smoking", "used to smoke"},
    {"current", "current smoker", "currently smokes", "smoke now"},
)


def smoking_field(field: Field) -> bool:
    return bool(field.options) and field.label.casefold().strip(" :?") in {
        "smoking",
        "smoking status",
        "smoking history",
        "have you smoked",
    }


def _smoking_option(field: Field, value: Any) -> str | None:
    if isinstance(value, dict):
        value = cast(dict[str, Any], value).get("value")
    source = str(value).casefold().removesuffix(" (finding)").strip()
    aliases = next((terms for terms in SMOKING if source in terms), set[str]())
    choices = [o for o in field.options if o.strip().casefold() in aliases]
    return choices[0] if len(choices) == 1 else None


def projection(field: Field, key: str, value: Any) -> str | None:
    if key == "social.smoking_status" and smoking_field(field):
        return _smoking_option(field, value)
    if key == "demographics.date_of_birth" and birth_part(field):
        return _date_option(field, str(value))
    if key in MEASURES and isinstance(value, dict):
        unit = measurement(field)
        if unit and unit[0] == key:
            return _measure_value(key, unit[1], cast(dict[str, Any], value))
    return None
