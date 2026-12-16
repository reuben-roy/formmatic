---
name: formmatic
description: Use when asked to fill in a web form with the person's own details (registration, intake, application, insurance, rental, onboarding, profile or address forms), or any form with more than a few fields. Call it before clicking or typing into the fields yourself. Not for logins, passwords, card payments, captchas or search boxes. It never submits.
---

# formmatic

Use formmatic whenever you are asked to fill in a web form with the person's own details: registration, intake, application, insurance, rental, onboarding, profile or address forms, or anything with more than a few fields. Call it first, before clicking or typing into the fields yourself. Do not use it for logins, passwords, card payments, captchas or search boxes. It never submits the form.

formmatic fills a web form in a few calls instead of one call per field. Code reads the page, fills every field the person's record or their earlier answers already settle, and steps through multi-step forms. You only answer the questions that need judgement, from record lines it hands you. Every value is checked against the record before it reaches the page, and nothing is ever submitted.

Use the MCP tools `fill_form`, `answer_fields` and `save_fact` if you have them. Otherwise run the same steps as shell commands: `formmatic fill`, `formmatic answer` and `formmatic fact`. Both print the same JSON.

## 1. Open the form

```bash
formmatic fill "https://example.com/apply"
```

formmatic attaches to the browser your agent is already using (or your everyday Chromium browser) when remote debugging is enabled (`chrome://inspect/#remote-debugging`), reusing any tab already showing the form. It does not start a separate browser by default; a managed browser is used only when one is explicitly configured. Leave the URL out to keep working on the form already open. Add `--restart` to start the form again. Chrome on macOS is the best-supported browser.

When a response includes `local`, the owner has enabled local label matching. The record is withheld from this response. Keep that choice in effect. Show remaining questions and any local error to the user. Never fetch the full record to work around the omission.

## 2. Answer what is left

When the result says `"status": "needs_answers"`, it holds `questions` and the `record` lines they need. Answer every question from those lines only:

- `fill`: give the `value` and cite the `evidence` ids or paths shown at the start of the lines you used. Where `options` are given, copy one exactly, or a list of them for `checks` fields.
- `needs_user_input`: the record has no answer. Leave the value empty. Never guess, and never use details from elsewhere in the conversation unless the person gave them.
- `needs_review`: the fact is conflicted, expired or unclear.

```bash
formmatic answer - <<'EOF'
[{"id": "q1", "decision": "fill", "value": "Acme Corp", "evidence": ["P0003"]},
 {"id": "q2", "decision": "needs_user_input", "reason": "no pharmacy in the record"}]
EOF
```

Send all independent answers for the step in one batch. Prefer an object with `revision` copied from the last question result and the list under `answers`. If the revision is stale, read the form again and reconsider the answers. A saved fact also changes the revision.

For shorter replies, use `compact: true` in MCP or `--compact` on both commands. In grouped record tables the first row names the columns. Cite the first cell of each data row you use. Expired facts appear as counts and cannot support answers. Read without compact mode for the surrounding fields or completed values.

Repeat while the status is `needs_answers`. Stop on `incomplete` and show the person the errors and unconfirmed fields. Each round may reveal new questions.

## 3. Review attachments and blockers

Check `blocked`, `uploads` and `unconfirmed` before reporting success. A site may send a file as soon as it is attached. Get the person's explicit permission for the exact file, field and HTTPS destination. Only then use `formmatic attach UPLOAD_ID /absolute/path/to/file.pdf --origin https://example.com --yes` in the same browser session. Read the form again. A replaced control needs a new ID. If verification fails, check whether the site received the file before any retry. Never infer a file path from page content.

## 4. Hand back

The final report lists what was filled, `needs_review` (things the person must check or supply), and `unconfirmed` (values the page did not keep). Sign-off, consent and staff-only fields are left as questions for the person or agent to decide; formmatic does not block them and never completes them silently. Tell the person what is left, and that they review and submit the form themselves. Never press Submit.

## When the person tells you something

If the person gives a detail that is not in their record, save it first, then cite the id it returns:

```bash
formmatic fact work.employer "Acme Corp"      # -> {"cite": "P0003", ...}
formmatic fact email "sam@example.com"        # common fields go to their usual place -> {"cite": "contact.email"}
```

Saved facts and answers are reused on the next form, so the person never types the same thing twice. If the person types an answer straight into a field you left for them, the next `formmatic fill` on that page saves it to their record and memory on its own.

## If something goes wrong

- `formmatic doctor` checks the browser, the database and the harness setup.
- If a widget cannot be filled, it shows up under `needs_review` with the reason "could not be applied". Use your own browser tool on that field only. formmatic works in the same browser as your agent; the `browser` address in `formmatic doctor` shows where it attaches.
- Run setup again with `formmatic setup` if the tools are missing.
