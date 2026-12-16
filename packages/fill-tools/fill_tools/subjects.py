from __future__ import annotations

import re
from collections import defaultdict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .inspect_form import Field

SELF_SECTION = re.compile(
    r"(?:primary )?(?:applicant|patient|self|your|personal|your own|my)(?:'s)?"
    r"(?: (?:personal |contact |identity )?(?:information|details|profile|data))?"
    r"|about (?:me|you)|you|yourself|solicitante|demandeur",
    re.I,
)
SEPARATE = re.compile(
    r"\b(?:roommate|housemate|witness|referee|recipient|companion|guest|passenger|"
    r"nominee|delegate|cosigner|sponsor|recommender|invitee|proxy|representative|"
    r"destinatario|testigo|témoin|destinataire|mitbewohner|empfänger|zeuge|"
    r"(?:additional|other|alternate|another|second|third|secondary|backup) "
    r"(?:\w+ )?(?:driver|travell?er|person|contact|member|resident|occupant|attendee"
    r"|applicant|guest)"
    r"|(?:person|participant|travell?er|driver|occupant|attendee|member|applicant)(?:\s*#?\s*\d+|\s+[a-z]))\b",
    re.I,
)
PARTS = (
    r"(?:first|last|given|family|full|legal|middle|preferred) name|name|surname|forename"
    r"|prénom|nom|nombre|apellido|vorname|nachname|cognome|sobrenome",
    r"e-?mail(?: address)?|correo electrónico|courriel|e-mail-adresse|indirizzo email",
    r"(?:cell|mobile|phone|telephone|tel)(?: phone)?(?: number)?|teléfono|téléphone",
    r"birth ?date|date of birth|dob|birthday",
    r"street address|address(?: line [12])?|city|postal code|zip(?: code)?",
)
IDENTITY = tuple(re.compile(pattern, re.I) for pattern in PARTS)


def _category(field: Field) -> int | None:
    label = field.label.strip(" *:?")
    return next((i for i, pattern in enumerate(IDENTITY) if pattern.fullmatch(label)), None)


def _section(field: Field) -> str:
    return field.section.strip(" :").casefold()


def _applicant(section: str) -> bool:
    parts = section.split(" / ")
    while len(parts) > 1 and parts[-1] in {
        "contact",
        "contact details",
        "identity",
        "details",
        "address",
        "information",
    }:
        parts.pop()
    return bool(SELF_SECTION.fullmatch(parts[-1]))


def _channel(field: Field) -> str:
    match = re.fullmatch(
        r"(home|cell|mobile|work)(?: phone| telephone)?(?: number)?", field.label.strip(" :*"), re.I
    )
    if not match or field.label.casefold() in {"home", "work"}:
        return ""
    choice = match[1].casefold()
    return "mobile" if choice == "cell" else choice


def mark_subjects(fields: list[Field]) -> None:
    channels = {c for f in fields if (c := _channel(f))}
    for field in fields:
        channel = _channel(field)
        if channel and (channel != "mobile" or len(channels) > 1):
            field.phone_channel = channel
    groups: dict[str, set[int]] = defaultdict(set)
    for field in fields:
        kind = _category(field)
        if kind is not None:
            groups[_section(field)].add(kind)
    repeated: set[str] = set()
    for group, kinds in groups.items():
        if not group or _applicant(group):
            continue
        if any(
            other != group and (len(kinds & values) >= 2 or (kinds & values and _applicant(other)))
            for other, values in groups.items()
        ):
            repeated.add(group)
    for field in fields:
        field.separate = (
            bool(SEPARATE.search(field.asked() + " " + field.hint)) or _section(field) in repeated
        )
