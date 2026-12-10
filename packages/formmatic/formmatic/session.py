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

from fill_tools.apply_form import apply_field, click_next, same
from fill_tools.direct import answer_from_record
from fill_tools.inspect_form import inspect_form
from fill_tools.record import Record
from fill_tools.validate import validate
from form_memory.text import refuse_reason

from . import record as record_file
from .config import Config

ANSWER_SHAPE = (
    '[{"id": "q1", "decision": "fill", "value": "...", "evidence": ["P0003"]}, '
    '{"id": "q2", "decision": "needs_user_input", "reason": "the record has no answer"}]'
)


def _request(field) -> dict:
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


def _fact_key(field) -> str:
    """A clean record key for a field: a common alias when the label is one, else `section.label`."""
    label = _slug(field.label or field.question)
    if label in record_file.ALIASES:
        return label
    section = _slug(field.section)
    return f"{section}.{label}" if section and section != label else label


class Session:
    def __init__(self, config: Config, page, memory=None):
        self.config, self.page, self.memory = config, page, memory
        self.record = Record(record_file.load(config.record))
        key = hashlib.sha256(page.url.split("#")[0].encode()).hexdigest()[:16]
        self.path = config.sessions / f"{key}.json"
        self.state = self._load()

    # -- state ------------------------------------------------------------------------------------------------------

    def _load(self) -> dict:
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
        }
        # A flag on the page itself: a reload or a new tab loses it along with whatever was typed, and the old state with it.
        seen = self.page.evaluate(
            "() => { const seen = !!window.__formmatic; window.__formmatic = true; return seen; }"
        )
        if seen and self.path.exists():
            state = json.loads(self.path.read_text())
            if state.get("url") == self.page.url:
                return state
        return fresh

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path.write_text(json.dumps(self.state, default=str))

    def reset(self) -> None:
        self.path.unlink(missing_ok=True)
        self.page.evaluate("() => { window.__formmatic = false; }")
        self.state = self._load()

    # -- the loop ---------------------------------------------------------------------------------------------------

    def _capture_user_answers(self, schema) -> None:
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
                or held.get("decision") not in ("needs_user_input", "needs_review")
                or held.get("value") not in (None, "", [])
            ):
                continue
            value = field.value.strip() if isinstance(field.value, str) else field.value
            if field.type == "repeat" or value in (None, "", [], False):
                continue
            label = self.state["labels"].get(field.key) or field.label or field.question
            context = " / ".join(
                p for p in (field.section, field.question, field.group) if p
            )
            if refuse_reason(label, context):
                continue
            try:
                saved = record_file.set_fact(
                    self.config.record, _fact_key(field), value
                )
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

    def read(self) -> dict:
        self.state["by"].setdefault("user", 0)
        for _ in range(30):
            schema = inspect_form(self.page)
            self._capture_user_answers(schema)
            fields = {f.key: f for f in schema.fields}
            pending = [k for k in self.state["pending"] if k in fields]
            new = [
                f
                for f in schema.fields
                if f.key not in self.state["done"]
                and f.key not in self.state["pending"]
            ]
            if not new and not pending:
                if not schema.has_next:
                    return self._finish(schema)
                click_next(self.page)
                self.state["steps"] += 1
                after = inspect_form(self.page)
                if after.alert or {f.key for f in after.fields} == set(fields):
                    self.state["errors"].append(after.alert or "Next did not advance")
                    return self._finish(after)
                continue
            if not new:
                return self._questions(fields)
            if not self._settle(
                new
            ):  # everything new was filled by code; look again for what that revealed
                continue
            return self._questions({f.key: f for f in inspect_form(self.page).fields})
        self.state["errors"].append("stopped after 30 rounds")
        return self._finish(inspect_form(self.page))

    def _settle(self, new: list) -> bool:
        """Fill what code can among these new fields; queue the rest for the agent. True when any were queued."""
        ask = []
        for field in new:
            self.state["labels"][field.key] = field.label or field.question
            ask.append(field)
        hits = {}
        for field in ask:
            answer = answer_from_record(field, self.record)
            if answer and validate(field, answer, self.record)["decision"] == "fill":
                hits[field.key] = (answer, "record")
        rest = [f for f in ask if f.key not in hits]
        if self.memory is not None and rest:
            for field, hit in zip(
                rest,
                self.memory.recall(
                    self.config.profile,
                    [_request(f) for f in rest],
                    record=self.record.data,
                ),
            ):
                if hit["status"] == "hit":
                    hits[field.key] = (
                        {
                            "decision": hit["decision"],
                            "value": hit["value"],
                            "evidence_fact_ids": hit["evidence"],
                            "reason": f"remembered ({hit['match']} match)",
                        },
                        "memory",
                    )
        queued = False
        for field in ask:  # in page order: an answer can reveal the next question
            if field.key in hits:
                answer, source = hits[field.key]
                self._apply(field, answer, source)
            else:
                self.state["pending"][field.key] = f"q{self.state['next_id']}"
                self.state["next_id"] += 1
                queued = True
        self._save()
        return queued

    def _apply(self, field, answer: dict, source: str) -> bool:
        checked = validate(field, answer, self.record)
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

    def answer(self, answers: list[dict]) -> dict:
        schema = inspect_form(self.page)
        fields = {f.key: f for f in schema.fields}
        by_id = {qid: key for key, qid in self.state["pending"].items()}
        given = {}
        for item in answers:
            key = by_id.get(str(item.get("id") or item.get("field_key")))
            if key:
                given[key] = {
                    "decision": item.get("decision", "fill"),
                    "value": item.get("value"),
                    "evidence_fact_ids": item.get("evidence")
                    or item.get("evidence_fact_ids")
                    or [],
                    "reason": item.get("reason") or "",
                }
        applied = []
        for field in schema.fields:  # page order
            if field.key not in given:
                continue
            del self.state["pending"][field.key]
            if self._apply(field, given[field.key], "agent"):
                applied.append(field.key)
            elif given[field.key]["decision"] == "needs_user_input":
                self.state["done"][field.key]["request"] = _request(field)
        gone = [k for k in given if k not in fields]
        for key in gone:  # a question the page removed after an earlier answer
            self.state["pending"].pop(key, None)
            self.state["done"][key] = {"decision": "skipped"}
        self._remember(applied, given)
        self._save()
        return self.read()

    def _remember(self, applied: list[str], given: dict) -> None:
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
            self.memory.remember(
                self.config.profile, keep, record=self.record.data, source="model"
            )

    # -- what the agent sees ----------------------------------------------------------------------------------------

    def _questions(self, fields: dict) -> dict:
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
            asked.append(field.asked())
        self.state["questions_asked"] = max(
            self.state["questions_asked"], self.state["next_id"] - 1
        )
        self._save()
        # Every field of the sections asked about, so each answer fits its place: no city in "Current address" when City has its own field.
        layout = {
            s or "(form)": [
                f.label or f.question for f in fields.values() if f.section == s
            ]
            for s in sections
        }
        return {
            "status": "needs_answers",
            "filled_so_far": dict(self.state["by"]),
            "questions": rows,
            "form_fields": layout,
            "record": self.record.retrieve(asked),
            "note": "The other fields are already filled on the page. Do not reload or navigate the page, or those values are lost: "
            "answer these questions with answer_fields.",
            "how_to_answer": "Answer every question from the record lines only, citing the id or path at the start of each line you use. "
            "form_fields shows the other fields beside each question: give each field only what it asks for. "
            "Copy an option exactly where options are given. If the record has no answer use decision needs_user_input; "
            "if a fact is conflicted or expired use needs_review. "
            "Sign-off, consent and staff-only fields belong to the person: answer needs_user_input for them unless the person has told you to fill them. "
            "Then call answer with: " + ANSWER_SHAPE,
        }

    def _finish(self, schema) -> dict:
        final = {f.key: f for f in schema.fields}
        unconfirmed = [
            self.state["labels"].get(k, k)
            for k, c in self.state["done"].items()
            if c.get("decision") == "fill"
            and k in final
            and not same(final[k], c["value"], final[k].value)
        ]
        report = {
            "status": "done",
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
        self._save()
        return report


def open_memory(config: Config):
    from form_memory import FormMemory

    return FormMemory(config.memory_db)
