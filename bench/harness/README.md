# Formmatic benchmark

This suite generates unbranded synthetic forms (13 medical and 7 general forms across dev and held-out splits), deterministic gold answers, and person/form splits. It includes sandboxed runners for Pi, agent harnesses (`agents.py`), and `fill-tools`, deterministic scoring (`score.py`), memory pilots (`memory_pilot.py`), side-by-side comparison (`compare.py`), summary reporting (`agents_report.py`), and video capture (`record_video.py`).

From the repository root, with Python 3.12:

```sh
python3 -m venv bench/.venv
bench/.venv/bin/python -m pip install -r bench/harness/requirements.txt
bench/.venv/bin/python -m playwright install chromium
mkdir -p bench/harness/data
```

`check_forms.py` locates Chromium via `_find_chrome()` (`$FORMMATIC_CHROME` or Playwright's downloaded Chromium). The Pi sandbox requires macOS `sandbox-exec`. This is a local research harness, not a portable production runner or a general security boundary.

Provide a private synthetic-only export at `bench/harness/data/synthea_passports.json`. If you have a Postgres database loaded with Synthea passports (the schema from the earlier frontier-forms project), `export_passports.py` can produce it using `DATABASE_URL` from the root `.env`. The database operation is read-only. Do not use real patient records.

```sh
bench/.venv/bin/python bench/harness/export_passports.py
bench/.venv/bin/python bench/harness/freeze.py
bench/.venv/bin/python bench/harness/check_forms.py --patients 100
bench/.venv/bin/python bench/harness/freeze.py --check
bench/.venv/bin/python bench/harness/serve.py --port 8787
```

The initial freeze writes generated files; `--refreeze` is permitted only before held-out model results have been inspected. These commands use private local data and do not call a model. The oracle and blank checks validate fixtures and scoring; their scores are not model accuracy measurements.

For the Pi runner, install pinned packages with `npm ci --prefix bench/pi`. Their normal install scripts are required for the agent-browser launcher; using `--ignore-scripts` requires repairing that launcher before runs will work. Configure only `FIREWORKS_API_KEY` in the root `.env`. Model calls incur API charges; run development cases first and estimate a full run before launching it. `fill.py --help` lists supported options. The computer-use adapter exercises CDP browser controls, not desktop interaction.

To compare two arms side by side in a browser, run `bench/.venv/bin/python bench/harness/compare.py`. It reads every saved result under `bench/results/`, pairs runs that share model, form, patient and repeat, and writes `bench/results/compare.html`, which shows tokens, approximate price (tokens times the list prices in `bench/pi/models.template.json`), time and field accuracy for each side. It makes no model calls. The page holds synthetic record values, so it stays in the ignored results folder. For agent runs (`agents.py`), `agents_report.py` prints a summary table broken down by arm and track (`general` vs `medical`).

Patient exports, derived passports, schemas, answer keys, freeze manifests, rendered pages and raw agent logs are ignored by Git. Keep them in controlled local storage; a fresh clone needs the private export and a new build before validation. The job-form pilot's aggregate ablation metrics are tracked separately at `../results_ablation.jsonl`; older local result files are intentionally not published.

The vendored browser-tools skill comes from [badlogic/pi-skills](https://github.com/badlogic/pi-skills/tree/main/browser-tools), under the included MIT license, with a configurable CDP port. Its original upstream commit was not recorded during initial setup, so the smoke tests are not yet a fully pinned baseline.
