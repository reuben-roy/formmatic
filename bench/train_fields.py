"""Train on Mozilla's training partition and score the exported local model."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from html.parser import HTMLParser
from importlib import import_module
from pathlib import Path
from typing import Any

from fill_tools.recognition import CONTACT, Classifier, features, load


class Element(HTMLParser):
    text = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if not self.text:
            self.text = features(tag, {k: v for k, v in attrs if v})


def train(rows: list[tuple[str, str]], path: Path) -> None:
    vectorizer = import_module("sklearn.feature_extraction.text").TfidfVectorizer(
        analyzer="char_wb", ngram_range=(2, 5), min_df=2, sublinear_tf=True
    )
    model = import_module("sklearn.linear_model").LogisticRegression(
        alpha=0.2, max_iter=600, class_weight="balanced", random_state=324
    )
    texts, labels = zip(*rows, strict=True)
    model.fit(vectorizer.fit_transform(texts), labels)
    weights = {
        token: [float(vectorizer.idf_[i]), *model.coef_[:, i].tolist()]
        for token, i in vectorizer.vocabulary_.items()
    }
    path.write_text(
        json.dumps(
            {
                "classes": model.classes_.tolist(),
                "intercept": model.intercept_.tolist(),
                "weights": weights,
            },
            separators=(",", ":"),
        )
    )


def evaluate(model: Classifier, rows: list[tuple[str, str]]) -> dict[str, Any]:
    total: Counter[str] = Counter()
    correct: Counter[str] = Counter()
    unexpected = 0
    for text, label in rows:
        p = model.predict(text)
        total[label] += 1
        if p.category == label:
            correct[label] += 1
        elif p.category in CONTACT:
            unexpected += 1
    return {
        "total": len(rows),
        "correct": sum(correct.values()),
        "contact": sum(total[k] for k in CONTACT),
        "contact_correct": sum(correct[k] for k in CONTACT),
        "false_contact": unexpected,
        "by_label": {k: [correct[k], n] for k, n in sorted(total.items())},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    splits: dict[str, list[tuple[str, str]]] = {}
    for line in args.dataset.read_text().splitlines():
        row = json.loads(line)
        element = Element()
        element.feed(row["html_cleaned"])
        splits.setdefault(row["ml_dataset"], []).append((element.text, row["label"]))
    train(splits["training"], args.output)
    model = load(str(args.output))
    prior = {text for name in ("training", "validation") for text, _ in splits[name]}
    splits["novel"] = [r for r in splits["testing"] if r[0] not in prior]
    print(
        json.dumps(
            {k: evaluate(model, splits[k]) for k in ("validation", "testing", "novel")}, indent=2
        )
    )


if __name__ == "__main__":
    main()
