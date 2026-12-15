# formmatic

Faster, safer form filling for AI agents, and a benchmark that measures it.

Most of the cost of agent form filling is the model rediscovering the page and re-answering questions it has seen before. formmatic moves that work into code and memory, so any harness and any model can use it, then measures the gain as a same-model ablation.

## Use it with your agent

Paste this into Claude Code, Codex, OpenCode, Hermes Agent, Cursor or any agent that can run commands:

> Set up formmatic for me by following https://github.com/reuben-roy/formmatic/blob/main/INSTALL.md

The agent installs the `formmatic` command, connects its MCP server and skill to your harness, asks where to keep your data, and fills in your record with you. After that, ask it to fill any web form:

1. `fill_form` (or `formmatic fill URL`) opens the form. Code fills every field your record or earlier answers settle, and steps through multi-step forms.
2. The agent answers only what is left, from the record lines it is handed, citing each one. `answer_fields` checks every answer against the facts it cites before it reaches the page.
3. You get a report of what was filled and what needs you. Sign-off and consent fields are left for you or your agent to decide. Nothing is ever submitted.

formmatic works inside the browser your agent is already using — any Chromium browser over CDP, with Chrome on macOS best supported and tested. Automatic discovery scans the standard Chrome profile locations; if your agent launched its browser with a custom profile, point formmatic at that browser's CDP endpoint explicitly (see INSTALL.md). It does not start a separate browser by default. Its value is speed: answers already in your record, and answers remembered from earlier forms, are filled by code, so the model only handles what is new.

Your record and remembered answers stay in one local folder (SQLite plus a JSON file, readable only by you). No account, no server, no extra API key: the agent you already use does the thinking.

### Scripting a step

Use one persistent MCP process for repeated calls. Pass `compact: true` to `fill_form` and `answer_fields`, or use `formmatic fill URL --compact` and `formmatic answer - --compact`. Send all answers for the current step together. Include the returned `revision` in the answer object so an edit, changed record, different tab or changed question invalidates the batch before any write.

```json
{"revision":"<from the last read>","answers":[{"id":"q1","decision":"fill","value":"Beagle","evidence":["P1"]}]}
```

A stale revision requires another read and a fresh batch. Existing JSON lists are still accepted without this guard. Compact replies omit the instructions, layout, and completed values. A grouped record line contains its key, status and a table. The first row names the columns, with a citation ID first in each data row. Expired facts appear as counts. Read again without compact mode for the full scoped report. If a reply says `incomplete`, stop and inspect `errors` and `unconfirmed` with the person. Always check `needs_review` before handoff.

### Structured details and other people

Formmatic can fill home address variants, grouped birth dates and measurements with a matching unit. It leaves partial groups, ambiguous units and conflicting evidence for review. Always check the results against the original record before submitting.

A known emergency contact or landlord goes through review on first use by default. To allow automatic reuse directly from a trusted record, set `"auto_fill": true` **on that specific fact**. This setting applies to `emergency_contact` and `housing.landlord`. For example, the following entry goes in the record's `facts` array.

```json
{"id":"P0042","fact_key":"emergency_contact","status":"known","auto_fill":true,"value":{"name":"Taylor Ray","phone":"555-0104"}}
```

The opt-in affects direct matching. It does not clear previously verified answers in memory. A guardian, guarantor or policyholder still requires separate evidence.

See the [first-call benchmark and reproduction steps](docs/efficiency-audit.md#first-call-coverage-follow-up).

## What is in this repository

| Path | What it is |
|---|---|
| [`packages/formmatic`](packages/formmatic) | The command, MCP server and skill an agent installs. It attaches to your agent's Chromium browser over CDP, fills from the record and memory, and hands the agent only the remaining questions. |
| [`packages/form-memory`](packages/form-memory) | A local store of a person's past form answers, each tied to the record facts it came from. Reach it from any harness through a CLI, an MCP server, an Agent Skill or the Python API. No dependencies. |
| [`packages/fill-tools`](packages/fill-tools) | A deterministic fill pipeline library: code inspects the form and answers the person's own identity fields from the record, an injected mapper (supplied by the host, not bundled) maps the rest to record facts, code applies and checks every value. `--memory` adds form-memory; `--no-direct` sends identity fields to the mapper too. |
| [`bench/harness`](bench/harness) | Synthetic forms (medical and general: insurance, rental, job, university, travel, gym) with gold answers, dev and held-out splits, a sandboxed runner for Pi agents and the fill-tools arm, a scorer, pilots, and a side-by-side comparison page (`compare.py`). |
| [`bench/pi`](bench/pi) | The pinned Pi agent setup and the macOS sandbox the agent arms run in. |
| `bench/bench.py` and friends | The earlier job-application form benchmark, kept for reference. |

Upgrading from 0.1.x: `fill_form` now takes an injected `mapper` callable (`fill_form(page, record, mapper=...)`); there is no bundled model client and no `--model`/`--prices` on the fill-tools CLI. `--passport` still works as an alias for `--record`, and `Passport` remains as an alias of `Record`.

## Benchmark setup

```sh
python3 -m venv bench/.venv
bench/.venv/bin/pip install -r bench/harness/requirements.txt
bench/.venv/bin/python -m playwright install chromium
npm ci --prefix bench/pi
echo 'FIREWORKS_API_KEY=...' > .env
```

Record data, generated forms, gold answers and run results are never committed; see [`bench/harness/README.md`](bench/harness/README.md). Use synthetic records only. (The Fireworks key above is for the benchmark's model arms only; the formmatic product itself needs no model API key.)

## Try it

```sh
bench/.venv/bin/python -m unittest discover -s packages/form-memory/tests
bench/.venv/bin/python -m unittest packages/fill-tools/tests/test_direct.py
bench/.venv/bin/python packages/fill-tools/tests/test_memory_pipeline.py
bench/.venv/bin/python packages/formmatic/tests/test_agent_flow.py   # the agent's CLI and MCP flow
bench/.venv/bin/python bench/harness/compare.py          # baseline vs improved, in the browser
bench/.venv/bin/python bench/harness/memory_pilot.py --plan
```

Benchmark model runs call a model API (Fireworks, in the bench arms) and cost money. Run `--plan` first.

formmatic is MIT licensed; see [LICENSE](LICENSE). The vendored browser-tools skill under `bench/pi` is MIT licensed by its authors; see `bench/pi/skills/browser-tools/LICENSE`.
