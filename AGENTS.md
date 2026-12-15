# AGENTS.md

<!-- agent-ready:begin -->
## Checks

Run `scripts/check commit` while editing, `scripts/check ci` before handoff, then verify the clean commit
against the owner's approved base with the external Agent Ready gate. Report failures and missing evidence.
Use disposable data. Leave approvals, publishing and permissions to the owner.

## When you fix a bug or take a correction

Climb the determinism pyramid. Make the mistake impossible in the API or types first.
Otherwise add a lint rule or regression test. Show it failing on the old behavior and passing on the fix.
<!-- agent-ready:end -->
