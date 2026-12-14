# Trio for Claude Code

Trio is a three-agent development system that runs inside Claude Code: an **Architect** (your interactive session),
plus **Backend**, **Frontend** and a scoped **architect-ops** worker that run as separate headless Claude Code
processes. All durable state lives in tracked files, every path has exactly one writer, and all of Trio's files in your
project live in a single `.agents/` folder.

This repository is the plugin. It holds all the logic: role prompts, hooks, guardrail scripts, schemas and templates.
Your projects hold only data.

## How it works

```
main  ← you only (a PR, or a local merge on your yes)
 └ dev  ← per finished prompt: a few grouped commits and one --no-ff merge commit
    └ feat/login-form  ← one branch per development prompt; prompts run one at a time from a queue
       └ feat/login-api  ← each role's part, in its own worktree under .agents/wt/
```

- You give Architect a development prompt. Architect plans it with you, opens a branch named after the change
  (`feat/login-form`, `fix/login-redirect`) from `dev`, and
  dispatches workers in the background. Each worker works in its own worktree on its own branch.
- Workers split a task into subtasks when that is reasonable: a task with several deliverables or layers (say a
  migration, two endpoints and their tests) becomes 2 to 8 steps in the worker's own `.agents/<role>/subtasks.yaml`,
  each with a "done when" check. The worker does them one at a time, checks and commits each, and keeps the plan
  true (new steps added, unneeded ones skipped with a reason). A single focused change is not split. Architect sees
  the progress on every result ("3/5 subtasks done"), the next run continues unfinished steps, and a worker cannot
  finish with `DONE` while a step of the prompt is still open. Steps run one after another inside the worker's own
  branch and worktree; workers still never start subagents.
- Work lands in the prompt branch only through `merge.py`, which checks path ownership, auto-promotes risky changes
  to `big`, enforces the review gate (big changes need a `reviewed-ok` pinned to a patch-id) and the unreviewed cap,
  and runs the role's tests.
- Branches and commits read like a developer's: `feat/login-form`, "Add login form validation". Prompt numbers and
  role names stay inside `.agents/`; Trio tracks which branch belongs to which prompt and role in git config.
- A finished prompt merges into `dev` as one merge commit named after the change, over a few grouped commits instead
  of every step the roles committed: the plan, then one commit per part of the project that changed (server side,
  user interface, build and deployment), each listing the steps it gathers. That is about 3 to 6 commits per prompt,
  so your GitHub history stays readable. The content is exactly what the prompt branch held. To keep every step's
  commit instead, set `git.prompt_commits: all` in `.agents/trio.yaml`.
- Architect then offers the release: in local-only projects it
  asks "Merge `dev` into `main`?" and merges on your yes; with a GitHub remote it offers to open the `dev` → `main` PR.
  Merging into `main` is your decision. To have local-only projects merge `dev` into `main` after every finished
  prompt without asking, set `git.release: auto` in `.agents/trio.yaml` (default `ask`). The secret scan still runs,
  and if it stops the merge Trio asks as before.
- Architect keeps `.agents/trio.yaml` up to date itself: ownership of product folders, paths, test commands, limits,
  models and dispatch settings are updated with `config.py update` and committed on `dev` as you, and Architect
  mentions each change. Visibility, branch names, the remote, `git.release` and the human-owned paths stay yours.
  Upgrades of `trio.yaml` to a new plugin's format are applied by `/trio:start` itself.
- Hotfixes you commit on `main` are merged into `dev` automatically at the next `/trio:start`.
- Architect can run git itself (commit, merge, rebase, branches, worktrees, push) on everything except `main`. During a
  merge it may edit the conflicted files.
- Every commit, merge and revert Trio makes uses your own git identity (`user.name` / `user.email` from your git
  config), with no author overrides and no trailers, so only you appear as author and committer. If either is not
  set, `/trio:init`, `/trio:start` and the dispatcher stop and ask you to set it (Trio never sets it itself):
  `git config --global user.name "Your Name"` and `git config --global user.email "you@example.com"`. `merge.py` stays
  the gated path for workers and the normal prompt flow.
- Every project is **private** or **public**, and `/trio:init` asks you which each time you set one up
  (`/trio:start` asks once in projects set up before 4.8.0). Private: personal use, no extra rules. Public: published
  on public GitHub, so Trio keeps secrets and personal data out of every commit. It offers the missing secret-file
  lines for `.gitignore`, scans the files already committed, and scans every role's `git commit` and every land,
  prompt merge, release and PR. It looks for private keys, tokens and API keys, passwords, `.env` and credential
  files, personal email addresses and home-folder paths. A finding blocks the step. You allow false positives in
  `.agents/security/allowlist.txt`, and switch a project with
  `python <plugin>/scripts/config.py visibility <private|public>` (only you can).
- Workers run fully automatically (`bypassPermissions`). Plugin hooks are the local guard: they block writes outside a
  role's paths or worktree, git operations on protected branches, force pushes, PR merges, global installs, network
  tools and paths outside the project. Hooks are an early warning, not a wall; CI becomes the binding gate in phase 2.

## Messages

Trio writes to you in a concise, professional style: the outcome first, then plain bold sections. Icons appear only
on items you must not miss: 🔴 **Action needed**, 🟡 **Important**, ⛔ **Blocked**. The format works in the Claude Code
terminal and in chat apps such as Telegram. See [skills/messages/SKILL.md](skills/messages/SKILL.md) for the rules and
a before/after example.

## A quieter session

Claude Code shows every tool call in the session, and a plugin cannot hide them. Trio keeps them few and readable:
Architect narrates each step in one plain sentence, gives every shell call a plain description, and does its
bookkeeping in single script calls (`merge.py open-prompt --record` writes, commits and branches a prompt in one go;
`dispatch.py --attach` hands a spec to a worker without copying files around). Workers run as separate processes, so
their tool calls never appear in your session.

For the quietest view, turn on Claude Code's focus view yourself: run `/focus` (it needs the fullscreen renderer,
`/tui fullscreen`). It shows only your last prompt, a one-line summary of the tool calls and the final answer, and it
stays on across sessions. To make it the default, set `"viewMode": "focus"` in `~/.claude/settings.json`;
`Ctrl+O` opens the full transcript whenever you want the details. `/trio:start` mentions it while focus view is off.

## Requirements (Windows first)

- Git for Windows (Claude Code runs Bash commands in Git Bash)
- Python 3.9+ (`python` or `python3` on PATH; scripts use the standard library only). Hooks start Python through
  `scripts/py.sh`, which prefers `python3`, skips the Windows Store stub and falls back to `python`.
- Claude Code CLI, **signed in** (`claude auth login`). Workers are separate CLI processes and cannot use the Claude
  desktop app's sign-in. If `claude` is not on PATH, Trio finds the desktop app's bundled CLI, or set `TRIO_CLAUDE_BIN`.
- Recommended: Windows long paths enabled (`/trio:init` checks and tells you how)

Run the Architect session from a terminal (`claude` in the project folder). Use the automatic permission mode so
dispatching and merging don't stop for approval: `claude --permission-mode bypassPermissions`.

## Install

```
/plugin marketplace add mvidem-gallery/Trio-agentic-system
/plugin install trio@trio-agentic-system
```

For development, load it straight from a checkout: `claude --plugin-dir C:\path\to\trio`.

## Commands

| Command | What it does |
| :-- | :-- |
| `/trio:init` | Asks whether the project is private or public, then creates `.agents/` (config, role folders, nested `.gitignore`), the `dev` branch and one worktree per role. Checks prerequisites, scans build tools that could look inside `.agents/`. Touches nothing outside `.agents/` (public projects: `.gitignore` lines only on your yes). |
| `/trio:start` | Makes the current session Architect: preflight, migrations, crash recovery, `main` → `dev` sync, digests, human-edit reconciliation, then the Architect routine. |
| `/trio:status` | Read-only overview: versions, open prompt, queue, `dev` vs `main`, worker runs, review backlog, disputes, questions. |
| `/trio:version` | Read-only: installed plugin version, the project's `.agents/` schema and minimum plugin version, whether a migration is due or the plugin is too old, and this release's changelog. |
| `/trio:delete` | Removes Trio from the project (optionally moving the API contract to a product path first). Never touches `main`. |

## Layout

```
.claude-plugin/plugin.json      manifest (+ marketplace.json for installing from this repo)
agents/                         architect, backend, frontend, architect-ops role prompts
skills/                         init, start, status, version, delete, protocol (shared rules), messages (reply format); the last two are not commands
skills/protocol/references/     records.md: changes.yaml, subtasks.yaml, exit.json and corrections templates
hooks/hooks.json                SessionStart, PreToolUse (ownership, shell, tools), Stop (exit check)
scripts/                        all logic, Python standard library only
  trio_lib.py  trio_role.py     shared helpers (mini YAML, schema validation, git), role resolution
  enforce_ownership.py  guard_shell.py  guard_tools.py  validate_exit.py  session_context.py   hooks
  py.sh                         hook launcher: finds Python 3 (python3, else python)
  dispatch.py                   starts a worker as its own headless claude process
  merge.py                      open-prompt, land, close-prompt, sync-main, release, open-pr, ...
  build_digests.py  patch_id.py  migrate.py  scan_tools.py  config.py  queue_cmd.py
  security.py                   private/public visibility, secret and personal-data scan, .gitignore lines
  init_project.py  start.py  status.py  version.py  delete_project.py
schemas/                        trio.yaml, exit.json, changes.yaml, subtasks.yaml, reviews.yaml
templates/agents/               the .agents/ skeleton /trio:init copies
templates/ci/trio.yml           phase-2 CI stub (not used in v1)
tests/                          python -m unittest discover -s tests
```

## Scope of v1

In: the full local loop (init, start, status, delete; worktrees; dispatcher; hooks; local digests; prompt branches,
queue and `--no-ff` merges into `dev`; release offer; local gates in `merge.py`; all record formats).

Out (later phases): commit signing, CI checks and the CI stub, CI codegen, automatic E2E, commit-message footers.

## Development

```
python -m unittest discover -s tests -v
```

The tests build a throwaway repository and run the whole flow (init, prompt, landing with every gate, close, release,
hotfix sync) plus the shell and ownership guards. They do not call Claude.

See [CHANGELOG.md](CHANGELOG.md) for what changed between versions.
