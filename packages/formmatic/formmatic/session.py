"""Filling one form across several calls: code does what it can, the calling agent answers the rest.

`read` inspects the page, fills every field the record answers directly or the memory remembers, steps through Next
when a step is complete, and stops at the first fields that need judgement. It returns those as short questions with
only the record lines they need. `answer` takes the agent's answers, checks each against the record, applies the ones
that pass in page order, reads them back, remembers them, and continues as `read` does. When nothing is left the
result is the final report. Nothing here can press Submit.

State is kept in a small file per form, so a CLI call and an MCP call can continue the same form.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from fill_tools.apply_form import (
    apply_batch,
    apply_field,
    click_next,
    needs_observation,
    same,
    unchanged,
    wait_for_reveal,
)
from fill_tools.direct import answer_from_record, other_person
from fill_tools.inspect_form import Field, FormSchema, inspect_form
from fill_tools.record import Record
from fill_tools.related import related_field
from fill_tools.validate import validate, validate_external
from form_memory.text import refuse_reason
from playwright.sync_api import Page

from . import record as record_file
from .config import Config
from .documents import public_uploads

ANSWER_SHAPE = (
    '[{"id": "q1", "decision": "fill", "value": "...", "evidence": ["P0003"]}, '
    '{"id": "q2", "decision": "needs_user_input", "reason": "the record has no answer"}]'
)


def _request(field: Field) -> dict[str, Any]:
    label = field.label or field.question
    context = " / ".join(
        p for p in (field.section, field.question, field.group) if p and p != label
    )
    return {
        "label": label,
        "context": context,
        "options": field.options,
        "type": field.type,
    }


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")


def _fact_key(field: Field) -> str:
    """A clean record key for a field: a common alias when the label is one, else `section.label`."""
    label = _slug(field.label or field.question)
    if label in record_file.ALIASES:
        return label
    section = _slug(field.section)
    return f"{section}.{label}" if section and section != label else label


Data = dict[str, Any]
Action = tuple[Field, Data, str]


class Session:
    def __init__(self, config: Config, page: Page, memory: Any = None, *, compact: bool = False):
        self.compact = compact
        self.config, self.page, self.memory = config, page, memory
        self.record = Record(record_file.load(config.record))
        self.path = self._session_path()
        self.state = self._load()

    def _session_path(self) -> Path:
        document = self.page.evaluate("""() => {
          window.__formmatic = true;
          return window.__ffDocument ||= Array.from(crypto.getRandomValues(new Uint32Array(4)));
        }""")
        scope = json.dumps([self.config.profile, str(self.config.record), self.page.url, document])
        key = hashlib.sha256(scope.encode()).hexdigest()[:32]
        return self.config.sessions / f"{key}.json"

    # -- state ------------------------------------------------------------------------------------------------------

    def _load(self) -> Data:
        fresh = {
            "url": self.page.url,
            "started": time.time(),
            "done": {},
            "labels": {},
            "pending": {},
            "next_id": 1,
            "answers": [],
            "needs_review": [],
            "blocked": [],
            "errors": [],
            "by": {"record": 0, "memory": 0, "agent": 0, "user": 0},
            "questions_asked": 0,
            "steps": 0,
            "verified_steps": [],
        }
        if self.path.exists():
            return json.loads(self.path.read_text())
        return fresh

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with NamedTemporaryFile(dir=self.path.parent, mode="w", delete=False) as out:
            json.dump(self.state, out, default=str)
        Path(out.name).replace(self.path)

    def reset(self) -> None:
        self.path.unlink(missing_ok=True)
        self.page.evaluate("() => { window.__ffEdits = new WeakMap(); }")
        self.state = self._load()

    # -- the loop ---------------------------------------------------------------------------------------------------

    def _capture_user_answers(self, schema: FormSchema) -> None:
        """Keep what the person typed into a field that was left for them: save it to their record and memory.

        Only fields held as needs_user_input, or needs_review with no value of ours, are looked at, so nothing formmatic
        wrote itself is ever mistaken for the person's own answer. Fields memory refuses to store (signatures, secrets,
        per-occasion answers) are not saved to the record; the person/agent may still enter them for this form.
        """
        taken = False
        for field in schema.fields:
            held = self.state["done"].get(field.key)
            if (
                not held
                or not field.edited
                or other_person(field)
                or held.get("preserved")
                or held.get("decision") not in ("needs_user_input", "needs_review")
                or held.get("value") not in (None, "", [])
            ):
                continue
            value = field.value.strip() if isinstance(field.value, str) else field.value
            if field.type == "repeat" or value in (None, "", [], False):
                continue
            label = self.state["labels"].get(field.key) or field.label or field.question
            context = " / ".join(p for p in (field.section, field.question, field.group) if p)
            if refuse_reason(label, context):
                continue
            try:
                saved = record_file.set_fact(self.config.record, _fact_key(field), value)
            except (OSError, ValueError):
                continue
            self.record = Record(record_file.load(self.config.record))
            request = _request(field)
            if self.memory is not None:
                self.memory.remember(
                    self.config.profile,
                    [{**request, "value": value, "evidence": [saved["cite"]]}],
                    record=self.record.data,
                    source="user",
                )
            self.state["done"][field.key] = {
                "decision": "fill",
                "value": value,
                "evidence": [saved["cite"]],
                "source": "user",
                "request": request,
            }
            self.state["needs_review"] = [
                r for r in self.state["needs_review"] if r.get("label") != label
            ]
            self.state["answers"].append(
                {
                    "label": label,
                    "value": value,
                    "evidence_fact_ids": [saved["cite"]],
                    "source": "user",
                }
            )
            self.state["by"]["user"] = self.state["by"].get("user", 0) + 1
            taken = True
        if taken:
            self._save()

    def read(self) -> Data:
        self.state["by"].setdefault("user", 0)
        for _ in range(30):
            schema = inspect_form(self.page)
            self._capture_user_answers(schema)
            fields = {f.key: f for f in schema.fields}
            pending = [k for k in self.state["pending"] if k in fields]
            new = [
                f
                for f in schema.fields
                if f.key not in self.state["done"] and f.key not in self.state["pending"]
            ]
            self.state["blocked"] = schema.unresolved()
            self.uploads = public_uploads(schema, self.path.name)
            if not new and not pending:
                if not schema.has_next or self.state["blocked"]:
                    return self._finish(schema)
                if self.state["errors"] or self._unconfirmed(schema):
                    self.state["errors"].append("Stopped before Next because a value changed")
                    return self._finish(schema)
                after = click_next(self.page, schema)
                self.state["steps"] += 1
                self.path = self._session_path()
                if (
                    after.alert
                    or (not after.fields and not after.uploads)
                    or {f.key for f in after.fields} == set(fields)
                ):
                    self.state["errors"].append(after.alert or "Next did not advance")
                    return self._finish(after)
                self.state.setdefault("verified_steps", []).extend(fields)
                continue
            if not new:
                return self._questions(fields)
            observe = not pending and needs_observation(self.page, schema)
            wrote = self._settle(new)
            if wrote and not self.state["pending"] and observe:
                wait_for_reveal(self.page)
            if not wrote and any(
                f.key not in self.state["done"] and f.key not in self.state["pending"] for f in new
            ):
                continue
            if not wrote and self.state["pending"]:
                return self._questions(fields)
        self.state["errors"].append("stopped after 30 rounds")
        return self._finish(inspect_form(self.page))

    def _settle(self, new: list[Field]) -> bool:
        hits: dict[str, tuple[Data, str]] = {}
        rest: list[Field] = []
        for field in new:
            self.state["labels"][field.key] = field.label or field.question
            if field.occupied():
                self._preserve(field)
                continue
            answer = answer_from_record(field, self.record)
            checked = validate(field, answer, self.record) if answer else None
            if checked and checked["decision"] == "fill":
                hits[field.key] = checked, "record"
            else:
                rest.append(field)
        if self.memory is not None and rest:
            for field, hit in zip(
                rest,
                self.memory.recall(
                    self.config.profile,
                    [_request(f) for f in rest],
                    record=self.record.data,
                    suggest=False,
                ),
                strict=True,
            ):
                if hit["status"] == "hit":
                    answer = {
                        "decision": hit["decision"],
                        "value": hit["value"],
                        "evidence_fact_ids": hit["evidence"],
                        "reason": f"remembered ({hit['match']} match)",
                    }
                    hits[field.key] = validate_external(field, answer, self.record), "memory"
        for field in new:
            if field.component_group and not all(
                key in hits and hits[key][0]["decision"] == "fill" for key in field.component_group
            ):
                hits.pop(field.key, None)
        plan: list[Action] = []
        for field in new:
            if field.key in hits:
                checked, source = hits[field.key]
                plan.append((field, checked, source))
            elif field.key not in self.state["done"]:
                self.state["pending"][field.key] = f"q{self.state['next_id']}"
                self.state["next_id"] += 1
        return bool(self._execute(plan))

    def _preserve(self, field: Field) -> None:
        self.state["done"][field.key] = {"decision": "preserved", "preserved": True}
        self.state["needs_review"].append(
            {
                "label": field.label,
                "decision": "needs_review",
                "reason": "Existing value left unchanged",
            }
        )

    def _still_current(self, remaining: list[Action]) -> bool:
        if unchanged(self.page, [f for f, _, _ in remaining]):
            return True
        current = {f.key: f for f in inspect_form(self.page).fields}
        return all(
            field.key in current and current[field.key] == field for field, _, _ in remaining
        )

    def _execute(self, plan: list[Action]) -> list[str]:
        applied: list[str] = []
        i = 0
        while i < len(plan):
            field, checked, source = plan[i]
            end = i
            while end < len(plan):
                item, data, _ = plan[end]
                if (
                    not item.plain
                    or (item.type == "number" and not str(data.get("value", "")).isdigit())
                    or item.frame != field.frame
                    or data["decision"] != "fill"
                    or not isinstance(data["value"], str)
                ):
                    break
                end += 1
            if end - i > 1:
                results = apply_batch(self.page, [(f, d["value"]) for f, d, _ in plan[i:end]])
                for offset, ok in enumerate(results):
                    action = plan[i + offset]
                    if self._apply(*action, written=ok):
                        applied.append(action[0].key)
                if len(results) < end - i:
                    break
                i = end
            else:
                if self._apply(field, checked, source):
                    applied.append(field.key)
                i += 1
            if (
                i < len(plan)
                and checked["decision"] == "fill"
                and not self._still_current(plan[i:])
            ):
                break
        return applied

    def _apply(
        self, field: Field, checked: Data, source: str, *, written: bool | None = None
    ) -> bool:
        self.state["pending"].pop(field.key, None)
        label = self.state["labels"].get(field.key) or field.label or field.question
        if checked["decision"] != "fill":
            self.state["done"][field.key] = checked
            self.state["needs_review"].append(
                {
                    "label": label,
                    "decision": checked["decision"],
                    "reason": checked["reason"],
                }
            )
            if source == "memory" and checked["decision"] == "needs_user_input":
                self.state["by"]["memory"] += 1
            return False
        try:
            if written is False:
                raise ValueError("Batch readback changed during editing")
            if written is None:
                apply_field(self.page, field, checked["value"])
        except Exception as error:
            self.state["errors"].append(f"{label}: {str(error).splitlines()[0][:160]}")
            self.state["done"][field.key] = {**checked, "decision": "needs_review"}
            self.state["needs_review"].append(
                {
                    "label": label,
                    "decision": "needs_review",
                    "reason": "could not be applied to the form",
                }
            )
            return False
        self.state["done"][field.key] = {
            **checked,
            "source": source,
            "request": _request(field),
        }
        self.state["answers"].append(
            {
                "label": label,
                "value": checked["value"],
                "evidence_fact_ids": checked["evidence"],
                "source": source,
            }
        )
        self.state["by"][source] += 1
        return True

    def _revision(self, fields: dict[str, Field]) -> str:
        snapshot = [(key, f.public(), f.value) for key, f in fields.items()]
        data = [
            self.path.name,
            self.state["started"],
            self.state["pending"],
            snapshot,
            [
                (key, field.separate, field.phone_channel)
                for key, field in fields.items()
                if field.separate or field.phone_channel
            ],
            self.record.data,
            repr(self.record.rules),
        ]
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:20]

    def answer(
        self, answers: list[Data], *, revision: str | None = None, remember: bool = True
    ) -> Data:
        self.record = Record(record_file.load(self.config.record))
        schema = inspect_form(self.page)
        fields = {f.key: f for f in schema.fields}
        if self.path != self._session_path() or (
            revision is not None and revision != self._revision(fields)
        ):
            raise ValueError("Stale revision. Read the form again before answering.")
        by_id = {qid: key for key, qid in self.state["pending"].items()}
        given: dict[str, Data] = {}
        for item in answers:
            key = by_id.get(str(item.get("id") or item.get("field_key")))
            if revision is not None and (key not in fields or key in given):
                raise ValueError("Unknown or duplicate question ID")
            if key:
                given[key] = {
                    "decision": item.get("decision", "fill"),
                    "value": item.get("value"),
                    "evidence_fact_ids": self.record.citations(
                        item.get("evidence") or item.get("evidence_fact_ids") or []
                    ),
                    "reason": item.get("reason") or "",
                }
        plan: list[Action] = []
        for field in schema.fields:
            if field.key not in given:
                continue
            if field.occupied():
                self.state["pending"].pop(field.key)
                self._preserve(field)
                continue
            checked = validate_external(field, given[field.key], self.record)
            if checked["decision"] == "needs_user_input":
                checked["request"] = _request(field)
            plan.append((field, checked, "agent"))
        observe = bool(plan) and needs_observation(self.page, schema)
        applied = self._execute(plan)
        if applied and not self.state["pending"] and observe:
            wait_for_reveal(self.page)
        gone = [k for k in given if k not in fields]
        for key in gone:  # a question the page removed after an earlier answer
            self.state["pending"].pop(key, None)
            self.state["done"][key] = {"decision": "skipped"}
        if remember:
            self._remember(applied, given)
        return self.read()

    def _remember(self, applied: list[str], given: Data) -> None:
        """Keep the agent's answers that read back from the page, and its checked "the record has no answer"."""
        if self.memory is None:
            return
        now = {f.key: f for f in inspect_form(self.page).fields}
        keep = []
        for key, checked in self.state["done"].items():
            if key not in given or "request" not in checked:
                continue
            if (
                checked["decision"] == "fill"
                and key in applied
                and key in now
                and same(now[key], checked["value"], now[key].value)
            ):
                keep.append(
                    {
                        **checked["request"],
                        "value": checked["value"],
                        "evidence": checked["evidence"],
                    }
                )
            elif checked["decision"] == "needs_user_input":
                keep.append({**checked["request"], "decision": "needs_user_input"})
        if keep:
            self.memory.remember(self.config.profile, keep, record=self.record.data, source="model")

    # -- what the agent sees ----------------------------------------------------------------------------------------

    def _questions(self, fields: dict[str, Field]) -> Data:
        rows, asked, sections = [], [], set()
        for key, qid in self.state["pending"].items():
            field = fields.get(key)
            if field is None:
                continue
            row = {
                "id": qid,
                **{k: v for k, v in field.public().items() if k != "field_key"},
            }
            sections.add(field.section)
            rows.append(row)
            if not field.separate and (not other_person(field) or related_field(field)):
                asked.append(field.asked())
        self.state["questions_asked"] = max(
            self.state["questions_asked"], self.state["next_id"] - 1
        )
        self._save()
        result: Data = {
            "status": "needs_answers",
            **({"uploads": self.uploads} if self.uploads else {}),
            **(
                {"blocked": self.state["blocked"]} if self.uploads and self.state["blocked"] else {}
            ),
            "revision": self._revision(fields),
            "questions": rows,
            "record": self.record.retrieve(asked, scoped=True, grouped=self.compact),
        }
        if self.compact:
            if "[expired]" in result["record"]:
                result["detail"] = (
                    "Expired facts cannot be cited. Read without compact for details."
                )
            return result
        # Every field of the sections asked about, so each answer fits its place: no city in "Current address" when City has its own field.
        layout = {
            s or "(form)": [f.label or f.question for f in fields.values() if f.section == s]
            for s in sections
        }
        return {
            **result,
            "filled_so_far": dict(self.state["by"]),
            "form_fields": layout,
            "note": "Stay on this page. Send one answer_fields batch.",
            "how_to_answer": (
                "Cite record IDs or paths. Copy exact options. Use needs_user_input for missing "
                "facts and reserved decisions without permission, needs_review for uncertainty. "
                "Example: " + ANSWER_SHAPE
            ),
        }

    def _unconfirmed_keys(self, schema: FormSchema) -> list[str]:
        final = {f.key: f for f in schema.fields}
        return [
            k
            for k, c in self.state["done"].items()
            if c.get("decision") == "fill"
            and k not in self.state.get("verified_steps", [])
            and (k not in final or not same(final[k], c["value"], final[k].value))
        ]

    def _unconfirmed(self, schema: FormSchema) -> list[str]:
        return [self.state["labels"].get(k, k) for k in self._unconfirmed_keys(schema)]

    def _finish(self, schema: FormSchema) -> Data:
        self.state["blocked"] = schema.unresolved()
        unconfirmed = self._unconfirmed(schema)
        report: Data = {
            "status": "incomplete"
            if unconfirmed or self.state["errors"] or self.state["blocked"]
            else "done",
            "answers": self.state["answers"],
            "needs_review": self.state["needs_review"],
            "blocked": self.state["blocked"],
            "unconfirmed": unconfirmed,
            "errors": self.state["errors"],
            "filled": dict(self.state["by"]),
            "questions_for_agent": self.state["questions_asked"],
            "steps": self.state["steps"],
            "seconds": round(time.time() - self.state["started"], 1),
            "next": "Nothing was submitted. Show the person the needs_review items; they review and submit.",
        }
        if unconfirmed:
            report["attempted"] = dict(self.state["by"])
            report["answers"] = list(self.state["answers"])
            for key in self._unconfirmed_keys(schema):
                item = self.state["done"][key]
                source = item["source"]
                report["filled"][source] -= 1
                entry = {
                    "source": source,
                    "value": item["value"],
                    "label": self.state["labels"][key],
                    "evidence_fact_ids": item["evidence"],
                }
                if entry in report["answers"]:
                    report["answers"].remove(entry)
        if schema.uploads:
            report["uploads"] = public_uploads(schema, self.path.name)
        self._save()
        if self.compact:
            for key in ("answers", "questions_for_agent", "seconds", "next"):
                report.pop(key)
        return report


def open_memory(config: Config):
    from form_memory import FormMemory

    return FormMemory(config.memory_db)
