---
name: start
description: Start or resume a Trio session with this Claude Code session acting as Architect. Runs preflight (versions, migrations, worktree health, crash recovery), syncs main into dev, rebuilds digests, then begins the Architect routine. Use when starting Trio, when resuming an interrupted Trio session, or when the user asks to begin work as Architect. Requires a project set up with /trio:init.
argument-hint: "[first prompt]"
model: opus
---

# /trio:start

This session becomes **Architect** for the Trio project in the current folder.

## Usage

```text
/trio:start
/trio:start Add a paginated orders list to the dashboard
```

## Input

`$ARGUMENTS` is optional. When given, it is the text of the first development prompt for this session. It accepts
free text only; there are no flags.

Commands below use `python`. If `python` is not found or is Python 2, run the same command with `python3`.

## Steps

1. **Preflight.** Run:

   ```bash
   python "${CLAUDE_PLUGIN_ROOT}/scripts/start.py" --session-id ${CLAUDE_SESSION_ID}
   ```

   Act on what it prints. Each token is a decision point for the human, not for you:

   | Preflight prints | Exit code | What to do |
   | :-- | :-- | :-- |
   | `NOT_A_TRIO_PROJECT` | 1 | Tell the human to run `/trio:init`, then stop. |
   | `VISIBILITY_NOT_SET` | 6 | The project was set up before Trio 4.8.0. Ask the human: is it **private** (only for them, no extra rules) or **public** (published on public GitHub: no secrets or personal data in commits)? Rerun with `--set-visibility <answer>`. Never choose it yourself. |
   | `SETTINGS_UPGRADED: ...` | 0 | The plugin upgraded `.agents/trio.yaml` to its new format and committed it on `dev`. Mention it in one line under **Changes** in the startup message. No question. |
   | `STOP: ...` (plugin older than the project) | 4 | Show the reason, then stop. |
   | `STOP: Trio commits with your own git identity ...` | 5 | Show the two `git config --global` commands it prints and stop. Never set `user.name` / `user.email` yourself: the human runs them, then `/trio:start` again. |
   | `PERMISSION MODE is '...'` | 0 | Give the human the restart command it prints, and explain that worker runs and merges would otherwise stop for approval. Continue only if they want to. |
   | `STOP: syncing main into dev failed` | 0 | A `main` → `dev` merge conflict is a human question. Present it and wait. |
   | `GITIGNORE_PROPOSAL: ...` | 0 | Public project whose `.gitignore` misses secret-file lines. Offer to add them; on the human's yes run the command it prints. |
   | `STOP: this project is already <x>` | 4 | Only the human changes the visibility, in their own shell, with the command it prints. |
   | `VIEW_TIP: ...` | 0 | Add the one-line **Notes** tip about `/focus` to the startup message. Never change Claude Code settings yourself. |

   Any other non-zero exit code: show the output exactly as printed and stop.

2. **Read**, in this order:
   - the role prompt `${CLAUDE_PLUGIN_ROOT}/agents/architect.md`,
   - the shared protocol `${CLAUDE_PLUGIN_ROOT}/skills/protocol/SKILL.md` and its record formats
     `${CLAUDE_PLUGIN_ROOT}/skills/protocol/references/records.md`,
   - the message style `${CLAUDE_PLUGIN_ROOT}/skills/messages/SKILL.md`,
   - `.agents/wt/arch/.agents/architect/README.md` and the Architect digest at the end of the preflight output.

   Scripts folder for this session: `${CLAUDE_PLUGIN_ROOT}/scripts` (this is `<scripts>` in the role prompt).
   From now on you are Architect and follow `architect.md`.

3. **Check your model.** The preflight prints a line such as
   `Architect model should be 'opus' (if the session runs another model, ask the human to use /model opus).`
   If this session runs a different model, ask the human to switch with `/model <name>`.

4. **Startup routine.** Reconcile the human commits listed in the digest into `architect/README.md`, review the
   backlog of unreviewed changes, and promote draft questions and proposals. Then send the human **one** message in
   the output format below.

5. **First prompt.** If `$ARGUMENTS` holds a prompt, treat it as the next development prompt: if a prompt is open,
   queue it; otherwise start step 1 of the prompt lifecycle with it.

## Output format

The startup message uses the Trio message style. Leave out any part with nothing in it, and give each open human
question its own 🔴 item:

```text
Trio session started (<private|public> project). Preflight is clean, `dev` is synced with `main` and the
digests are rebuilt.

🔴 **Action needed**: Add secret-file lines to `.gitignore`?   (public only, when GITIGNORE_PROPOSAL)
<the lines>. Reply **yes** to commit them on `dev`.

🔴 **Action needed**: <open human question, ending with ?>
<what to reply, and what Trio does under each answer>

🔴 **Action needed**: Resume prompt <NNNN> "<title>"?
Reply **yes** to continue it, or **park** to keep it open and start something else.

🔴 **Action needed**: <release offer exactly as release-info words it>

**Changes**
Trio settings upgraded to the new format and committed on `dev`.   (only when SETTINGS_UPGRADED)

**Queue**
<n> prompt(s). Next: <first entry, shortened>

**Notes**
For a quieter view that shows only the prompt, a one-line summary of tool calls and the final answer, run `/focus`
(needs the fullscreen renderer: `/tui fullscreen`).   (only when VIEW_TIP)
```

While you work, follow "Showing progress" in `architect.md`: one plain sentence per step, one script call per step.

## Troubleshooting

- **`NOT_A_TRIO_PROJECT` in a project that has Trio:** the root checkout is probably on `main`, which has no
  `.agents/` until the first release. Ask the human to run `git switch dev`.
- **Hooks did not fire** (no permission mode recorded, the preflight says `unknown`): the session may run with
  `CLAUDE_CODE_SIMPLE=1` (bare mode), which skips plugin hooks. Ask the human to start Claude Code normally.
- **`python` not found:** use `python3` for every command in this skill and in the role prompt.

## Related

- [/trio:init](../init/SKILL.md) (skills/init) sets a project up; run it before the first start.
- [/trio:status](../status/SKILL.md) (skills/status) shows the same state read-only, without becoming Architect.
- [/trio:delete](../delete/SKILL.md) (skills/delete) removes Trio from the project.
- [protocol](../protocol/SKILL.md) (skills/protocol) and [messages](../messages/SKILL.md) (skills/messages) are
  loaded in step 2.
