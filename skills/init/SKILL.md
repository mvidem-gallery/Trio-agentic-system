---
name: init
description: Set up the current project for Trio. Asks whether the project is private or public, then creates .agents/ (config, role folders, nested .gitignore), the dev branch and one git worktree per role. Touches nothing outside .agents/ unless the human approves .gitignore lines for a public project. Use when setting up Trio in a new or existing repository, or when repairing missing Trio worktrees.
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
- `--repair`: Trio is already set up; only recreate missing worktrees (go straight to step 6 with `--repair`).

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

3. **Visibility.** Always ask the human, every time a project is set up, and wait for the answer:

   > Is this project **private** (only for you: no extra rules) or **public** (published on public GitHub: Trio
   > keeps secrets and personal data out of every commit)?

   Pass the answer as `--visibility private` or `--visibility public`. Never pick it yourself, even when the
   repository has a public remote. It is stored in `.agents/trio.yaml` (`security.visibility`), which only the human
   changes later, with `python "${CLAUDE_PLUGIN_ROOT}/scripts/config.py" visibility <private|public>`.

   What public means: no private keys, tokens, passwords, `.env` files, credential files, personal email addresses
   or home-folder paths in any commit. Every role's `git commit` and every land, merge and release is scanned; a
   finding blocks it until it is removed or the human allows it in `.agents/security/allowlist.txt`.

4. **Product paths.** If there is already an approved plan or an existing codebase, propose ownership globs, product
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

5. **Root checkout.** Trio projects are worked from `dev`; `main` only receives releases. If the root is on `main`, ask
   the human whether to switch it to `dev` (recommended) and pass `--switch-root` on yes.

6. **Run** the setup with the flags gathered above:

   ```bash
   python "${CLAUDE_PLUGIN_ROOT}/scripts/init_project.py" <flags>
   ```

   Handle its exit code:

   | Exit code | Meaning | What to do |
   | :-- | :-- | :-- |
   | 0 | Set up (or already set up) | Report (step 8). If it says Trio is already initialized, offer `--repair`. |
   | 3 | Prerequisites missing | Show the output as printed and stop. |
   | 4 | `NEEDS_CONFIRMATION <reason>` | Ask the human; on yes, rerun with the flag in the table below. |
   | 5 | `STOP: Trio commits with your own git identity ...` (`user.name` or `user.email` not set) | Show the two `git config --global` commands it prints and stop. Never set them yourself: Trio commits only as the human's own identity. |
   | 1 | Anything else (not the repository root, invalid config, unknown remote, branch missing) | Show the output as printed and stop. |

   | `NEEDS_CONFIRMATION` reason | Flag to pass on the rerun |
   | :-- | :-- |
   | `visibility` (no `--visibility` given) | ask the step 3 question, then `--visibility <answer>` |
   | `git-init` (folder is not a git repository) | `--git-init` |
   | `initial-commit` (repository has no commits) | `--initial-commit` |

7. **Public projects only.** The output may contain:
   - `GITIGNORE_PROPOSAL: ...`: the root `.gitignore` does not ignore common secret files yet. Show the listed lines
     and ask whether to add them. On yes, run the command printed below it
     (`python "${CLAUDE_PLUGIN_ROOT}/scripts/security.py" gitignore --write`): it appends the lines and commits
     `.gitignore` on `dev` as the human. On no, leave `.gitignore` alone.
   - `SECRETS_FOUND: ...`: files already committed contain secrets or personal data. Show the list. Tell the human
     that deleting them now does not remove them from git history, and that any real secret must be rotated before
     the repository is published.

8. **Report** in the output format below: what was created (`.agents/`, `dev`, the four worktrees), the build-tool
   scan findings with their one-line fixes (these are proposals; Trio never edits product configs on its own), the
   optional user-level VS Code snippet, the recommended GitHub settings if a remote is set, and the next step:
   start Claude Code in automatic permission mode (`claude --permission-mode bypassPermissions`) and run `/trio:start`.

## Output format

Use the Trio message style (`${CLAUDE_PLUGIN_ROOT}/skills/messages/SKILL.md`). Leave out any part with nothing in it.

```text
Trio is set up on `dev` as a <private|public> project: `.agents/` is committed and 4 worktrees are
created<, pushed to <remote>>.

🟡 **Important**: Public project   (public only)
Every commit and merge is scanned for secrets and personal data, and findings block it. <.gitignore result>

⛔ **Blocked**: <n> secret(s) already in committed files   (only if SECRETS_FOUND)
1. <path:line>: <what>
Rotate real secrets before publishing: removing them now does not remove them from history.

🔴 **Action needed (1/2)**: Switch the root checkout to `dev`   (only if it is still on main)
! git switch dev

🔴 **Action needed (2/2)**: Start Trio
Restart Claude Code in this folder in automatic permission mode, then run /trio:start:
claude --permission-mode bypassPermissions

🟡 **Important**: Build-tool scan found <n> issue(s)
1. <finding>: <one-line fix>

**Notes**
Optional VS Code settings and recommended GitHub settings: <short pointers>
```

## Troubleshooting

- **`Run init at the repository root`:** `cd` to the folder the message names and run `/trio:init` again.
- **`Branch 'main' does not exist`:** the release branch has another name; rerun with `--main <name>`.
- **A worktree folder was deleted by hand:** run `/trio:init --repair`.

## Related

- [/trio:start](../start/SKILL.md) (skills/start) is the next step after init.
- [/trio:status](../status/SKILL.md) (skills/status) shows the project's state at any time.
- [/trio:delete](../delete/SKILL.md) (skills/delete) undoes init.
