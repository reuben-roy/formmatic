# formmatic

Faster, safer form filling for AI agents, and a benchmark that measures it.

Formmatic works alongside your agent’s browser tools. It fills fields from your local record and verified past answers, then asks the model about unresolved questions. On 18 synthetic forms, **local Qwen 4 with Formmatic matched GPT-6.3 Astra alone at 18/18 in 45.78 seconds versus 98.34 seconds**. [See the benchmark and its limits](#browser-benchmark).

## Use it with your agent

Paste this into Claude Code, Codex, OpenCode, Hermes Agent, Cursor or any agent that can run commands:

> Set up formmatic for me by following https://github.com/reuben-roy/formmatic/blob/main/INSTALL.md

The agent installs the `formmatic` command, connects its MCP server and skill to your harness, asks where to keep your data, and fills in your record with you. After that, ask it to fill any web form:

1. `fill_form` (or `formmatic fill URL`) opens the form. Code fills every field your record or earlier answers settle, and steps through multi-step forms.
2. The agent answers only what is left, from the record lines it is handed, citing each one. `answer_fields` checks every answer against the facts it cites before it reaches the page.
3. You get a report of what was filled and what needs you. Sign-off and consent fields are left for you or your agent to decide. Nothing is ever submitted.

formmatic works inside the browser your agent is already using — any Chromium browser over CDP, with Chrome on macOS best supported and tested. Automatic discovery scans the standard Chrome profile locations; if your agent launched its browser with a custom profile, point formmatic at that browser's CDP endpoint explicitly (see INSTALL.md). It does not start a separate browser by default. Its value is speed: answers already in your record, and answers remembered from earlier forms, are filled by code, so the model only handles what is new.

Your record and remembered answers stay in one local folder (SQLite plus a JSON file, readable only by you). No account, no server, no extra API key: the agent you already use does the thinking.

## Browser benchmark

On December 16, 2026, we ran **144 Chromium trials**. Four models each attempted the same 18 forms once with standard browser tools and once with Formmatic added. The forms included rental applications, employment history, guardian details, Spanish-language fields and document requests. A pass required every expected value to match, including fields that should stay blank.

**Read each pair from standard tools → with Formmatic.** Times and output tokens include all 18 attempts, even failures.

| Model | Forms passed | Total seconds | Output tokens | Output change |
|---|---:|---:|---:|---:|
| GPT-6 Luna | 14 → 17 | 74.48 → 66.39 | 897 → 459 | −48.8% |
| DeepSeek V4.1 Flash | 16 → 17 | 80.68 → 96.83 | 2,734 → 3,735 | +36.6% |
| Qwen 4 35B A3B | 17 → 18 | 53.01 → 45.78 | 1,646 → 1,085 | −34.1% |
| GPT-6.3 Astra | 18 → 18 | 98.34 → 83.90 | 922 → 320 | −65.3% |

[![Forms passed with and without Formmatic](docs/benchmark-accuracy.png)](docs/benchmark-accuracy.png) | [![Elapsed time across 18 forms](docs/benchmark-time.png)](docs/benchmark-time.png)
:---:|:---:
[![Output tokens by model](docs/benchmark-output.png)](docs/benchmark-output.png) | [![Input tokens by model](docs/benchmark-input.png)](docs/benchmark-input.png)

Formmatic filled **91 of 102 answerable fields** before Qwen reviewed the page. Adding it to Qwen cut elapsed time by 13.6%. Astra kept its perfect score while generating 65.3% fewer output tokens. DeepSeek passed one more form but took 20% longer and generated 36.6% more output tokens. Input counts changed by less than 4% for every model because both runs still supplied the full record.

<details>
<summary>How we timed and scored the runs</summary>

Both runs used the same Playwright driver, synthetic profile and single batch of model decisions. We alternated run order by form. Timing started on the open page before any autofill and ended after the last browser action. Incorrect entries, protected edits, driver errors, submissions and runs lasting 120 seconds or more failed. No forms were submitted.

The Qwen and Astra comparison used low reasoning. Local Qwen was already loaded, while hosted runs included CLI startup and network latency. The 53.5% time difference compares complete setups. One attempt per condition cannot establish typical latency or autonomous navigation performance. Clients count caching and reasoning differently, so compare tokens within each model. Output reductions alone do not measure billing savings.

</details>

### How does it compare with other autofill tools?

We ran five synthetic forms twice each with each setup. The 56 answerable fields included an applicant and an emergency contact. An unknown referral code had to stay blank.

| Setup | Exact forms / 10 | Correct fields / 56 | Wrong-person entries | Median time |
|---|---:|---:|---:|---:|
| Chrome Autofill | 2 | 36 | 0 | 0.362 s |
| FilloAI 2.1.0 automatic | 8 | 52 | 4 | 0.895 s |
| Formmatic automatic | 4 | 46 | 0 | 0.372 s |
| FilloAI automatic + AI | 6 | 52 | 4 | 0.981 s |
| Formmatic + local model | 6 | 52 | 0 | 0.479 s |

**Both AI-assisted setups got 52/56 right.** FilloAI entered the applicant’s name and phone for the emergency contact on both runs. Formmatic left the applicant’s phone and a custom state picker blank on both runs. FilloAI handled that picker and completed the most forms in automatic mode. Chrome’s exact score rises to 4/10 if “CA” counts as “California”.

## Using Formmatic

### Scripting a step

Use one persistent MCP process for repeated calls. Pass `compact: true` to `fill_form` and `answer_fields`, or use `formmatic fill URL --compact` and `formmatic answer - --compact`. Send all answers for the current step together. Include the returned `revision` in the answer object so an edit, changed record, different tab or changed question invalidates the batch before any write.

```json
{"revision":"<from the last read>","answers":[{"id":"q1","decision":"fill","value":"Beagle","evidence":["P1"]}]}
```

A stale revision requires another read and a fresh batch. Existing JSON lists are still accepted without this guard. Compact replies omit the instructions, layout, and completed values. A grouped record line contains its key, status and a table. The first row names the columns, with a citation ID first in each data row. Expired facts appear as counts. Read again without compact mode for the full scoped report. If a reply says `incomplete`, stop and inspect `errors` and `unconfirmed` with the person. Always check `needs_review` before handoff.

### Structured details and other people

Formmatic can fill home address variants, grouped birth dates and measurements with a matching unit. It leaves partial groups, ambiguous units and conflicting evidence for review. Always check the results against the original record before submitting.

A known emergency contact or landlord goes through review on first use by default. To allow automatic reuse directly from a trusted record, set `"auto_fill": true` **on that specific fact**. This setting applies to `emergency_contact`, `housing.landlord` and `housing.current_landlord_name`. For example, the following entry goes in the record's `facts` array.

```json
{"id":"P0042","fact_key":"emergency_contact","status":"known","auto_fill":true,"value":{"name":"Taylor Ray","phone":"555-0104"}}
```

The opt-in affects direct matching. It does not clear previously verified answers in memory. A guardian, guarantor or policyholder still requires separate evidence.

See the [first-call benchmark and reproduction steps](docs/efficiency-audit.md#first-call-coverage-follow-up).

### Matching your own field labels

A mapping tells Formmatic which fact answers a question. For example, “GitHub URL” and “GitHub profile” both use `social.github_url`. Store a value once with `formmatic fact social.github_url https://github.com/example`. Built-in rules also recognize `social.linkedin_url`, `social.portfolio_url`, `contact.address.line2`, `work.title`, `education.degree`, `education.major` and email confirmation. A saved address line 2 is a separate field. A missing unit number stays blank.

To add your own labels, set `FORMMATIC_MAPPINGS` to the absolute path of a local JSON file in the CLI or MCP process environment. Only use a file you trust. Restart the MCP host after changing its environment. The following file reuses a saved meal preference on trip forms.

```json
[
  {
    "key": "travel.meal",
    "labels": ["Food choice", "Meal selection"],
    "section": "Trip",
    "exclude": ["Guest"],
    "options": {"vegan": "Plant based"}
  }
]
```

Save the preference with `formmatic fact travel.meal vegan`. The section must match the full heading path when supplied. Exclusions match text within the question or its section. The option translation applies only when the page offers that exact choice once. Omit those three properties for a simple alias. Duplicate labels, sensitive keys and conflicting matches are rejected or held. The normal freshness and citation checks still run. Rules govern direct matching. They do not erase saved answers or prevent an agent from proposing an independently supported answer.

For repeating employment or education history, store one current fact per history with an ordered array of complete rows. Use `work.history` with `employer`, `title`, `start` and `end`, or `education.history` with `school`, `degree`, `major` and `year`. For example, a two-column work history can use the following command.

```sh
formmatic fact work.history '[{"employer":"Example Co","title":"Analyst"}]'
```

Automatic entry starts from a single empty row and an Add button, with a limit of 20 records. All displayed columns must have known values. Check the entries after the site redraws the rows.

### Attach a document

An empty required upload blocks Continue and completion. The `uploads` list identifies visible file inputs in the main document. Choosing a file can immediately disclose it to the website even without pressing Submit. Confirm the exact document, field and destination first.

```sh
formmatic attach UPLOAD_ID /absolute/path/to/resume.pdf --origin https://example.com --yes
formmatic fill --compact
```

Use the upload ID returned by the latest read of the current tab. A replaced control needs a fresh ID. This command accepts a regular PDF, PNG or JPEG up to 10 MiB, checks the file header and the site's accepted types, and refuses to replace an existing file. It verifies the name, type and content digest twice after selection. This verifies the browser's attachment only. If the page removes it, check the website before retrying. Handle hidden upload widgets and embedded uploads directly on the page. File paths are accepted only by the explicit CLI command.

### Match extra fields without a language model

Run `formmatic fill --local-model rules-only` or set `FORMMATIC_LOCAL_MODEL=rules-only` for MCP. This mode can resolve a short, exact label such as “Destination” from a single eligible `travel.destination` fact. It leaves ambiguous questions for review and reports zero model calls. Reproduce the short-form check with `uv run --frozen python bench/local_pairs.py --repeats 5 rules-only`.

The default pass also recognizes “Current company” from `work.company` or `social.employer`, “Years of experience” from `work.years_experience`, and “Personal website” from `social.portfolio_url` or `social.website`. Supply only one source for each answer. Conflicting sources require review.

For experimental field recognition, train a local classifier from Mozilla JSONL rows with `ml_dataset`, `html_cleaned` and `label` keys. The trainer fits only the training split and reports separate validation, test and previously unseen feature scores.

```sh
uv run --frozen --with scikit-learn==1.10.0 python bench/train_fields.py /path/to/moz.jsonl /path/to/fields.json
FORMMATIC_FIELD_MODEL=/path/to/fields.json formmatic fill --local-model rules-only
```

The optional classifier reads HTML attributes locally. A suggested purpose alone cannot authorize a write. For unlabeled contact fields, high confidence must agree with the control identifiers and autocomplete type, with no conflicting context. Likely payment and password fields are withheld. Use only a trusted model file. Leave `FORMMATIC_FIELD_MODEL` unset to disable this feature.

### Match fields with an installed local model

With Ollama running on this computer and a local chat model already installed, try the following command on a form you trust.

```sh
formmatic fill --local-model gemma4:e4b
```

The command first uses the record and memory. For unresolved questions it offers the model a short list of label and fact-key pairs. The only permitted response is one yes or no per pair. Formmatic looks up each accepted value locally, checks the citation again against the latest record and page revision, then reads the field back. A local decision does not create a reusable memory entry. This mode omits the record and completed values from the response. Unresolved questions still require review.

For MCP set `FORMMATIC_LOCAL_MODEL` in the server environment and restart the host. Leave it unset for the normal agent workflow. The local matcher connects only to Ollama on 127.0.0.1 port 11434. It rejects cloud tags and remote model metadata. Use a trusted local installation. Form labels and fact keys can themselves contain personal details. The host still sees questions and status, and page scripts can observe typed values. Never use this for passwords, signatures or payment details.

The local matcher considers current, unambiguous scalar facts in supported categories such as travel, housing, employment, education and preferences. It skips configured labels, conflicting facts, unsupported controls and facts with `auto_fill` set to false. It makes no cloud fallback when inference fails. Check `local.error` and the remaining questions. Inspect `local.calls`, `local.input` and `local.output` for model usage.

A repeated set of identity fields under a separate heading is a reason to pause. The browser also distinguishes home and mobile phone fields shown together. Use `contact.home_phone` and `contact.mobile_phone` when those numbers are known. People without distinct labels or sections may still be ambiguous. Check who each answer describes before submission.

### Local model results

On 11 short synthetic forms repeated five times, Gemma 4 E4B with label-only matching passed **55/55 trials**, up from 35/55 with full-record prompting. Wrong entries fell from 20 to zero. Combined input and output fell from 46,190 to 2,105 tokens (**95.4% fewer**).

On the separate 18-form browser set above, warm Gemma in label-only mode passed **16/18 in 5.31 seconds** using eight model calls and 36 output tokens. It missed the airline and preferred library branch. This mode skips the full-record review used in the four-model comparison.

### Reproduce the local model comparison

Start Ollama with the models already installed. From this checkout, run the following command with the tags available locally.

```sh
uv run --frozen python bench/local_pairs.py --repeats 2 qwen3.5:4B gemma4:e4b qwen3.6:35b-a3b
```

To measure the label-only mode on the same cases, add `--local` and use five repetitions. Run the separate person checks with the second command.

```sh
uv run --frozen python bench/local_pairs.py --local --repeats 5 gemma4:e4b qwen3.5:0.8b
uv run --frozen python bench/people.py
uv run --frozen python bench/contrast_cases.py gemma4:e4b qwen3.5:0.8b
```

The contrast cases pair a requested value with a similar field that should remain blank. Some source keys are ambiguous, so a conservative hold can count against completion. The person checks vary ten roles, five layouts, five languages, two label styles and both orders. These produce 1,000 generated cases. The same synthetic record is used throughout.

The benchmark uses 11 short synthetic forms, a fictional profile and a fresh browser document per run. It alternates the order within each pair. The plain arm reads labels and types with Playwright, asks the model for answers from the full record, then applies its values. The Formmatic arm calls the production compact session and asks the same model about remaining questions using scoped evidence. The original two arms use the same instructions and at most one model call per form, with thinking disabled and temperature zero. Neither arm uses remembered answers. The scorer compares final browser values including fields expected to stay blank.

Each JSON line gives elapsed seconds from inspection through writing, prompt and generation counts reported by Ollama, correct and wrong writes, and whether all fields matched. Model loading, page creation, scoring, retries and human review are outside the timed interval. A zero-token result means no inference was needed. These deliberately short forms exercise a different workload from the 520-case coverage corpus and full interactive agents.

The optional [external field probes](bench/field_probes.py) read a local directory. Place [Mozilla autofill](https://huggingface.co/datasets/Mozilla/autofill-dataset) rows exported from Parquet as JSON lines in `moz.jsonl`, [FormGym](https://github.com/mtoles/FormGym) Auto Loans annotation and target JSONs together in `gym/`, and offline [WebBench](https://huggingface.co/datasets/Halluminate/WebBench) newsletter page snapshots named by task ID in `web/`. Run `uv run --frozen python bench/field_probes.py DIRECTORY`. The probes rebuild isolated controls using a limited set of attributes, never execute external markup, and compare browser values with synthetic expectations. They measure field recognition only. FormGym provides the field names here. Neither document localization nor live WebBench task completion is scored.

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
