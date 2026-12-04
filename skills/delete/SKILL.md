---
name: delete
description: Remove Trio from this project without touching the product - optionally moves the API contract out of .agents/ first, deletes the branches and worktrees Trio made, and removes .agents/. Use when removing Trio from a project, or when cleaning up its branches and worktrees for good.
disable-model-invocation: true
argument-hint: "[--archive] [--delete-dev]"
---

# /trio:delete

Remove Trio from this project. Nothing in the product changes except, if the human wants it, the API contract moving
to a product path. `main` is never touched.

## Usage

```text
/trio:delete
/trio:delete --archive --delete-dev
```

## Input

`$ARGUMENTS` may hold `--archive` and `--delete-dev`. Each one pre-answers its question in step 4 or 5, so you do not
ask it again, but it still appears in the final list in step 6 for the human to confirm. Commands below use `python`;
if `python` is not found or is Python 2, run the same command with `python3`.

## Steps

1. **Plan.** Run the plan and show it:

   ```bash
   python "${CLAUDE_PLUGIN_ROOT}/scripts/delete_project.py" --plan
   ```

   If it exits non-zero (for example `not inside a Trio project`), show the output as printed and stop.
2. **Contract.** If a contract exists in `.agents/contracts/`, ask whether to move it to a product path (default
   `contracts/openapi.yaml`) and show the product files that reference `.agents/contracts/`; they will need updating.
3. **Open work.** If there is an open prompt or unlanded work branches, say so plainly and ask whether to delete them
   anyway (`--force-open`).
4. **Archive.** Unless `$ARGUMENTS` has `--archive`, offer to keep the records on a `trio/archive` tag first.
5. **dev.** Keep `dev` unless the human asks to delete it or `$ARGUMENTS` has `--delete-dev`.
6. **Confirm.** Ask for a final, explicit yes with the list in the output format below. If the human declines this
   or any earlier question that blocks deletion, stop: nothing is deleted. Only after the yes, run:

   ```bash
   python "${CLAUDE_PLUGIN_ROOT}/scripts/delete_project.py" --yes [--move-contract <path>] [--archive] [--delete-dev] [--force-open]
   ```

7. **Report.** If it exits non-zero (for example `REFUSED: there is an open prompt or unlanded work`), show the output
   as printed and stop. Otherwise report the result, including any product files that still point at the old
   contract path.

## Output format

Use the Trio message format (`${CLAUDE_PLUGIN_ROOT}/skills/messages/SKILL.md`). The final confirmation is:

```text
🟡 **Important**: This deletes for good:
1. Branches Trio made: <the list from --plan>
2. Worktrees under .agents/wt/
3. .agents/ (committed as a removal on dev) and the local .agents/ folder
4. dev   (only with --delete-dev)

⚪ **Info**: Kept: main<, dev><, records on the trio/archive tag><, contract moved to <path>>

🔴 **Action needed**: Delete Trio from this project?
Reply **yes** to delete everything listed above, or **no** to stop with nothing deleted.
```

## Troubleshooting

- **`only the human runs /trio:delete`:** a worker session tried to run it. Only the human's own session may.
- **`REFUSED` after the yes:** there is open work and `--force-open` was not passed. Ask the human again (step 3).

## Related

- [/trio:status](../status/SKILL.md) (skills/status) shows the open prompt and work branches before you delete.
- [/trio:init](../init/SKILL.md) (skills/init) sets Trio up again later.
