"""FormMemory: answers a person has already given, kept per profile, so the next form asks only what is new.

    memory = FormMemory("memory.db")
    memory.remember("me", [{"label": "Date of birth", "context": "About you", "value": "1994-12-18",
                            "evidence": ["demographics.date_of_birth"]}], record=record)
    memory.recall("me", [{"label": "Birthdate", "context": "About you", "options": []}], record=record)

Recall never guesses. A hit needs a matching question, agreement on every word that changes who or when the question
is about, a value that fits the new field's options, and, when a record is given, citations that still say the same
thing. Anything short of that is a miss, with near matches listed as candidates for the caller to judge.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import evidence as ev
from .text import (
    canonical,
    discriminators,
    exact_key,
    fit_option,
    norm,
    overlap,
    refuse_reason,
    similar,
)

LEVELS = ("exact", "canonical", "fuzzy")
FUZZY = 0.9
CANDIDATE = 0.5

SCHEMA = """
CREATE TABLE IF NOT EXISTS answers (
    profile      TEXT NOT NULL,
    exact_key    TEXT NOT NULL,
    label_key    TEXT NOT NULL,
    label        TEXT NOT NULL,
    context      TEXT NOT NULL,
    decision     TEXT NOT NULL,   -- fill, or needs_user_input when the record was checked and has no answer
    value        TEXT,            -- JSON
    field_type   TEXT,
    evidence     TEXT NOT NULL,   -- JSON list of citations
    fingerprint  TEXT,            -- of the cited facts, or of the whole record for an abstention; NULL without a record
    source       TEXT NOT NULL,   -- user, model or import. A model answer never replaces a person's.
    times_used   INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL,
    last_used    TEXT,
    PRIMARY KEY (profile, exact_key)
);
CREATE INDEX IF NOT EXISTS answers_label ON answers (profile, label_key);
"""


def default_path() -> Path:
    if os.environ.get("FORM_MEMORY_DB"):
        return Path(os.environ["FORM_MEMORY_DB"])
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return base / "form-memory/memory.db"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _context(item: dict[str, Any]) -> str:
    if item.get("context"):
        return str(item["context"])
    return " / ".join(str(item[k]) for k in ("section", "question", "group") if item.get(k))


def _label(item: dict[str, Any]) -> str:
    return str(item.get("label") or item.get("question") or "")


class FormMemory:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else default_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fresh = not self.path.exists()
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        if fresh:
            os.chmod(self.path, 0o600)  # it holds personal answers

    def close(self) -> None:
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def remember(
        self,
        profile: str,
        answers: list[dict],
        *,
        record: dict | None = None,
        source: str = "model",
    ) -> dict:
        """Store answers. Each is {label, context|section|question, value, evidence?, decision?, type?, source?}."""
        stored, skipped = 0, []
        for item in answers:
            label, context = _label(item), _context(item)
            decision = item.get("decision") or "fill"
            value = item.get("value")
            refs = [str(r) for r in (item.get("evidence") or item.get("evidence_fact_ids") or [])]
            why = refuse_reason(label, context)
            if not norm(label):
                why = why or "no label"
            elif decision not in ("fill", "needs_user_input"):
                why = why or f"decision {decision!r} is re-checked every time, so it is not stored"
            elif decision == "fill" and value in (None, "", []):
                why = why or "empty value"
            elif decision == "needs_user_input" and record is None:
                why = why or "an abstention can only be stored against the record it was checked on"
            elif record is not None and decision == "fill":
                why = why or ev.current(record, refs)
            if why:
                skipped.append({"label": label, "reason": why})
                continue
            who = item.get("source") or source
            key = exact_key(label, context)
            old = self.db.execute(
                "SELECT source, value FROM answers WHERE profile=? AND exact_key=?", (profile, key)
            ).fetchone()
            if old and old["source"] == "user" and who != "user":
                if old["value"] != json.dumps(value):
                    skipped.append({"label": label, "reason": "kept the person's own answer"})
                continue
            if record is None:
                stamp = None
            elif decision == "needs_user_input":
                stamp = ev.record_fingerprint(record)
            else:
                stamp = ev.fingerprint(record, refs)
            self.db.execute(
                """INSERT INTO answers (profile, exact_key, label_key, label, context, decision, value, field_type, evidence,
                                        fingerprint, source, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(profile, exact_key) DO UPDATE SET
                     label_key=excluded.label_key, label=excluded.label, context=excluded.context, decision=excluded.decision,
                     value=excluded.value, field_type=excluded.field_type, evidence=excluded.evidence,
                     fingerprint=excluded.fingerprint, source=excluded.source""",
                (
                    profile,
                    key,
                    canonical(label),
                    label,
                    context,
                    decision,
                    json.dumps(value),
                    item.get("type") or "",
                    json.dumps(refs),
                    stamp,
                    who,
                    _now(),
                ),
            )
            stored += 1
        self.db.commit()
        return {"stored": stored, "skipped": skipped}

    def forget(self, profile: str, label: str | None = None, context: str = "") -> int:
        """Forget one answer, or every answer for the profile when no label is given."""
        if label is None:
            cur = self.db.execute("DELETE FROM answers WHERE profile=?", (profile,))
        else:
            cur = self.db.execute(
                "DELETE FROM answers WHERE profile=? AND exact_key=?",
                (profile, exact_key(label, context)),
            )
        self.db.commit()
        return cur.rowcount

    def recall(
        self,
        profile: str,
        fields: list[dict[str, Any]],
        *,
        record: dict[str, Any] | None = None,
        level: str = "canonical",
        suggest: bool = True,
    ) -> list[dict[str, Any]]:
        """Use indexed lookups for exact and canonical matches. Rank suggestions only on demand."""
        allowed = LEVELS[: LEVELS.index(level) + 1]
        pool: list[dict[str, Any]] | None = None
        out: list[dict[str, Any]] = []
        for item in fields:
            label, context = _label(item), _context(item)
            options = item.get("options") or []
            rows = [
                dict(r)
                for r in self.db.execute(
                    "SELECT * FROM answers WHERE profile=? AND exact_key=?",
                    (profile, exact_key(label, context)),
                )
            ]
            if not rows and "canonical" in allowed:
                rows = [
                    dict(r)
                    for r in self.db.execute(
                        "SELECT * FROM answers WHERE profile=? AND label_key=?",
                        (profile, canonical(label)),
                    )
                ]
            result = self._one(rows, label, context, options, record, allowed)
            if (
                result["status"] == "miss"
                and "reason" not in result
                and (suggest or level == "fuzzy")
            ):
                if pool is None:
                    pool = [
                        dict(r)
                        for r in self.db.execute(
                            "SELECT * FROM answers WHERE profile=?", (profile,)
                        )
                    ]
                result = self._one(pool, label, context, options, record, allowed)
            out.append(result)
        self.db.commit()
        return out

    def _one(
        self,
        rows: list[dict[str, Any]],
        label: str,
        context: str,
        options: list[str],
        record: dict[str, Any] | None,
        allowed: tuple[str, ...],
    ) -> dict[str, Any]:
        result = {"label": label, "status": "miss"}
        if refuse_reason(label, context):
            return {**result, "reason": refuse_reason(label, context)}
        key, lkey, marks = (
            exact_key(label, context),
            canonical(label),
            discriminators(label, context),
        )
        found, level = None, ""
        exact = [r for r in rows if r["exact_key"] == key]
        if exact:
            found, level = exact, "exact"
        elif "canonical" in allowed and lkey:
            same = [
                r
                for r in rows
                if r["label_key"] == lkey and discriminators(r["label"], r["context"]) == marks
            ]
            if same:
                found, level = same, "canonical"
        if not found and "fuzzy" in allowed and lkey:
            near = [
                r
                for r in rows
                if similar(r["label_key"], lkey) >= FUZZY
                and discriminators(r["label"], r["context"]) == marks
            ]
            if near:
                found, level = near, "fuzzy"
        if found:
            values = {(r["decision"], r["value"]) for r in found}
            if len(values) > 1:
                return {
                    **result,
                    "reason": "remembered answers to this question disagree",
                    "candidates": [self._show(r) for r in found[:3]],
                }
            row = max(
                found, key=lambda r: (r["source"] == "user", r["last_used"] or r["created_at"])
            )
            return self._serve(row, level, options, record, result)
        scored = sorted(
            ((overlap(r["label_key"], lkey), r) for r in rows), key=lambda x: x[0], reverse=True
        )
        candidates = [self._show(r) for score, r in scored[:3] if score >= CANDIDATE]
        return {**result, **({"candidates": candidates} if candidates else {})}

    def _serve(
        self, row: dict, level: str, options: list, record: dict | None, result: dict
    ) -> dict:
        refs = json.loads(row["evidence"])
        shown = self._show(row)
        if record is not None and row["fingerprint"] is not None:
            if row["decision"] == "needs_user_input":
                if ev.record_fingerprint(record) != row["fingerprint"]:
                    return {
                        **result,
                        "status": "stale",
                        "reason": "the record changed since this was checked",
                        "candidates": [shown],
                    }
            else:
                why = ev.current(record, refs) or (
                    None
                    if ev.fingerprint(record, refs) == row["fingerprint"]
                    else "a cited fact changed"
                )
                if why:
                    return {**result, "status": "stale", "reason": why, "candidates": [shown]}
        elif row["decision"] == "needs_user_input":
            return {
                **result,
                "reason": "an abstention needs the record to confirm it",
                "candidates": [shown],
            }
        value = json.loads(row["value"])
        if row["decision"] == "fill" and options:
            value = fit_option(value, options)
            if value is None:
                return {
                    **result,
                    "reason": "the remembered value is not one of this field's options",
                    "candidates": [shown],
                }
        self.db.execute(
            "UPDATE answers SET times_used = times_used + 1, last_used = ? WHERE profile=? AND exact_key=?",
            (_now(), row["profile"], row["exact_key"]),
        )
        checked = record is not None and row["fingerprint"] is not None
        return {
            **result,
            "status": "hit",
            "match": level,
            "decision": row["decision"],
            "value": value,
            "evidence": refs,
            "source": row["source"],
            "checked_against_record": checked,
            "remembered_as": row["label"],
        }

    @staticmethod
    def _show(row: dict) -> dict:
        return {
            "label": row["label"],
            "context": row["context"],
            "decision": row["decision"],
            "value": json.loads(row["value"]),
            "evidence": json.loads(row["evidence"]),
            "source": row["source"],
        }

    def entries(self, profile: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM answers WHERE profile=? ORDER BY times_used DESC, created_at", (profile,)
        )
        return [
            {
                **self._show(dict(r)),
                "times_used": r["times_used"],
                "created_at": r["created_at"],
                "last_used": r["last_used"],
            }
            for r in rows
        ]

    def profiles(self) -> dict[str, int]:
        return {
            r[0]: r[1]
            for r in self.db.execute(
                "SELECT profile, COUNT(*) FROM answers GROUP BY profile ORDER BY profile"
            )
        }
