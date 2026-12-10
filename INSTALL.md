# Installing formmatic (instructions for an AI agent)

You are setting up formmatic for the person you work for. It makes you faster and cheaper at filling web forms: code fills every field their record or earlier answers settle, and you answer only what needs judgement. These steps work in Claude Code, Codex, OpenCode, Hermes Agent, Cursor and any other harness that can run shell commands. Each step says when it is done.

## 1. Install the command

```bash
uv tool install --force git+https://github.com/reuben-roy/formmatic
formmatic --version
```

If `uv` is missing, use `pipx install --force git+https://github.com/reuben-roy/formmatic`. If neither is installed, ask the person before installing `uv` (https://docs.astral.sh/uv/getting-started/installation/).

Done when `formmatic --version` prints a version.

## 2. Ask the person one question

Ask: "formmatic keeps your saved answers and details in a private local folder (default `~/.local/share/formmatic`). Keep the default, or use another folder?" Do not ask anything else yet.

## 3. Connect it to this harness

Use the name of the harness you are running in: `claude`, `codex`, `opencode`, `hermes` or `cursor`. Leave `--harness` out to connect every harness found on this machine. Add `--data-dir DIR` only if the person picked another folder.

```bash
formmatic setup --harness claude
```

This registers the `formmatic` MCP server (tools `fill_form`, `answer_fields` and `save_fact`) and installs the formmatic skill. It also creates the answer database and an empty record, both readable only by the person. For any other MCP client, register the command `formmatic mcp` on stdio.

Done when the output shows `"mcp": "registered"` for your harness.

## 4. Check the browser

```bash
formmatic doctor
```

formmatic is an addition to the agent you already use: it works inside that agent's browser (any Chromium browser over CDP; Chrome on macOS is best supported and tested) and speeds filling up with stored answers from the record and memory. It does not start a separate browser by default.

If `chrome` is null, ask the person to install Chrome (or run `formmatic install-browser` to download Chromium), and to enable remote debugging once in the browser the agent uses (for everyday Chrome: `chrome://inspect/#remote-debugging`). A managed browser launched by formmatic is available only when explicitly configured (`--cdp managed` or `FORMMATIC_CDP=managed`); harnesses that launch their own browser should pass its CDP address instead.

Done when `formmatic doctor` prints `"ok": true` **and** `"browser_running": true` — the database existing is not enough; formmatic must be able to reach the browser it will attach to.

## 5. Fill in the record

The record is what every answer is checked against, so formmatic never guesses. Ask the person for the details forms usually need, or ask them to point you at a document that has them. Save only what they confirm:

```bash
formmatic fact first_name "Sam"
formmatic fact last_name "Lee"
formmatic fact date_of_birth "1990-04-02"
formmatic fact email "sam@example.com"
formmatic fact phone "555-0100"
formmatic fact street "12 Oak St"
formmatic fact city "Springfield"
formmatic fact state "IL"
formmatic fact postal_code "62701"
formmatic fact work.employer "Acme Corp"
```

Any key works: `insurance.member_id`, `emergency_contact` (a JSON object with name, phone and relationship), `education.last_school`. Never save passwords, card numbers or government ID numbers unless the person asks you to. They can be filled in by hand each time.

Done when `formmatic record` shows what the person gave you.

## 6. Tell the person

Say that formmatic is set up, that the MCP tools appear in new sessions of this harness, and that the `formmatic fill URL` command works right away. Point them to the skill's instructions: `formmatic fill`, answer what is left, and they review and submit the form themselves.

## Removing it

```bash
uv tool uninstall formmatic
```

Then delete the data folder if the person wants their saved answers gone. Remove the MCP registration with the harness's own command, for example `claude mcp remove formmatic -s user` or `codex mcp remove formmatic`.
