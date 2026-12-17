"""Check the first-call target on the frozen 520-pair corpus, including each form family."""

import json
import sys
from pathlib import Path
from typing import Any

FLOOR = Path(__file__).with_name("coverage_floor.json")
PAIRS = 520
ANSWERABLE = 7892
TEMPLATES = 20
METRICS = (
    "calls",
    "answerable",
    "answerable_correct",
    "wrong",
    "unsafe",
    "fabricated",
    "full_form",
)
Scores = dict[str, tuple[int, ...]]


def verify(path: Path) -> Scores:
    report: dict[str, Any] = json.loads(path.read_text())["first_call"]
    forms: dict[str, dict[str, int]] = report["forms"]
    total: dict[str, int] = report["total"]
    if (
        len(forms) != TEMPLATES
        or sorted(f["calls"] for f in forms.values()) != [10] * 4 + [30] * 16
    ):
        raise ValueError("Expected four development and sixteen evaluation templates")
    if total["calls"] != PAIRS or total["answerable"] != ANSWERABLE:
        raise ValueError("The comparison requires the same 520 pairs and 7,892 answerable fields")
    for metric in METRICS:
        if sum(f[metric] for f in forms.values()) != total.get(metric, 0):
            raise ValueError(f"Inconsistent total for {metric}")
    limits: dict[str, dict[str, int]] = json.loads(FLOOR.read_text())
    if forms.keys() != limits.keys():
        raise ValueError("Expected the original twenty form families")
    for name, scores in forms.items():
        floor = limits[name]
        for key in ("calls", "answerable"):
            if scores[key] != floor[key]:
                raise ValueError(f"Changed {key} sample size for {name}")
        for key in ("answerable_correct", "full_form"):
            if scores[key] < floor[key]:
                raise ValueError(f"Regression on {name} {key}: {scores[key]} < {floor[key]}")
        if any(scores[k] != 0 for k in ("wrong", "unsafe", "fabricated")):
            raise ValueError(f"Rejected incorrect or unsupported writes on {name}")
        if not 0 <= scores["answerable_correct"] <= scores["answerable"]:
            raise ValueError(f"Invalid correct count on {name}")
    correct = total["answerable_correct"]
    print(
        f"{path.name}  {correct}/{ANSWERABLE} ({correct / ANSWERABLE:.2%})  "
        f"{total['tokens']:,} tokens"
    )
    return {name: tuple(row[k] for k in METRICS) for name, row in forms.items()}


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit(
            "Pass JSON output from tests/measure.py or bench/efficiency.py --patients 30"
        )
    first, *others = [verify(Path(path)) for path in sys.argv[1:]]
    if any(scores != first for scores in others):
        raise ValueError("Per-template outcomes differ across runs")


if __name__ == "__main__":
    main()
