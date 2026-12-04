---
name: init
description: Set up the current project for Trio. Creates .agents/ (config, role folders, nested .gitignore), the dev branch and one git worktree per role. Touches nothing outside .agents/.
disable-model-invocation: true
argument-hint: "[--remote origin] [--ci]"
---

# /trio:init

Set up this project for Trio. Everything Trio creates lives in `.agents/`. Run the steps in order and stop at any
step that needs the human.

Scripts: `${CLAUDE_PLUGIN_ROOT}/scripts`. Arguments given: `$ARGUMENTS`

1. **Prerequisites.** Run `python "${CLAUDE_PLUGIN_ROOT}/scripts/init_project.py" --check`. If Git, Python 3.9+, the
   Claude Code CLI or Git Bash is missing, show the human what to install and stop. If Windows long paths are off,
   show the command the script prints (Trio never changes system settings) and continue only if the human says so.

2. **Repository facts.** Check `git status`, the current branch, `git branch -a` and `git remote -v`.
   - Not a git repository, or a repository with no commits: ask the human before going on; then pass `--git-init`
     and/or `--initial-commit`.
   - Release branch: `main` unless the repository uses another name (ask if unclear; pass `--main <name>`).
   - Remote: Trio is local-only by default. If `$ARGUMENTS` contains `--remote <name>`, or the repository has a GitHub
     remote and the human wants PR offers, pass `--remote <name>`. Otherwise leave it out.
   - `--ci` is a phase-2 feature: tell the human it is not part of v1 yet.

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

5. **Run** `python "${CLAUDE_PLUGIN_ROOT}/scripts/init_project.py" <flags>`. If it prints `NEEDS_CONFIRMATION`, ask the
   human and rerun with the flag it names.

Write every message to the human in the Trio message format (`${CLAUDE_PLUGIN_ROOT}/skills/messages/SKILL.md`).

6. **Report** in a short message (🟢 what was created, 🔴 next steps, 🟡 scan findings): what was created (`.agents/`, `dev`, the four worktrees), the build-tool scan
   findings with their one-line fixes (these are proposals; Trio never edits product configs on its own), the optional
   user-level VS Code snippet, the recommended GitHub settings if a remote is set, and the next step:
   start Claude Code in automatic permission mode (`claude --permission-mode bypassPermissions`) and run `/trio:start`.
