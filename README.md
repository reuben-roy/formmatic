# formmatic

Faster, safer form filling for AI agents, and a benchmark that measures it.

Most of the cost of agent form filling is the model rediscovering the page and re-answering questions it has seen before. formmatic moves that work into code and memory, so any harness and any model can use it, then measures the gain as a same-model ablation.

## Use it with your agent

Paste this into Claude Code, Codex, OpenCode, Hermes Agent, Cursor or any agent that can run commands:

> Set up formmatic for me by following https://github.com/reuben-roy/formmatic/blob/main/INSTALL.md

The agent installs the `formmatic` command, connects its MCP server and skill to your harness, asks where to keep your data, and fills in your record with you. After that, ask it to fill any web form:

1. `fill_form` (or `formmatic fill URL`) opens the form. Code fills every field your record or earlier answers settle, and steps through multi-step forms.
2. The agent answers only what is left, from the record lines it is handed, citing each one. `answer_fields` checks every answer against the facts it cites before it reaches the page.
3. You get a report of what was filled, what needs you, and what a person must do (signatures, consent). Nothing is ever submitted.

Your record and remembered answers stay in one local folder (SQLite plus a JSON file, readable only by you). No account, no server, no extra API key: the agent you already use does the thinking.

## What is in this repository

| Path | What it is |
|---|---|
| [`packages/formmatic`](packages/formmatic) | The command, MCP server and skill an agent installs. It drives a Chrome over CDP, fills from the record and memory, and hands the agent only the remaining questions. |
| [`packages/form-memory`](packages/form-memory) | A local store of a person's past form answers, each tied to the record facts it came from. Reach it from any harness through a CLI, an MCP server, an Agent Skill or the Python API. No dependencies. |
| [`packages/fill-tools`](packages/fill-tools) | A deterministic fill pipeline: code inspects the form and answers the person's own identity fields from the record, a model maps the rest to record facts, code applies and checks every value. `--memory` adds form-memory; `--no-direct` sends identity fields to the model too. |
| [`bench/harness`](bench/harness) | Synthetic medical forms with gold answers, dev and held-out splits, a sandboxed runner for Pi agents and the fill-tools arm, a scorer, pilots, and a side-by-side comparison page (`compare.py`). |
| [`bench/pi`](bench/pi) | The pinned Pi agent setup and the macOS sandbox the agent arms run in. |
| `bench/bench.py` and friends | The earlier job-application form benchmark, kept for reference. |

## Benchmark setup

```sh
python3 -m venv bench/.venv
bench/.venv/bin/pip install -r bench/harness/requirements.txt
bench/.venv/bin/python -m playwright install chromium
npm ci --prefix bench/pi
echo 'FIREWORKS_API_KEY=...' > .env
```

Patient data, generated forms, gold answers and run results are never committed; see [`bench/harness/README.md`](bench/harness/README.md). Use synthetic records only.

## Try it

```sh
bench/.venv/bin/python -m unittest discover -s packages/form-memory/tests
bench/.venv/bin/python -m unittest packages/fill-tools/tests/test_direct.py
bench/.venv/bin/python packages/fill-tools/tests/test_memory_pipeline.py
bench/.venv/bin/python packages/formmatic/tests/test_agent_flow.py   # the agent's CLI and MCP flow
bench/.venv/bin/python bench/harness/compare.py          # baseline vs improved, in the browser
bench/.venv/bin/python bench/harness/memory_pilot.py --plan
```

Model runs call Fireworks and cost money. Run `--plan` first.

formmatic is MIT licensed; see [LICENSE](LICENSE). The vendored browser-tools skill under `bench/pi` is MIT licensed by its authors; see `bench/pi/skills/browser-tools/LICENSE`.
