"""Local field-purpose predictions from control metadata, independent of record access."""

from __future__ import annotations

import json
import math
import os
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

ATTRIBUTES = (
    "aria-label",
    "aria-labelledby",
    "autocomplete",
    "class",
    "data-label",
    "id",
    "inputmode",
    "maxlength",
    "name",
    "placeholder",
    "title",
    "type",
)
CONTACT = {
    "Email": "email",
    "Phone": "tel",
    "First Name": "given-name",
    "Last Name": "family-name",
    "Zip Code": "postal-code",
}


def features(tag: str, attrs: dict[str, str]) -> str:
    parts = [tag]
    for name in ATTRIBUTES:
        if value := attrs.get(name):
            parts.append(name + " " + re.sub("[0-9]+", " ", value[:160].lower()))
    return " ".join(parts)


def _ngrams(text: str) -> Counter[str]:
    counts: Counter[str] = Counter()
    for word in text.split():
        padded = " " + word + " "
        for size in range(2, min(5, len(padded)) + 1):
            counts.update(padded[i : i + size] for i in range(len(padded) - size + 1))
    return counts


@dataclass(frozen=True)
class Prediction:
    category: str
    confidence: float
    sensitive_match: bool = False

    @property
    def sensitive(self) -> bool:
        return (
            self.sensitive_match
            or self.category.startswith("CC ")
            or self.category.endswith("Password")
        )


@dataclass
class Classifier:
    classes: list[str]
    intercept: list[float]
    weights: dict[str, list[float]]

    def predict(self, text: str) -> Prediction:
        scores = [0.0] * len(self.classes)
        norm = 0.0
        for token, count in _ngrams(text).items():
            row = self.weights.get(token)
            if not row:
                continue
            value = row[0] * (1 + math.log(count))
            norm += value * value
            for i, weight in enumerate(row[1:]):
                scores[i] += value * weight
        length = math.sqrt(norm) or 1
        logits = [a / length + b for a, b in zip(scores, self.intercept, strict=True)]
        best = max(logits)
        probability = 1 / sum(math.exp(x - best) for x in logits)
        category = self.classes[logits.index(best)]
        if category in CONTACT and text.split(" ", 1)[0] not in {"input", "select", "textarea"}:
            return Prediction("Other", 0.0)
        if category not in CONTACT and probability < 0.8 and text.startswith("input "):
            names = {
                _identifier(k) for k in re.findall(r"\b(?:id|name|autocomplete) ([\w-]+)", text)
            }
            names.discard("")
            if len(names) == 1:
                return Prediction(names.pop(), 0.0, Prediction(category, probability).sensitive)
        return Prediction(category, probability)


@lru_cache(maxsize=1)
def load(path: str) -> Classifier:
    return Classifier(**json.loads(Path(path).read_text()))


def configured() -> Classifier | None:
    path = os.getenv("FORMMATIC_FIELD_MODEL")
    return load(path) if path else None


IDENTIFIERS = {
    "email": "Email",
    "emailaddress": "Email",
    "firstname": "First Name",
    "givenname": "First Name",
    "lastname": "Last Name",
    "familyname": "Last Name",
    "zip": "Zip Code",
    "zipcode": "Zip Code",
    "postalcode": "Zip Code",
    "phone": "Phone",
    "phonenumber": "Phone",
    "tel": "Phone",
    "mobile": "Phone",
}


def _identifier(value: str) -> str:
    return IDENTIFIERS.get(re.sub("[-_ ]", "", value.casefold()), "")


def confirmed(attrs: dict[str, str], guess: Prediction) -> str:
    kind = CONTACT.get(guess.category)
    if not kind or guess.confidence < 0.9:
        return ""
    identifiers = [attrs[k] for k in ("id", "name") if attrs.get(k)]
    if not identifiers or any(_identifier(v) != guess.category for v in identifiers):
        return ""
    if any(
        token not in {"input", "form-control", "text", "field", "required"}
        and _identifier(token) != guess.category
        for token in attrs.get("class", "").split()
    ):
        return ""
    if attrs.get("data-label") or attrs.get("aria-labelledby"):
        return ""
    if attrs.get("autocomplete") != kind or attrs.get("type", "text") not in ("text", kind):
        return ""
    return guess.category
