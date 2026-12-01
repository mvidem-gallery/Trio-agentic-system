---
name: status
description: Show Trio's state for this project - plugin and .agents/ versions, the open prompt and its work branches, the prompt queue, how far dev is ahead of main, worker runs, unreviewed changes, disputes and open human questions. Read-only.
---

# /trio:status

Run `python "${CLAUDE_PLUGIN_ROOT}/scripts/status.py"` and show the result to the human as a short, readable summary.
This command is read-only: change nothing, dispatch nothing, merge nothing. If `dev` is ahead of `main`, repeat the
release offer exactly as the output words it (a local merge question for local-only projects, a pull request offer
with a GitHub remote) but do not act on it unless the human says yes.
