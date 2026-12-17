# Formmatic efficiency audit

Measured on macOS with headless Chromium, 15 December 2026, against `e70e54cc3f04cec2e8d3bf50778a36325b2cc760`. All records were synthetic. The experiments live in tests. No agent model, paid service, everyday profile, live form or production code change was involved.

**Fix who owns the field and what counts as evidence before increasing automatic writes.** The current benchmark can look safe while missing an entire class of mistakes. In the existing 20 templates the first call made zero scored wrong, fabricated or unsafe entries. On ordinary fields inside guardian and landlord containers, the browser instead received the applicant’s answers 368 times. Faster writes would make those errors harder to interrupt.

## Where we are

The first `Session.read()` with empty memory filled **1,581 of 7,892 answerable fields correctly (20.0%)**. None of 520 form–record pairs was complete after that call. The denominator covers the whole form, including pages beyond the first unanswered question. This measures how far code gets unaided. It cannot predict a model’s final success rate. A separate run with the answer key passed all 20 oracle and 20 blank controls, one record per template. That checks fixtures and scoring.

Development templates scored 291/639 (45.5%), held-out templates 1,290/7,253 (17.8%). Form mix and records differ. Splits were kept intact, and no mappings were trained on the results. The scorer used its neutral policy for absent facts. Each case loads a fresh document. No answers are sent in the corpus run, so there are no answers to learn from.

| Template | Runs | Correct / answerable | Share | Questions per call | Tokens per call |
|---|---:|---:|---:|---:|---:|
| Primary care registration | 10 | 167 / 234 | 71% | 13.5 | 2,292 |
| Urgent care history | 10 | 10 / 125 | 8% | 20.0 | 5,654 |
| Insurance update | 10 | 40 / 150 | 27% | 5.0 | 729 |
| Rental application | 10 | 74 / 130 | 57% | 11.6 | 2,112 |
| Specialty medication intake | 30 | 95 / 318 | 30% | 12.0 | 4,528 |
| Cardiology previsit | 30 | 7 / 461 | 2% | 28.0 | 4,967 |
| Hospital preadmission | 30 | 149 / 472 | 32% | 3.0 | 753 |
| Telehealth consent | 30 | 176 / 308 | 57% | 9.3 | 1,960 |
| Behavioral health intake | 30 | 37 / 231 | 16% | 17.0 | 4,333 |
| Hospital full registration | 30 | 201 / 1169 | 17% | 55.5 | 6,505 |
| Auto insurance claim | 30 | 0 / 330 | 0% | 10.0 | 1,497 |
| University enrollment | 30 | 180 / 510 | 35% | 16.0 | 2,177 |
| Job application | 30 | 116 / 480 | 24% | 16.1 | 2,374 |
| Dental new patient | 30 | 90 / 453 | 20% | 3.0 | 616 |
| Gym membership | 30 | 30 / 337 | 9% | 17.0 | 4,725 |
| Emergency triage | 30 | 60 / 472 | 13% | 24.0 | 4,361 |
| Lease guarantor | 30 | 0 / 407 | 0% | 18.0 | 2,353 |
| School health clearance | 30 | 149 / 535 | 28% | 18.0 | 4,579 |
| Travel insurance app | 30 | 0 / 389 | 0% | 7.0 | 2,485 |
| Vision clinic intake | 30 | 0 / 381 | 0% | 22.0 | 4,349 |

The first four rows are development templates. A zero means investigate the first step, field semantics and available facts before optimizing typing. The scorer reads the browser’s stored values. It never gives Formmatic the answer key. Some questions require review by design.

## What the experiments established

| Work measured | Current | Alternative | Limits |
|---|---:|---:|---|
| Applicant fields correctly filled | 368/800 (46%) | 624/800 (78%) | Test-only context and autocomplete support plus existing memory aliases |
| Other people’s fields incorrectly filled | 368/1,200 | 0/1,200 | Same matrix, with accurate headings and hints |
| Pet breed question, 100 unrelated facts | 1,928 tokens | 299 tokens | Exact matching record line, original guidance preserved |
| Same question, 1,000 unrelated facts | 16,328 tokens | 299 tokens | Matching line and ID still used for a verified answer |
| Existing CLI vs persistent MCP, 4 fields | 399.37 ms | 39.57 ms | Already open local file, seven measured calls per arm |
| Plain text writes and readback, 5 fields | 11.65 ms | 1.42 ms | One test-only browser batch |
| Same, 25 fields | 53.38 ms | 1.89 ms | Same prepared input values in both arms |
| Same, 100 fields | 200.16 ms | 3.30 ms | About 197 ms saved, even at 61× faster writing |

**Coverage.** The 2,000 cases come from ten identity fields × five label wordings × four accessible-label patterns × autocomplete present/absent × five contexts. Five browser documents each contain 400 uniquely identified fields. Two contexts ask about the applicant, three about other people. Each test reads every value back. The prototype adds a nearby heading or legend, interprets known autocomplete tokens and reuses canonical English synonyms. It still misses 176 self fields. Correct hints and simple containers are favorable conditions. Misleading hints, mixed people in one section, nested groups, asynchronous changes and real translations need independent testing. The 100× figure describes generated **field cases compared with the count of templates**. It is not a measure of websites supported. A credible 100× template claim would require 2,000 independently varied, scored workflows with held-out layouts.

**Tokens.** Across 520 calls there were 8,780 questions and 1,684,709 tokens in serialized results, about 3,240 per call. The record strings alone measured 1,108,581 tokens (about 66%, measured separately). Removing only the two static instructions saves 108,648 tokens (6.4%). Prioritize evidence selection. The synthetic single-question test filters the existing response by exact key, reads the retained line and applies its cited answer. The smallest 49-token version drops guidance, layout and counts, appropriate only if the client already has that information. Neither selection method is a general retrieval algorithm. Counts use o200k_base on one JSON result, excluding tool definitions, client history, reasoning, model output and billing. No extrapolation from the single-key case to all forms.

**Speed and scripting.** The transport run alternates order, discards the first pass and verifies the four saved DOM values and no submission. MCP restart on the same fixture took 553.58 ms. The CLI starts Python, Playwright and a connection each call. The MCP arm reuses the running server and CDP session. Use one MCP process, target the intended open URL, pass all independent answers for the step in one `answer_fields` call and reserve restart for a deliberate reset. Never parallelize writes across steps. A completed MCP result measured 486 tokens with both representations versus 223 for one payload. Clients can expose just one to the model.

The write experiment alternates arms, discards a warm-up and reports the median of nine observations per arm and size. It starts with an identical prepared plan, times only writing plus one common readback, and checks input events reached every target. Direct DOM writes do not prove framework state, focus, masks, validation, form submission, or trusted input behavior. Use Playwright on complex controls. These ratios do not multiply and cannot establish end-to-end agent speed.

## Issues in order of impact

### 1. Prevent wrong, irreversible or misattributed changes

| Evidence | Problem | Change and acceptance check |
|---|---|---|
| Matrix, inspect_form.py and direct.py | Text inputs lose fieldset legends. Section extraction uses the first heading in a section and ignores loose headings. The negative word list cannot compensate for missing context. | Resolve the subject and group before matching or recalling. Hold ambiguous roles and contradictory hints. Require zero cross-person writes on unseen mixed layouts. |
| Citation probes, validate.py | A valid first-name citation permitted unrelated numeric, date, email, telephone and dropdown answers. Short text XYZ passed without matching a source. Parsing and option membership do not establish support. | Associate each proposed value with a typed source and a small list of transformations. Test wrong citations alongside legitimate formats, translations and unit conversions. |
| Expiry probe, record.py and evidence.py | A known fact past its valid_until date still reached the form. Memory has a date check that initial validation lacks. | Use the same freshness rule on every path and check again immediately before writing. |
| Prefill and autosave probes, session.py | A nonempty first name was replaced. A website default was saved to the local record after the field was held, without typing. | Snapshot existing values, preserve nonempty fields, distinguish page, agent and user edits, and require confirmation before persisting uncertain changes. |
| Code review, record.py and session.py | Broad fallback can expose unrelated personal data. The secret filter works on key words and does not recursively screen nested fact values. Session files contain full answers, lack explicit per-file permissions and have no expiry. | Allowlist requested leaf paths, redact sensitive values from agent-facing reports, use owner-only atomic writes and a retention policy. Test nested and renamed fields. |
| Code review, browser.py and session.py | URL prefix selection, fragment-stripped session keys and a boolean tab marker cannot uniquely identify duplicate tabs, profiles or changing single-page routes. A reused question ID has no revision guard. | Bind transactions to origin, tab, document, profile, step and revision. Reject stale or conflicting requests and test two simultaneous same-URL tabs. |
| Code review, inspect_form.py and apply_form.py | A Next or Continue label on a non-submit control does not guarantee that its JavaScript avoids a final action. Existing tests cover native Submit. | Limit automatic navigation to known intermediate transitions. Stop on ambiguous actions. Add an isolated side-effect counter to every wizard test. |

### 2. Make inspection and completion reliable

| Evidence | Problem | Change and acceptance check |
|---|---|---|
| Duplicate-name probe | Name-first selectors collide. The first locator can receive two answers. Frame indexes can also change. | Use unique document-local handles plus stable semantic identities. Revalidate after re-rendering, frame replacement or reordering. |
| Checkbox probe | An ARIA-only checkbox with no wrapping label caused the entire frame to disappear from inspection. The exception was swallowed. | Isolate extraction failures per control and surface incomplete scans. Never declare success after an inspection error. |
| Delayed reveal probe | A field revealed after 300 ms arrived after the session returned done. Next uses a fixed 150 ms wait. | Wait for a bounded transition, inspect changed subtrees, expose timeouts, and test 0–2 s delays and steps reusing the same names. |
| Repeat probe, apply_form.py | One wrong row passed readback because the row count matched. Earlier wizard steps disappear from final verification. | Compare each normalized cell and record verified snapshots before leaving each step. Report attempted, confirmed and unresolved separately. |
| Code review | First select option can read as empty, grouped checks add without reconciling removals, comboboxes select the first global matching option, and iframe navigation is main-frame only. | Add scoped adapters for each control with readback from application state. Include disallowed and unavailable options, dynamic lists and nested frames. |
| Code review | Unlabeled controls can vanish, password and readonly inputs can enter inspection, required flags are not passed in public questions, and disabled or hidden controls need more deliberate handling. | Classify every control as supported, prohibited, unavailable or unresolved. Add accessible-name, disabled, shadow DOM, portal and file-upload cases. |
| Code review | The 30-round stop and failed Next can both return done with errors. Unknown IDs can be ignored. The blocked list has no effective producer. | Give incomplete, stale and unsupported outcomes distinct statuses and make retries idempotent. Keep sign-off with the person or their explicitly instructed agent. |

### 3. Reduce model work and round trips

| Evidence | Problem | Change and acceptance check |
|---|---|---|
| Token sweep, fill_tools/record.py | One unrouted field broadens the batch to all eligible current facts. Identity lines also travel with unrelated questions. | Retrieve per question, deduplicate by evidence ID and expose bounded follow-up lookup. Gate on both evidence recall and unrelated disclosures. |
| Payload and transport tests | Instructions repeat each round. Layout repeats labels. Final reports repeat values. MCP returns text and structured data. | Keep a compatible full response. Offer concise deltas, a local audit reference and client-side selection of a single representation. Verify the model still sees uncertainty and review items. |
| Corpus and matrix | Direct matching uses a small English whole-label vocabulary. Arbitrary record keys often still need an agent. Conversion support is narrow. | Build a shared typed vocabulary for labels, aliases, locales, dates, units, addresses and person roles. Prefer exact current facts, then safe transformations, then request help. |
| Code review, session.py and pipeline.py | Two similar orchestration loops can diverge. The session validates some answers twice, rescans every frame, rewrites JSON repeatedly and can re-read the record for every saved fact. | Share one planner and checked executor. Instrument scans, files, calls and retries per confirmed field. Reuse snapshots only until relevant state changes. |
| Transport and writes | Browser connection overhead, network-idle waits and one Playwright action per field dominate simple scripts. | Keep the existing MCP connection alive. Batch independent native inputs with eligibility checks, readback, rollback on mismatch and a Playwright fallback. Replace network-idle waits with form readiness. |
| Memory sweep, store.py | Recall loads a full profile, scans it per field and sorts candidates on misses. For 20 misses the median grew from 0.64 ms at 20 saved rows to 27.45 ms at 2,000. Exact hits at 2,000 took 8.33 ms. | Index exact and canonical candidates by profile, batch SQL and bound suggestion ranking. Preserve disagreement, provenance, current evidence and profile isolation. This is lower priority at small sizes. |
| Code review | Scripts have no explicit dry-run plan, revisioned apply, selective retry or reusable mapping contract. | Cache a site and schema fingerprint with semantic field paths and transformations only. Resolve fresh facts at execution, verify every step, invalidate on page changes and stop for final review. Never cache literal answers in recipes. |

### 4. Make the next comparison trustworthy

- Split the next evaluation by unseen site family, subject, language and widget. Keep held-out templates and records out of prompts. Audit real representative forms only with permission and disposable accounts. Include dynamic reveals, consent, cross-origin frames, virtualized choices, validation failures and returning users.
- Measure first call, entire workflow and warm repeat separately. Score from application state, including incorrect writes, omissions, user edits, submission events and evidence coverage. Existing oracle checks alone establish fixture quality. A clean self-check cannot establish that all workflows are safe.
- Freeze test data and generated assets for each run. A fresh checkout lacks the synthetic export. The older Zsh scripts include machine-specific paths. The Node packages pin benchmark dependencies but do not define their own application test suite. The local check verifies locks and browser-tool syntax without running paid agents or testing the full Pi stack.
- Compare the same models and prompts with randomized arm order, reset records and multiple repetitions. Record total billed input, cached input, output, time to review, p50 and p95, retries and corrections. Decline a speed win if incorrect writes rise. No such paid or live evaluation was run here.

## Suggested milestones

1. Make the strict safety probes pass before expanding automatic coverage. Preserve user edits, require source support, prevent cross-person writes, and distinguish incomplete work from done.
2. Ship scoped retrieval and compact responses behind a compatible mode. Target at least 50% fewer result tokens across the 520 pairs with no reduction in required evidence availability. This is a proposed target.
3. Test the context prototype on unseen families. A proposed intermediate target is 40% first-call coverage across all answerable fields, twice the current rate, with no new wrong writes. No corpus-wide improvement has yet been demonstrated.
4. Add revisioned plans, reusable mappings, incremental inspection and safe batching. Measure whole tasks before claiming a speedup. Expand the number of independent workflows separately from the number of permutations.

## Reproduce

Use Python 3.12, uv, Node, Zsh and gitleaks. The first tokenization run fetches the public o200k_base vocabulary if uncached.

```sh
uv sync --frozen --python 3.12
uv run --frozen playwright install chromium
scripts/check ci
uv run --frozen pytest -s tests/test_limits.py tests/test_scenarios.py
FORMMATIC_STRICT=1 uv run --frozen pytest -s tests/test_limits.py tests/test_scenarios.py
uv run --frozen python tests/measure.py
uv run --frozen python tests/transport.py
```

The strict command is expected to fail on the audited revision. Normal checks enforce the measured limits, preserve evidence of outstanding risks and reject new violations. They do not certify that known risks are resolved. The prototype is limited to tests. The local developer checks track 1,196 existing Ruff findings, 51 files needing formatting, 4,356 strict type diagnostics and 12 silent exception handlers. Counts overlap and are per-file, per-rule ceilings. They are not distinct product defects.

Only with the existing private synthetic fixture export and rendered site described in the benchmark README, run the following commands. No raw records are saved in this report.

```sh
uv run --frozen python bench/harness/check_forms.py --patients 1
uv run --frozen python tests/measure.py --patients 30
```

## Implementation follow-up

Compared with the original audit above, the production path now correctly fills **1,840 of 7,892 fields (23.3%)** in the first call, up 259. Five of the 520 forms reached full credit without an agent. All five were in development. Correct answers rose from 291 to 391 in development and from 1,290 to 1,449 in the held-out split. The scoring harness recorded zero wrong, unsafe, fabricated or submitted answers across these calls. The same templates have now been used in repeated evaluations. Unseen-site performance remains unmeasured.

| Measure | Audited | Implemented |
|---|---:|---:|
| Permutations filled for applicant | 368/800 | 744/800 |
| Writes for wrong person | 368/1,200 | 0/1,200 |
| Risk probes still failing | 13 | 0 |
| Questions across 520 first calls | 8,780 | 8,521 |
| Result tokens, default | 1,684,709 | 1,378,279 |
| Result tokens, compact | 1,684,709 (original format) | 705,048 |
| One question with 1,000 unrelated facts, default | 16,328 | 218 |
| Four-field CLI, median | 399.37 ms | 380.64 ms |
| Same form, warm MCP | 39.57 ms | 16.12 ms |
| Same form, MCP restart | 553.58 ms | 34.90 ms |
| 20 misses against 2,000 saved answers | 27.45 ms | 0.66 ms |

Compact mode reduced serialized result tokens by 58.1%. Current matching facts remain citable in tables, with expired entries summarized by key and count. Standard output retains the expired details and surrounding fields. Evidence selection is heuristic. The first-call benchmark checks browser values and reply size. It does not measure retrieval recall, final agent quality or billed tokens. Revision hashes vary slightly in token count. The 40% coverage target remains open, especially for later pages, dependent questions and specialist widgets. The 2,000 field permutations are a separate synthetic matrix. The corpus still contains 20 templates. Neither test establishes 100× site coverage.

The shipped text writer took 1.75, 2.82 and 12.07 ms for 5, 25 and 100 fields versus 12.23, 52.80 and 204.78 ms using individual Playwright writes in the same run. Both paths read back every value and the benchmark checks input event delivery. These medians isolate writes with a prepared plan. The faster path is limited to simple text inputs and stops on observed DOM changes. A site may still require trusted events or delay changes beyond observation. Indexed lookup times use the session's no-suggestions setting. The public memory API still supports ranked suggestions.

Run the original reproduction commands for the default API. The original write experiment still uses its test-only prototype. Run the following for the production writer, indexed lookup and the same 520-case corpus with compact replies. Only the last command requires the private synthetic fixture export.

```sh
FORMMATIC_STRICT=1 scripts/check ci
uv run --frozen python bench/efficiency.py
uv run --frozen python bench/efficiency.py --patients 30
```

## First-call coverage follow-up

**4,244 correct fills out of 7,892 answerable fields (53.78%).** The 40% target requires at least 3,157 correct fills. The comparison starts at `f410014`, with 1,840 correct fills (23.31%). Both modes scored the same on every template. The scorer counted zero wrong, unsafe or fabricated answers and the browser tests checked that no form was submitted.

| Metric | Before | After |
|---|---:|---:|
| Correct on 4 development templates | 391 / 639 | 512 / 639 |
| Correct on 16 evaluation templates | 1,449 / 7,253 | 3,732 / 7,253 |
| Full credit after one call | 5 / 520 | 16 / 520 |
| Questions returned | 8,521 | 5,979 |
| Default reply tokens | 1,378,279 | 1,190,950 |
| Compact reply tokens | 705,048 | 528,597 |

Each run calls the production session once per synthetic form and record pair with empty memory. The unchanged scorer reads browser state after the call. The denominator includes later steps even when a question on an earlier step stops the session. The original evaluation split is retained. I inspected labels and outcomes on these templates during development, so the results measure regression coverage on a known corpus. Independent sites, end-to-end agent success and billing remain unmeasured. Token counts use the same o200k_base serialization as the audit and vary slightly with revision hashes.

### What changed

The matcher now handles address and contact qualifiers, birth dates split across select controls, cited measurements with explicit units, and exact choices for some structured facts. Formmatic checks all parts of a split value before planning the first write. Named care contacts use their own facts. Direct reuse of a personal emergency contact or landlord requires an explicit opt-in on that record fact. The existing review and verified memory paths remain available.

An early experiment wrote a generic finding into an allergy list three times in a 100-pair pilot. Those writes were rejected for release. List filling now holds ambiguous entries and requires named, current, active items with their own citations. No diagnosis or negative answer is inferred from a missing fact. Another test exposed that automatic contact reuse skipped the agent's first review. The opt-in rule preserves that review by default.

### Results by template

| Template | Correct before | Correct after | Answerable | Full credit |
|---|---:|---:|---:|---:|
| Primary care registration | 167 | 182 | 234 | 0 |
| Urgent care history | 38 | 98 | 125 | 2 |
| Insurance update | 66 | 112 | 150 | 1 |
| Rental application | 120 | 120 | 130 | 5 |
| Specialty medication intake | 95 | 206 | 318 | 0 |
| Cardiology previsit | 7 | 294 | 461 | 0 |
| Hospital preadmission | 149 | 167 | 472 | 0 |
| Telehealth consent | 176 | 277 | 308 | 0 |
| Behavioral health intake | 97 | 203 | 231 | 8 |
| Hospital full registration | 231 | 790 | 1,169 | 0 |
| Auto insurance claim | 0 | 0 | 330 | 0 |
| University enrollment | 219 | 408 | 510 | 0 |
| Job application | 116 | 335 | 480 | 0 |
| Dental new patient | 90 | 140 | 453 | 0 |
| Gym membership | 30 | 219 | 337 | 0 |
| Emergency triage | 60 | 234 | 472 | 0 |
| Lease guarantor | 0 | 0 | 407 | 0 |
| School health clearance | 149 | 179 | 535 | 0 |
| Travel insurance app | 0 | 86 | 389 | 0 |
| Vision clinic intake | 30 | 194 | 381 | 0 |

The auto claim and lease guarantor forms still have zero correct first-call fills. Neither the word policyholder nor guarantor establishes that a field belongs to the applicant. Additional gains need explicit subject information, stronger evidence for conditional questions, or user help with a step that blocks later fields.

### Reproduction and rejection checks

Run from the repository root with the original private synthetic export and rendered fixtures. The two commands use independent Chromium sessions. The comparison rejects reduced sample counts, lost correct answers or complete forms within any family, wrong, unsafe or fabricated answers, and differences in per-template outcomes across the two modes. The browser checks for submission.

### Regression checks

The baseline for this version comes from a new full run of the current application. It requires at least 4,220 of 7,892 answerable fields and 16 complete forms across 520 cases, with each family held to its own counts in `bench/coverage_floor.json`. The earlier 4,244 result above is historical. CI replays the corpus when both `bench/harness/data/synthea_passports.json` and `bench/site` are installed. Without either it exercises the scoring contract, including a loss masked by a gain on another family, and records fixture absence in `.checks/artifacts/scenarios/coverage.json`. A partial installation fails.

Every push and CI run exercises 11 synthetic short forms five times in Chromium using rules-only matching. All 360 answerable slots must be correct and unknowns must stay empty, with no model calls or submissions. The 5.5 second total and 180 ms per-design median cover in-session fill time and allow for host variation. Static contact fields must use one batch without a reveal wait. Inspect `.checks/artifacts/performance/short-forms.json` for timings. Run `scripts/check push --only performance` for a focused check.

The 2,000-field matrix requires 744 correct applicant values and all 1,200 other-person fields held. The 100-fact response must fit in 230 tokens including a variable revision hash. These are serialized response sizes. The known risk allowance is zero. To tighten code quality limits after fixes, compare `uv run --frozen scripts/checks/debt basedpyright --inventory` with `.checks-python.json`, repeat with `ruff`, `ruff-format` and `python-health`, then review any reductions separately. New file and rule combinations have zero allowance.

```sh
mkdir -p .checks/coverage
uv run --frozen python tests/measure.py --patients 30 > .checks/coverage/default.json
uv run --frozen python bench/efficiency.py --patients 30 > .checks/coverage/compact.json
uv run --frozen python bench/coverage_check.py .checks/coverage/default.json .checks/coverage/compact.json
FORMMATIC_STRICT=1 scripts/check ci
```
