---
name: delete
description: Remove Trio from this project without touching the product - optionally moves the API contract out of .agents/ first, deletes Trio's prompt/work branches and worktrees, and removes .agents/.
disable-model-invocation: true
argument-hint: "[--archive] [--delete-dev]"
---

# /trio:delete

Remove Trio from this project. Nothing in the product changes except, if the human wants it, the API contract moving
to a product path. Arguments given: `$ARGUMENTS`

Write every message to the human in the Trio message format (`${CLAUDE_PLUGIN_ROOT}/skills/messages/SKILL.md`):
each question to the human is its own 🔴 block, and what will be deleted for good is a 🟡 block.

1. Run `python "${CLAUDE_PLUGIN_ROOT}/scripts/delete_project.py" --plan` and show the plan.
2. **Contract.** If a contract exists in `.agents/contracts/`, ask whether to move it to a product path (default
   `contracts/openapi.yaml`) and show the product files that reference `.agents/contracts/`; they will need updating.
3. **Open work.** If there is an open prompt or unlanded work branches, say so plainly and ask whether to delete them
   anyway (`--force-open`).
4. **Archive.** Offer to keep the records on a `trio/archive` tag first (`--archive`).
5. **dev.** Keep `dev` unless the human asks to delete it (`--delete-dev`). Never touch `main`.
6. Ask for a final, explicit yes that lists what will be deleted. Only then run
   `python "${CLAUDE_PLUGIN_ROOT}/scripts/delete_project.py" --yes [--move-contract <path>] [--archive] [--delete-dev] [--force-open]`
   and report the result, including any product files that still point at the old contract path.
