# formmatic

Faster, safer form filling for AI agents, and a benchmark that measures it.

Most of the cost of agent form filling is the model rediscovering the page and re-answering questions it has seen before. formmatic moves that work into code and memory, so any harness and any model can use it, then measures the gain as a same-model ablation.

| Path | What it is |
|---|---|
| [`packages/form-memory`](packages/form-memory) | A local store of a person's past form answers, each tied to the record facts it came from. Reach it from any harness through a CLI, an MCP server, an Agent Skill or the Python API. No dependencies. |
| [`packages/fill-tools`](packages/fill-tools) | A deterministic fill pipeline: code inspects the form, a model only maps fields to record facts, code applies and checks every value. `--memory` adds form-memory. |
| [`bench/harness`](bench/harness) | Synthetic medical forms with gold answers, dev and held-out splits, a sandboxed runner for Pi agents and the fill-tools arm, a scorer, pilots, and a side-by-side comparison page (`compare.py`). |
| [`bench/pi`](bench/pi) | The pinned Pi agent setup and the macOS sandbox the agent arms run in. |
| `bench/bench.py` and friends | The earlier job-application form benchmark, kept for reference. |

## Set up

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
bench/.venv/bin/python packages/fill-tools/tests/test_memory_pipeline.py
bench/.venv/bin/python bench/harness/compare.py          # baseline vs improved, in the browser
bench/.venv/bin/python bench/harness/memory_pilot.py --plan
```

Model runs call Fireworks and cost money. Run `--plan` first.

The vendored browser-tools skill under `bench/pi` is MIT licensed by its authors; see `bench/pi/skills/browser-tools/LICENSE`.
