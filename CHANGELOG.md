# Changelog

## 4.12.0 (2026-12-14): workers split their tasks into subtasks

- Backend, Frontend and architect-ops split the task Architect gives them into subtasks when that is reasonable:
  two or more deliverables, more than one module or layer, a big change mixed with other work, or clearly more than
  one commit. A single focused change is not split. New protocol section 12 says how.
- The plan is a tracked record in the worker's own folder: `.agents/<backend|frontend|ops>/subtasks.yaml`, one entry
  per task (`run`, `prompt`, `branch`, `title`) with 2 to 8 subtasks, each with a `done_when` check and a status
  (`todo`, `doing`, `done`, `skipped`, `blocked`). New schema `schemas/subtasks.schema.json`, format in
  `references/records.md`, empty file in the `.agents/` template (older projects get it when a worker first plans).
- Workers commit the plan first, then do one subtask at a time: implement, check `done_when`, run the covering tests,
  mark it `done` in the same commit. Plans stay true: new subtasks are added at the end, unneeded ones are `skipped`
  and waiting ones `blocked`, each with a one-line note. Subtasks never get their own branches and never run in
  parallel; workers still never start subagents.
- The Stop hook checks `subtasks.yaml` (schema, at most 8 subtasks, unique ids, one `doing` at a time, notes on
  `skipped` and `blocked`) and refuses a `DONE` exit while a subtask of the prompt is still open.
- The dispatcher adds the progress to the run record and the result line (`DONE (5/5 subtasks done)`). Worker digests
  list unfinished subtasks from earlier runs to continue first; the Architect digest and `/trio:status` list them per
  role, and Architect writes briefs as outcomes and acceptance criteria and reports progress at that level.
- Role prompts: the worker steps now include planning and working through subtasks. Backend and Frontend no longer
  mention the old `<type>(<scope>): <summary>` commit format, which contradicted protocol §2.
- Tests: record rules, progress for new and continued runs, the Stop hook's `DONE` check, digests and status, and the
  role prompt and protocol text.

## 4.11.0 (2026-12-13): settings and releases without manual steps

- Architect keeps `.agents/trio.yaml` up to date itself. New `config.py update --json <file> [--message ...]`
  validates the change, commits it on `dev` as the human, prints the diff and deletes the scratch JSON file under
  `.agents/runtime/`. It covers ownership of the roles, `paths`, `commands`, `limits`, `models`, `dispatch` and
  `git.prompt_commits`. Architect uses it after the folder structure is approved and whenever a folder, a test
  command or a worker's question needs it, and names each change in its next message. No more
  `! python config.py apply` for these.
- The human's settings stay the human's: `security`, the branch names, `git.remote`, `git.release`, `worktrees`,
  `ownership.human`, `schema_version` and `plugin_min_version`. `update` refuses them (exit 3) and Architect proposes
  them as before (`propose` / `apply`). `update` also refuses while the human has uncommitted edits in `trio.yaml`,
  and workers cannot run it (the script and the shell guard both refuse).
- Migrations of `trio.yaml` are applied by `/trio:start` on its own and committed on `dev`; the preflight prints
  `SETTINGS_UPGRADED` instead of stopping with `MIGRATION_NEEDED`. `--apply-migration` is still accepted.
- New setting `git.release`: `ask` (default, also when the key is missing) keeps the "Merge `dev` into `main`?"
  question. `auto` makes `close-prompt` in local-only projects merge `dev` into `main` right after the prompt's merge,
  with the secret scan; if anything stops it, Trio asks as before. With a GitHub remote Trio still only offers the PR.
  Only the human sets it. Added to the schema, the default `trio.yaml` and its comments.
- Tests: Architect's update (diff, commit, identity, scratch file, no-op), refused human settings, workers refused,
  uncommitted human edits kept, migrations applied and committed, and the automatic release.

## 4.10.0 (2026-12-07): fewer commits per prompt

- A finished prompt now reaches `dev` as about 3 to 6 commits instead of every step each role committed.
  `merge.py close-prompt` rewrites the prompt branch, after its gates and tests pass and just before the merge, as one
  commit per part of the project that changed, in this order: the plan and records, the server side, the user
  interface, build and deployment, then any other files. Then comes the usual `--no-ff` merge commit named after the
  change. A part with one step keeps that step's message; otherwise the subject is "<change>: <part>" and the body
  lists the steps it gathers. The plan commit is "Plan the change to <change>".
- Grouping uses git plumbing (a temporary index, `commit-tree`), never touches a checkout, and only applies when the
  final tree is identical to the prompt branch's; otherwise the branch is merged as it was. A prompt branch that is
  checked out somewhere, or already has no more commits than parts, is left alone. The grouped commits carry the
  human's own git identity and no trailers, like every Trio commit. An intermediate "merge dev into the prompt branch"
  commit disappears in the grouping.
- New setting `git.prompt_commits`: `grouped` (default, also when the key is missing) or `all` to keep every step's
  commit. Added to the schema, the default `trio.yaml` and its comments.
- Roles still commit after every step; the role prompts and protocol say the steps are grouped at close.
- Tests: the end-to-end flow checks the grouped commits on `dev`; new tests cover the order and messages of groups,
  an unchanged final tree, identity and trailers, deletions, a checked-out branch left alone, and the setting.

## 4.9.0 (2026-12-06): quieter sessions

- Architect narrates the work at the level of the task: one plain sentence per step ("Opening the prompt and its
  branch.", "Backend finished the login API; tests pass."), plain descriptions on shell calls, no paths, script names
  or ids unless asked. New section "Showing progress" in the Architect role prompt; the message style points to it.
- Bookkeeping takes one call per step. `merge.py open-prompt "<title>" --record <file>` takes the next number,
  creates the branch, writes the prompt record with its header (`Status`, the real `Branch`, `Opened`) and commits
  it; the record body comes from a scratch file under `.agents/runtime/`. The old `next-number`, write, commit and
  `open-prompt NNNN` sequence still works.
- `dispatch.py --attach <file>` (repeatable) copies a spec or design note next to the worker's brief and lists it
  there, replacing hand-made `mkdir` / `cp` steps.
- `/trio:start` reads Claude Code's `viewMode` setting (never writes it) and, while focus view is off, adds a one-line
  tip to the startup message: `/focus` shows only the prompt, a one-line tool summary and the final answer. A
  plugin cannot hide Claude Code's tool calls itself; the README section "A quieter session" explains the options.
- Tests: one-step prompt opening (number, branch, header, commit, scratch file removed), attaching files to a
  worker brief, and the focus-view tip.

## 4.8.0 (2026-12-06): private and public projects

- `/trio:init` asks every time whether the project is **private** (personal use, no extra rules) or **public**
  (published on public GitHub). The answer is `security.visibility` in `.agents/trio.yaml`, which only the human
  changes: `python <plugin>/scripts/config.py visibility <private|public>`. `init_project.py` stops with
  `NEEDS_CONFIRMATION visibility` (exit 4) until `--visibility` is given. Projects set up before 4.8.0 are asked once
  at `/trio:start` (`VISIBILITY_NOT_SET`, exit 6; rerun with `--set-visibility`).
- Public projects keep secrets and personal data out of every commit. New `scripts/security.py` finds private keys,
  AWS, GitHub, GitLab, Slack, Stripe, Google, npm and AI provider keys, JWTs, passwords in URLs, hard-coded
  passwords and tokens, personal email addresses and home-folder paths, plus files that must not be committed
  (`.env`, `id_rsa`, `*.pem`, `*.p12`, `credentials.json`, `.npmrc`, `*.tfstate`, ...). Placeholders, environment
  lookups, `example.com` addresses and `.env.example` pass. Findings are shown redacted.
- The scan blocks: the shell guard on every role's `git commit` (staged, unstaged and untracked files), and
  `merge.py land`, `commit-records`, `close-prompt`, `release` and `open-pr`. Ranges are scanned commit by commit,
  so a secret added and removed again is still caught. Private projects are not scanned.
- False positives are allowed only by the human, in `.agents/security/allowlist.txt` on `dev`
  (`<path glob> [<rule id>]` or `match: <exact value>`).
- For public projects `/trio:init` and `/trio:start` propose the missing `.gitignore` lines (`.env`, `.env.*`,
  `!.env.example`, key files, `credentials.json`, `*.tfstate`, `.netrc`); on the human's yes
  `security.py gitignore --write` commits them on `dev` as the human. `/trio:init` also scans the files already
  committed and warns that removing a secret does not remove it from history.
- Every role's session context states the visibility; the protocol has a new §11 "Public projects", and the
  Architect review checks for secrets. `/trio:status` shows the visibility.
- Tests: scanner rules, placeholders and allowlist; init asking and storing the choice; the shell guard refusing a
  commit; a secret in a branch's history blocking the merge; release blocked until the human allows a false
  positive; private projects unscanned; `/trio:start` asking in older projects and refusing to change an existing
  choice.

## 4.7.0 (2026-12-06): professional message style

- The `messages` skill is now a style guide, not a block format: messages open with the outcome in one sentence, use
  plain bold section headings (**Changes**, **Next steps**, **Notes**) and a neutral, precise tone without filler.
- Icons are kept for items the human must not miss: 🔴 **Action needed**, 🟡 **Important**, ⛔ **Blocked**. 🟢 Done and
  ⚪ Info are gone, and no other emoji are allowed, including on headings, list items and UI button names.
- Output templates in `/trio:start`, `/trio:status`, `/trio:version`, `/trio:init`, `/trio:delete` and the Architect
  role prompt follow the new style; the `/trio:version` evals check for it.

## 4.6.0 (2026-12-06): commits under your own git identity

- Every commit, merge and revert Trio makes in a project now carries your own git identity, `user.name` and
  `user.email` from your git config, as author and committer. The per-role identities (`trio-<role>`) are gone,
  and so is the hook that rewrote Architect's git commands to use one. Only you show up as a contributor.
- Trio never sets an identity itself. It does not pass `--author` or identity variables, does not write `user.*`
  config, and strips inherited `GIT_AUTHOR_*` / `GIT_COMMITTER_*` / `EMAIL` variables from its own git calls and
  from worker processes.
- New preflight: `/trio:init`, `/trio:start`, the dispatcher and every committing `merge.py` command (plus
  `config.py apply` and `/trio:delete`) stop with exit code 5 when `user.name` or `user.email` is missing or the
  email is not an address. The message gives the two `git config --global` commands to run in PowerShell.
- No trailers or attribution lines in commit messages. Workers start with Claude Code's commit and PR attribution
  turned off. The shell guard refuses author overrides, `-c user.*`, sign-offs, `--trailer` and attribution lines
  for every role, Architect included. `merge.py land` and `commit-records` refuse commits with another author or
  committer, or whose message ends in trailers.
- The digest still lists human commits for reconciliation. Trio now tells its own merges and reverts on `main`
  and `dev` apart by recording them in `.agents/runtime/trio-commits.txt` (local, never in the commit) instead of
  by author name. Older commits under `trio-<role>` names are still skipped.
- Tests: a scan of the plugin fails on any author override, identity variable, bot address or trailer. Other new
  tests check that the preflight blocks without an identity and passes with one, that Trio's git ignores inherited
  identity variables, that worker attribution is off, and that every commit in the end-to-end flow is the human's.
  The suite no longer reads the machine's global git config.

## 4.5.0 (2026-12-06): /trio:version

- New `/trio:version` command (read-only): the installed plugin version, the `.agents/` schema it supports, the
  project's schema and `plugin_min_version`, a verdict (`OK`, `MIGRATION_NEEDED`, `PLUGIN_TOO_OLD`, `NOT_A_PROJECT`,
  `CONFIG_ERROR`) and a summary of this release's changelog entry. It reports only: migrations still go through
  `/trio:start`, plugin updates through `/plugin`.
- `scripts/version.py` does the work, standard library only, and prints UTF-8 so a Windows console can show the changelog.
- `skills/version/evals/` holds three test cases (project fits, plugin older than the project, folder not a Trio
  project). With the skill, runs passed 14 of 14 checks; without it, about 72% (version facts right, Trio message
  format and changelog coverage missing).
- README, `/trio:status` and the messages skill link to the new command.

## 4.4.0 (2026-12-05): branches and commits named after the change

- Branches describe the change, like a developer's: the prompt branch is `<type>/<what-changes>` (`feat/login-form`,
  `fix/login-redirect`), derived from the prompt title or given with `merge.py open-prompt --branch`. Worker branches
  take the prompt branch's type and the dispatch title (`--title "login API"` → `feat/login-api`). Architect's records
  branches are `<prompt branch>-notes` and `docs/planning-notes` between prompts.
- No prompt numbers, role names or other Trio terms in branch names. Which prompt and role a branch belongs to is kept
  in the repository's git config (`branch.<name>.trio-task`, `branch.<name>.trio-role`), which git deletes and renames
  together with the branch. A user's own branches are never treated as Trio's.
- Names are slugified, at most 40 characters after the type, checked with `git check-ref-format`, and made unique:
  `-2`, `-3`, ... when the name (or a folder/file clash like `fix` vs `fix/x`) exists locally or on the remote,
  compared case-insensitively.
- The merge commit on `dev` is the prompt record's title (`Add login form validation`), with the summary as its body;
  no more `Prompt NNNN:` prefix. Release titles and PR bodies list those titles (`Release: Add login form validation`)
  instead of prompt numbers; merges that only brought `main` into `dev` are left out.
- Commit messages are one imperative sentence with no type prefix or Trio terms (protocol §2). Trio's own commits
  follow it: `Set up Trio in .agents/ (plugin 4.4.0)`, `Update Trio settings (.agents/trio.yaml)`, `Remove Trio (.agents/)`.
- A branch a worker creates itself in its own worktree (e.g. a fix after a flagged review) is registered as that
  worker's by `merge.py land`. The shell guard now tells branches apart by that bookkeeping instead of name prefixes.
- Projects with branches from earlier versions keep working: `prompt/NNNN-*` and `work/NNNN/<role>/*` branches are
  adopted on first sight and finish under their old names; new ones use the new names.
- `git.prompt_prefix` and `git.work_prefix` in `trio.yaml` are no longer used (still accepted).

## 4.3.0 (2026-12-04): PluginEval fixes

- Hooks start Python through `scripts/py.sh`: `python3` first (the Windows Store stub is skipped), then `python`.
  Machines with only `python3` no longer lose ownership enforcement. Exit codes pass through, so exit 2 still blocks.
  Checked live on Windows (Claude Code 2.1.335): the SessionStart hook runs through the launcher.
- `.gitattributes` keeps `*.sh` at LF.
- Skills tell the model to use `python3` where `python` is missing, and to show the output and stop on a non-zero exit.
- `/trio:start`, `/trio:status`, `/trio:init`, `/trio:delete` now have Usage, Input, Steps, Output format (a message
  template), Troubleshooting and Related sections, and "Use when ..." trigger text.
  - start: a table of preflight results and what to do with each, and the exact model line the preflight prints.
  - init: offers `--repair` when Trio is already set up; tables for exit codes and `NEEDS_CONFIRMATION` reasons.
  - delete: `--archive` and `--delete-dev` in the arguments pre-answer their questions but stay in the final list;
    any decline stops with nothing deleted.
  - status: flagged items (disputes, human questions, review caps) first.
- protocol: the `changes.yaml`, `exit.json` and corrections templates moved to `skills/protocol/references/records.md`.
  Workers still get them: the SessionStart hook appends the file to the injected protocol.
- protocol and messages descriptions say when they auto-load.
- Agents use a `tools:` allowlist instead of `disallowedTools:`. Workers: Read, Write, Edit, MultiEdit, NotebookEdit,
  Glob, Grep, Bash, PowerShell, WebFetch, WebSearch, TodoWrite, ToolSearch, Skill (no Agent, Task, SendMessage, and
  no MCP tools). Architect adds Agent. `dispatch.py` still passes `--disallowedTools Agent Task SendMessage`.
- PluginEval 0.1.6 static score: 47.2 (no badge, 4 flags) → 77.7 (Silver, 0 flags).

## 4.2.0 (2026-12-04): structured messages

- New `messages` skill (not a command): every message Trio sends the human is a stack of labelled blocks,
  🟢 **Done**, 🔴 **Action needed**, 🟡 **Important**, ⚪ **Info**, ⛔ **Blocked**, one thing per block, with a one-line
  headline each. Markers label blocks only; text is never coloured. Labels follow the human's language.
- Uses only bold, inline code, code blocks and numbered lists (no tables or headings), so it reads the same in the
  Claude Code terminal and in Telegram.
- Architect's role prompt and `/trio:start`, `/trio:status`, `/trio:init`, `/trio:delete` now use the format; the
  release offer is always its own 🔴 block, separate from the result and from post-release steps.

## 4.1.0 (2026-12-01): Architect runs git directly

- Architect may now commit, merge, rebase, cherry-pick, revert, reset, stash, create/switch/delete branches, manage
  worktrees and push (non-force) on `dev`, prompt branches, its records branch and temporary worktrees.
- Still blocked for Architect: anything that changes `main` (checkout, commit, merge, reset, push, branch or ref moves),
  force pushes and `push --all`/`--mirror`, tag deletion, git config writes, git state changes inside workers'
  worktrees, `gh pr merge` and PR approvals. `main` still changes only via `merge.py release --yes` or the PR, after
  the human's yes.
- Architect's commit-making git commands are rewritten by the shell hook (`updatedInput`) to run as
  `trio-architect`, so reconciliation and the merge gates keep telling Trio commits from human ones. In
  `bypassPermissions` the hook allows the rewritten command; in other modes it asks the human.
- During a merge, rebase, cherry-pick or revert, Architect may edit the conflicted files (only those, only while it is
  in progress), even when another role owns them. Human-owned files stay blocked.
- Trade-off: direct merges by Architect skip `merge.py`'s local gates (ownership, classify-check, review pinning,
  cap, tests). The role prompt tells Architect to prefer `merge.py` and to check the same things when it merges itself.
- Verified live (Claude Code 2.1.325, headless, `bypassPermissions`): the rewritten commit was authored by
  `trio-architect`, and `git switch main` was blocked.

## 4.0.0 (2026-12-01): first Claude Code release (v1 scope)

First version of Trio as a Claude Code plugin, built from the Trio v4 spec (Claude Code edition).

- Plugin skeleton: manifest, four role agents (`architect`, `backend`, `frontend`, `architect-ops`), shared `protocol`
  skill, `/trio:init`, `/trio:start`, `/trio:status`, `/trio:delete`.
- Everything Trio keeps in a project lives under `.agents/`, including the API contract (`.agents/contracts/`).
- Hooks: path ownership (`Write|Edit|MultiEdit|NotebookEdit`), shell guard (`Bash|PowerShell`), tool guard
  (`Agent|Task|SendMessage`), Stop-time exit validation, SessionStart context injection. All hooks do nothing outside a
  Trio project.
- Workers run as separate headless `claude -p --agent trio:<role>` processes in their own worktrees under
  `.agents/wt/`, with per-process git identity and settings, auto-memory off, and the whole process tree ended on exit.
- Branch model: `main` ← `dev` ← `prompt/NNNN-*` ← `work/NNNN/<role>/*`; one prompt at a time with a queue;
  `--no-ff` merge per prompt into `dev`; release offer (local merge on yes, or `dev` → `main` PR with a GitHub remote);
  automatic `main` → `dev` sync for hotfixes.
- Local gates in `merge.py`: ownership per commit, classify-check auto-promotion, big-change review gate pinned to a
  path-filtered patch-id, unreviewed cap, role test commands.
- Windows first: Python standard library only, `python` (not `python3`), case-insensitive path checks, LF writes,
  consistent `core.autocrlf` in Trio's own checkouts, long paths on.

### Verified against Claude Code 2.1.325

- Plugin layout, `${CLAUDE_PLUGIN_ROOT}`, `hooks/hooks.json` with a top-level `hooks` key, exec-form hook commands.
- Hook input fields and exit-code-2 blocking for `PreToolUse` and `Stop`; SessionStart `additionalContext`.
- Subagent tool is `Agent` (formerly `Task`, both matched); `SendMessage`.
- CLI flags: `-p`, `--agent <plugin>:<agent>`, `--model`, `--permission-mode bypassPermissions`,
  `--output-format stream-json`, `--disallowedTools`, `--plugin-dir`.
- Auto-memory off per process: `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`.
- Skill frontmatter `model:` applies to the turn the skill runs in; skills can read `${CLAUDE_SESSION_ID}`.
- Hook commands run in Git Bash on Windows when it is installed.
- Live run (headless `claude -p --agent trio:backend --permission-mode bypassPermissions --plugin-dir`): plugin hooks
  fire in headless runs and `PreToolUse` exit 2 still blocks under `bypassPermissions` (ownership and shell guards both
  blocked); the worker committed as `trio-backend`, landed through `merge.py land` and wrote a valid `exit.json`.
- `CLAUDE_CODE_SIMPLE` (set by some hosts) means `--bare`, which skips plugin hooks, so the dispatcher strips it and
  other host session variables from workers.
