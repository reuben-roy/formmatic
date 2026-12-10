# form-memory

Form memory stores the answers a person has already given, so the next form only asks what is new. It works with any agent harness and any model: the store is a local SQLite file, and you reach it through a CLI, an MCP server, an [Agent Skill](skills/form-memory/SKILL.md), or the Python API. It has no dependencies beyond Python 3.10.

## What it guarantees

- **A remembered answer is checked against its source.** Each answer stores a fingerprint of the record facts it cites. If a cited fact later changes, stops being `known`, expires or disappears, the answer comes back `stale` and the question goes back to the model. "The record has no answer" is remembered too, but tied to the whole record, so any record change reopens it.
- **No answer is guessed.** A hit needs the same question, agreement on words that change who or when the question is about (*emergency*, *their*, *pharmacy*, *family*, *past*, *current* and others), and a value that fits the new field's options. Everything else is a miss. Similar remembered questions come back as `candidates`, for the caller to check.
- **Some things are never stored.** Signatures, consent, staff-only fields, passwords and card numbers, and answers that depend on the occasion (such as the date of a visit or the reason for one).
- **The person's own answer wins.** An answer saved with `source: user` is never overwritten by a model's.
- **Each profile is separate.** Answers are kept per profile, and the database file is created readable only by its owner.

Three match levels: `exact` (same wording and context, as on a second visit to the same form), `canonical` (common form wording folded together: *Given name* = *First name*, *Birthdate* = *Date of birth*, *Postal code* = *ZIP code*), and `fuzzy` (nearly identical wording, off by default). Add wording rules with a JSON file of `[pattern, replacement]` pairs set in `FORM_MEMORY_SYNONYMS`.

## Install

```sh
uv tool install ./packages/form-memory      # or: pipx install ./packages/form-memory
```

This puts `form-memory` on PATH. It defaults to `~/.local/share/form-memory/memory.db`. Set `FORM_MEMORY_DB`, `FORM_MEMORY_PROFILE` and `FORM_MEMORY_RECORD` to change the defaults.

## Use it from a harness

| Harness | How |
|---|---|
| Any agent with a shell | Load the skill in `skills/form-memory/` (Pi: `--skill packages/form-memory/skills/form-memory`; Claude Code: copy the folder into `~/.claude/skills/`; others: their skills folder). The skill tells the agent to recall before filling and remember after. |
| Any MCP client | Register the command `form-memory mcp` (stdio). Pi: `pi mcp add form-memory -- form-memory mcp`. Claude Code: `claude mcp add form-memory -- form-memory mcp`. Generic config: `{"command": "form-memory", "args": ["mcp"]}`. Tools: `recall_answers`, `remember_answers`, `forget_answer`, `list_answers`. |
| A computer-use agent that only sees pixels | Same as above. The agent reads each field's label and heading off the screen and passes them as `label` and `context`. Nothing depends on the DOM. |
| Python code | `from form_memory import FormMemory`, then `.recall(profile, fields, record=...)` and `.remember(profile, answers, record=...)`. `packages/fill-tools` uses it this way (`--memory DB --profile ID`). |

## CLI

```sh
form-memory recall --profile me --record record.json fields.json
form-memory recall --profile me --label "Date of birth" --context "About you"
form-memory remember --profile me --record record.json report.json   # a fill report's "answers" work as is
form-memory remember --profile me --label "Preferred pharmacy" --value "Main St Pharmacy" --source user
form-memory list --profile me
form-memory forget --profile me --label "Preferred pharmacy"
```

A field is `{"label", "context", "options"}`. An answer adds `value`, `evidence` (record citations: a fact `id`, or a dotted path such as `demographics.given_name`), `decision` (`fill`, or `needs_user_input` when the record was checked and has no answer) and `source`.

## Test

```sh
bench/.venv/bin/python -m unittest discover -s packages/form-memory/tests          # store, CLI and MCP
bench/.venv/bin/python packages/fill-tools/tests/test_memory_pipeline.py          # pipeline on two dev forms, model stubbed
```

The benchmark comparison, with and without memory over a sequence of forms, is `bench/harness/memory_pilot.py`. Run `--plan` first to see the runs and cost.
