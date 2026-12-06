---
name: status
description: Show Trio's state for this project - plugin and .agents/ versions, the open prompt and its work branches, the prompt queue, how far dev is ahead of main, worker runs, unreviewed changes, disputes and open human questions. Read-only. Use when the user asks what Trio is doing, for checking the prompt queue, or when deciding whether to release dev to main.
---

# /trio:status

A read-only overview of the Trio project in the current folder. This command changes no tracked files, starts no workers and
merges nothing.

## Usage

```text
/trio:status
```

## Input

No arguments; anything in `$ARGUMENTS` is ignored.

## Steps

1. Run the status script (use `python3` if `python` is not found or is Python 2):

   ```bash
   python "${CLAUDE_PLUGIN_ROOT}/scripts/status.py"
   ```

2. If it exits non-zero, show the output exactly as printed and stop.
3. If it prints `This folder is not a Trio project`, say so in one line and suggest `/trio:init`.
4. Otherwise summarise the output in the format below. If `dev` is ahead of `main`, repeat the release offer exactly
   as the output words it (a local merge question for local-only projects, a pull request offer with a GitHub remote),
   but do not act on it unless the human says yes.

## Output format

Use the Trio message style (`${CLAUDE_PLUGIN_ROOT}/skills/messages/SKILL.md`). Flagged items come first, then state.
Leave out any line with nothing in it.

```text
🟡 **Important**: <n> open dispute(s): <id> <title>, ...
🟡 **Important**: <n> open human question(s): <title>, ...
🟡 **Important**: <role> has <n> unreviewed changes (cap <cap>)

**State**
- Visibility: <private | public | not set>
- Open prompt: <prompt branch> (<work branch>: <n> commit(s) not landed), or none
- Queue (<n>): <first entries, shortened>
- `dev` is <n> commit(s) ahead of `main` (<prompts it holds>)
- Worker runs: <run id> <role> <state>, ... (failed runs first)

🔴 **Action needed**: <release offer, only when dev is ahead of main>
```

Flag unreviewed changes with 🟡 only when a role is at or over its cap; otherwise put the counts under **State**.

## Troubleshooting

- **Plugin and `.agents/` versions differ:** `/trio:start` runs the migration check; status only reports it.
- **Worker run stuck in `RUNNING`:** the process may have died. `/trio:start` recovers stale runs during preflight.

## Related

- [/trio:start](../start/SKILL.md) (skills/start) acts on what status shows: resumes prompts and makes releases.
- [/trio:init](../init/SKILL.md) (skills/init) sets up a folder that is not a Trio project yet.
- [/trio:version](../version/SKILL.md) (skills/version) checks the plugin against the project and shows what's new.
