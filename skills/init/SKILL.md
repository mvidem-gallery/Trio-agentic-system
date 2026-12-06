---
name: init
description: Set up the current project for Trio. Creates .agents/ (config, role folders, nested .gitignore), the dev branch and one git worktree per role. Touches nothing outside .agents/. Use when setting up Trio in a new or existing repository, or when repairing missing Trio worktrees.
disable-model-invocation: true
argument-hint: "[--remote origin] [--ci] [--repair]"
---

# /trio:init

Set up this project for Trio. Everything Trio creates lives in `.agents/`. Run the steps in order and stop at any
step that needs the human.

## Usage

```text
/trio:init
/trio:init --remote origin
/trio:init --repair
```

## Input

`$ARGUMENTS` may hold:

- `--remote <name>`: offer pull requests to this GitHub remote instead of local-only releases.
- `--ci`: a phase-2 feature; tell the human it is not part of v1 yet.
- `--repair`: Trio is already set up; only recreate missing worktrees (go straight to step 5 with `--repair`).

Scripts: `${CLAUDE_PLUGIN_ROOT}/scripts`. Commands below use `python`; if `python` is not found or is Python 2, run
the same command with `python3`.

## Steps

1. **Prerequisites.** Run:

   ```bash
   python "${CLAUDE_PLUGIN_ROOT}/scripts/init_project.py" --check
   ```

   If Git, Python 3.9+, the Claude Code CLI or Git Bash is missing (exit code 3), show the human what to install and
   stop. If Windows long paths are off, show the command the script prints (Trio never changes system settings) and
   continue only if the human says so.

2. **Repository facts.** Check `git status`, the current branch, `git branch -a` and `git remote -v`.
   - Already set up (`.agents/trio.yaml` exists on `dev`): tell the human and offer `--repair`, which only recreates
     missing worktrees. Do not run a full init again.
   - Not a git repository, or a repository with no commits: ask the human before going on; then pass `--git-init`
     and/or `--initial-commit`.
   - Release branch: `main` unless the repository uses another name (ask if unclear; pass `--main <name>`).
   - Remote: Trio is local-only by default. If `$ARGUMENTS` contains `--remote <name>`, or the repository has a GitHub
     remote and the human wants PR offers, pass `--remote <name>`. Otherwise leave it out.

3. **Product paths.** If there is already an approved plan or an existing codebase, propose ownership globs, product
   paths and test commands, and confirm them with the human. Write them as JSON to a temporary file outside the
   project (for example in your scratchpad) and pass `--config-json <file>`:

   ```json
   {"ownership": {"backend": [".agents/backend/**", ".agents/contracts/**", "server/**", "packages/api-client/**"],
                  "frontend": [".agents/frontend/**", "web/**", "tests/contract/frontend/**"],
                  "architect-ops": [".agents/ops/**", "infra/**", ".github/**", ".env.example", "tests/e2e/**"]},
    "paths": {"api_client": "packages/api-client", "e2e": "tests/e2e", "contract_tests": "tests/contract/frontend"},
    "commands": {"backend_test": "npm --prefix server test", "frontend_test": "npm --prefix web test", "e2e": "npm run e2e"}}
   ```

   Keep the `.agents/...` globs first in each list. For a brand-new project, skip this: Architect fills them after the
   first plan is approved.

4. **Root checkout.** Trio projects are worked from `dev`; `main` only receives releases. If the root is on `main`, ask
   the human whether to switch it to `dev` (recommended) and pass `--switch-root` on yes.

5. **Run** the setup with the flags gathered above:

   ```bash
   python "${CLAUDE_PLUGIN_ROOT}/scripts/init_project.py" <flags>
   ```

   Handle its exit code:

   | Exit code | Meaning | What to do |
   | :-- | :-- | :-- |
   | 0 | Set up (or already set up) | Report (step 6). If it says Trio is already initialized, offer `--repair`. |
   | 3 | Prerequisites missing | Show the output as printed and stop. |
   | 4 | `NEEDS_CONFIRMATION <reason>` | Ask the human; on yes, rerun with the flag in the table below. |
   | 5 | `STOP: Trio commits with your own git identity ...` (`user.name` or `user.email` not set) | Show the two `git config --global` commands it prints and stop. Never set them yourself: Trio commits only as the human's own identity. |
   | 1 | Anything else (not the repository root, invalid config, unknown remote, branch missing) | Show the output as printed and stop. |

   | `NEEDS_CONFIRMATION` reason | Flag to pass on the rerun |
   | :-- | :-- |
   | `git-init` (folder is not a git repository) | `--git-init` |
   | `initial-commit` (repository has no commits) | `--initial-commit` |

6. **Report** in the output format below: what was created (`.agents/`, `dev`, the four worktrees), the build-tool
   scan findings with their one-line fixes (these are proposals; Trio never edits product configs on its own), the
   optional user-level VS Code snippet, the recommended GitHub settings if a remote is set, and the next step:
   start Claude Code in automatic permission mode (`claude --permission-mode bypassPermissions`) and run `/trio:start`.

## Output format

Use the Trio message format (`${CLAUDE_PLUGIN_ROOT}/skills/messages/SKILL.md`). Leave out any block with nothing in it.

```text
🟢 **Done**: Trio is set up on `dev`: `.agents/` committed, 4 worktrees created<, pushed to <remote>>.

🔴 **Action needed (1/2)**: Switch the root checkout to `dev`   (only if it is still on main)
! git switch dev

🔴 **Action needed (2/2)**: Start Trio
Restart Claude Code in this folder in automatic permission mode, then run /trio:start:
claude --permission-mode bypassPermissions

🟡 **Important**: Build-tool scan found <n> issue(s)
1. <finding>: <one-line fix>

⚪ **Info**: Optional VS Code settings and recommended GitHub settings: <short pointers>
```

## Troubleshooting

- **`Run init at the repository root`:** `cd` to the folder the message names and run `/trio:init` again.
- **`Branch 'main' does not exist`:** the release branch has another name; rerun with `--main <name>`.
- **A worktree folder was deleted by hand:** run `/trio:init --repair`.

## Related

- [/trio:start](../start/SKILL.md) (skills/start) is the next step after init.
- [/trio:status](../status/SKILL.md) (skills/status) shows the project's state at any time.
- [/trio:delete](../delete/SKILL.md) (skills/delete) undoes init.
