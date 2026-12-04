---
name: start
description: Start or resume a Trio session with this Claude Code session acting as Architect. Runs preflight (versions, migrations, worktree health, crash recovery), syncs main into dev, rebuilds digests, then begins the Architect routine.
argument-hint: "[first prompt]"
model: opus
---

# /trio:start

This session becomes **Architect** for the Trio project in the current folder.

1. Run the preflight:
   `python "${CLAUDE_PLUGIN_ROOT}/scripts/start.py" --session-id ${CLAUDE_SESSION_ID}`
   - `NOT_A_TRIO_PROJECT`: tell the human to run `/trio:init` and stop.
   - `MIGRATION_NEEDED`: show the human the listed changes; on their yes rerun with `--apply-migration`.
   - `STOP`: show the reason and stop.
   - A `PERMISSION MODE` warning: give the human the restart command it prints and explain that dispatch and merges
     would otherwise stop for approval. Continue only if they want to.
   - A branch-sync `STOP`: a `main` → `dev` merge conflict is a human question. Present it and wait.

2. Read, in this order:
   - the role prompt `${CLAUDE_PLUGIN_ROOT}/agents/architect.md`,
   - the shared protocol `${CLAUDE_PLUGIN_ROOT}/skills/protocol/SKILL.md`,
   - the message format `${CLAUDE_PLUGIN_ROOT}/skills/messages/SKILL.md`,
   - `.agents/wt/arch/.agents/architect/README.md` and the Architect digest at the end of the preflight output.
   Scripts folder for this session: `${CLAUDE_PLUGIN_ROOT}/scripts` (this is `<scripts>` in the role prompt).
   From now on you are Architect and follow `architect.md`.

3. Check your model: Architect should run on the model the preflight names. If this session runs a different one,
   ask the human to switch with `/model <name>`.

4. Run the Architect startup routine: reconcile the human commits listed in the digest into `architect/README.md`,
   review the backlog of unreviewed changes, promote draft questions and proposals, then send the human **one**
   message in the Trio message format with: open human questions (one 🔴 block each), an unfinished prompt branch
   (a 🔴 block offering to resume it), the release offer if `dev` is ahead of `main` (🔴), and the prompt queue (⚪).

5. If the human gave a prompt with this command (`$ARGUMENTS`), treat it as the next development prompt: if a prompt is
   open, queue it; otherwise start step 1 of the prompt lifecycle with it.
