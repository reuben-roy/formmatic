---
name: form-memory
description: Form memory, the person's earlier form answers. Use when filling any form for someone (web page, PDF, desktop app), before you work out answers yourself, and after you enter answers or the person gives one, to save them for the next form.
---

# Form memory

`form-memory` holds answers this person already gave, so a repeated question costs a lookup instead of a fresh answer. A remembered answer is served only while the record facts it cites still say the same thing.

Every command prints JSON. `--profile` names whose answers they are, and `--record` is the person's record file, if they have one. Both default to `$FORM_MEMORY_PROFILE` and `$FORM_MEMORY_RECORD`. If your tools include `recall_answers` and `remember_answers`, those are the same operations over MCP, with the same field and answer shapes.

## 1. Recall before filling

List every field visible on the current page or step in one file, then recall them all in one call:

```bash
cat > fields.json <<'EOF'
[{"label": "Date of birth", "context": "About you"},
 {"label": "Smoking", "context": "Medical history", "options": ["Never", "Former", "Current"]}]
EOF
form-memory recall fields.json
```

`label` is the field's own label or question. `context` is the heading or table question it sits under, so "Phone" under "Emergency contact" stays apart from the person's own phone. `options` are the choices, when the field has them.

Done when every visible field is in the recall file.

## 2. Fill

Each result has a `status`:

- `hit`: enter `value` exactly as given. Its `decision` is `fill`, or `needs_user_input`, which means the record was already checked and has no answer, so leave the field blank and flag it.
- `miss` or `stale`: work the field out as you normally would. `candidates` are similar remembered questions: hints to check against the record, never answers to copy.

## 3. Remember after entering

Once the answers are entered and read back from the form, save them, citing the record facts each value rests on:

```bash
cat > answers.json <<'EOF'
[{"label": "Date of birth", "context": "About you", "value": "1994-12-18", "evidence": ["demographics.date_of_birth"]},
 {"label": "Could you be pregnant?", "context": "Medical history", "decision": "needs_user_input"}]
EOF
form-memory remember answers.json
```

Use the same `label` and `context` you recalled with. Save fields you left blank because the record has no answer as `"decision": "needs_user_input"`. An answer the person typed or confirmed is saved with `--source user`, and it outranks yours from then on. The memory refuses signatures, consent, staff-only fields, secrets and per-visit answers, and reports them under `skipped`.

Done when every field you entered, and every field you left blank for lack of an answer, has been sent to `remember`.

For a form with several steps, run steps 1 to 3 on each step.
