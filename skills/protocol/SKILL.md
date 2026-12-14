---
name: protocol
description: Shared Trio rules every role follows (ownership, branches, exit signals, change classification, record formats, disputes, corrections, questions, proposals). Auto-loads when a Trio worker starts or when /trio:start runs; not a user command.
user-invocable: false
---

# Trio protocol (v4)

Trio is three stateless roles on one git repository: **Architect**, **Backend**, **Frontend**, plus **architect-ops**
for infra and E2E. All durable state lives in tracked files under `.agents/`. Conversation history is not memory:
if it is not committed, it did not happen.

Scripts live in the plugin's `scripts/` folder (the path is given at session start). Call them with `python` (`python3` where `python` is missing or is Python 2).

## 1. One writer per path

`.agents/trio.yaml` → `ownership` decides who may write each path (first matching glob wins). Hooks block
writes to paths you do not own, writes outside your worktree, and human-owned paths
(`.agents/trio.yaml`, `.agents/security/**`, `.agents/ci/**`, `.github/workflows/trio.yml`).
Architect keeps `trio.yaml`'s ownership globs, paths, commands, limits, models and dispatch settings up to date with
`config.py update`, which commits the change on `dev`; workers ask Architect for such a change (§9).

| Role | Writes |
| :-- | :-- |
| Architect | `.agents/architect/**` (in its worktree), `.agents/runtime/**` and `.agents/queue.yaml` (project root) |
| Backend | `.agents/backend/**`, `.agents/contracts/**`, its product paths (server, API client until phase 3) |
| Frontend | `.agents/frontend/**`, its product paths (web, consumer contract tests) |
| architect-ops | `.agents/ops/**`, infra, `.github/**` except the Trio stub, `.env.example`, E2E |
| Human | `trio.yaml` (by hand), `security/`, `ci/`, direct hotfixes on `main` |

- Never edit another role's file. Log a **correction request** in your own `corrections.md` instead (§8).
- Ambiguous ownership: the role whose code would change more asks Architect for a ruling (question draft).
- Secrets are never committed. `.env.example` holds names only. In a public project the rules in §11 apply.
- Hooks are an early warning, not a wall. Do not try to get around them through the shell: that is a protocol violation
  even when it works.

## 2. Branches

```
main  ← human only (PR or local merge on the human's yes; git.release: auto merges after each prompt)
 └ dev  ← one --no-ff merge per finished prompt (Architect)
    └ prompt branch, e.g. feat/login-form  ← workers land through merge.py land; Architect may also merge directly
       └ role branch, e.g. feat/login-api   ← that role only, in its own worktree
```

- Branch names describe the change the way a developer would name it: `<type>/<what-changes>`, type ∈ feat | fix |
  refactor | perf | docs | test | chore, lowercase words joined by `-`. Never put prompt numbers, entry ids, role names
  or other Trio terms in a branch name. Trio records which prompt and role a branch belongs to in git config, not in
  the name. `merge.py open-prompt` and `dispatch.py` name the branches and add `-2`, `-3` when a name is taken.

- Workers work only in their worktree (`.agents/wt/<be|fe|ops>`) on the work branch the dispatcher checked out.
- If you need a new branch (a fix after a flagged review), create it in your worktree from the prompt branch with a
  name of the same kind (`fix/order-total-rounding`); `merge.py land` registers it as yours.
- Workers never check out, commit to, merge into, rebase, reset or push `main`, `dev` or a prompt branch;
  `merge.py land` does that for them.
- Architect may run git directly on `dev`, prompt branches and its own records branch (commit, merge, rebase,
  branch, worktree, push). Nobody but the human touches `main`, and nobody force-pushes.
- Commit messages: one short imperative sentence saying what the commit changes, capitalized, no trailing period:
  `Add login form validation`, `Record the orders API change`. No type prefixes, prompt numbers, entry ids
  (`be-0042`), role names or other Trio terms. Every completed step ends with a commit. Commit freely: when the
  prompt closes, `merge.py close-prompt` groups the steps into a few commits (one per part of the project) before
  the merge into `dev`, so step commits never reach the shared history one by one.
- Identity: commits use the human's own git identity from their git config, nothing else. Never pass `--author`,
  `-c user.*`, `GIT_AUTHOR_*` / `GIT_COMMITTER_*`, never run `git config user.*`, never sign off (`-s`), and never
  add trailers or attribution lines (co-author, sign-off, "generated with") to a message. `merge.py land` refuses a
  commit with another author or committer, or one whose message ends in trailers.

## 3. Landing your work (workers)

When a step is done and committed:

1. Update your `changes.yaml` entry (status `merged` if you are about to land it) and commit.
2. Run `python <scripts>/merge.py land`. It rebases your branch on the prompt branch, runs your test command and the
   gates (ownership, classify-check, big-change review gate, unreviewed cap), then fast-forwards the prompt branch.
3. If it prints `REFUSED`, read the reason:
   - `AWAITING_REVIEW` / `AUTO-PROMOTED TO BIG`: make sure the entry is `class: big`, commit, and exit with
     state `AWAITING_REVIEW`.
   - tests failed or conflicts: fix on your branch and try again.
   - register an entry: add a `medium` (or `big`) entry for this branch, commit, retry.

## 4. Change classification

Register every **big** and **medium** change in your own `changes.yaml`. Choose the higher tier when unsure.

- **big** (reviewed before landing): new feature area or module; DB schema or migration; contract change;
  cross-cutting concern (auth, routing guards, global state, error handling, deployment shape); security-sensitive surface.
- **medium** (landed when tests pass, reviewed before the prompt reaches `dev`): other non-trivial changes. Give one
  line in `why_safe` saying why it is non-breaking and non-structural.
- **trivial** (no entry): typos, styling, docs, internal test fixes with zero runtime, state or contract impact.

`merge.py land` auto-promotes to big when the diff touches the contract, migrations, auth/security/guards, dependency
manifests or lockfiles, exceeds `limits.big_lines` / `limits.big_files`, or claims trivial while changing runtime source.

The `changes.yaml` entry format is in [records](references/records.md).

## 5. Contract first (features with API changes)

1. Backend changes `.agents/contracts/openapi.yaml` on its own branch, registers it **big**, exits `AWAITING_REVIEW`.
2. After `reviewed-ok`, Backend regenerates the API client in the same change (v1) and lands it.
3. Architect records the prompt-branch commit with the client as `approved_contract_sha` in `reviews.yaml`.
4. Frontend builds against the client at `approved_contract_sha`; Backend implements the server on a separate branch.

## 6. Exit signal (workers)

Every run ends by writing `<worktree>/.agents/runtime/exit.json` (git-ignored) with a clean working tree. The Stop hook
refuses to let you stop otherwise. The fields are in [records](references/records.md).

`state`: `DONE` (landed into the prompt branch) · `AWAITING_REVIEW` (big change ready, or cap reached) ·
`BLOCKED_HUMAN` (only work depending on an open human question remains) · `BLOCKED_DISPUTE` (waiting on a ruling) ·
`FAILED` (unrecoverable build or test error).

## 7. Disputes (single writer each)

- Frontend raises in `frontend/disputes.md`:
  ```
  ## D-0003: Orders list needs pagination
  Status: disputed
  Needed: ...  Current: ...  Impact: ...
  ```
- Backend answers with the same id in `backend/disputes.md` (`Decision: accept` or `Decision: keep` + rationale). It may
  not ignore a dispute; the digest lists it until answered.
- Architect rules in `architect/rulings.md`:
  ```
  ## R-0002: accept
  Dispute: D-0003
  Affects: backend, frontend
  Ruling: ...
  ```
- While a dispute is open, Frontend keeps building against current behaviour; only the disputed surface waits.

## 8. Corrections

When a note in another role's file is wrong, log a `Kind: request` entry in **your own** `corrections.md`
(format: [records](references/records.md)).

The owner fixes its file and logs `Kind: fix`, `Fixes: <role>/C-0004`, `Commit: <sha>` in its own `corrections.md`.
Code and passing tests beat notes. If a test encodes the same wrong assumption, check the plan or escalate.

## 9. Human questions and proposals

- Blocked on a stack change, new dependency, secret, plan amendment or `trio.yaml` change: write
  `<your folder>/questions/draft-<short-title>.md` with `Status: open`, what you need, and what you will do under each
  answer. Never guess. Continue with any work that does not depend on it.
- Architecture improvements: `<your folder>/proposals/draft-<short-title>.md` with sections Problem, Proposal, Impact,
  Status (open), Decision. Architect promotes drafts to `architect/questions/QUESTION-NNNN.md` and
  `architect/proposals/NNNN-title.md`.

## 10. Memory and startup

- Read your digest first (injected at session start), then your `README.md`. Open other files on demand with
  `git show <ref>:<path>` or `git log`.
- Keep your `README.md` short and current; put reasoning in `notes/`; move closed records to `archive/YYYY-MM/` at
  session end.
- On a new dispatch, check `notes/` and `changes.yaml` for unfinished entries: finish them or mark them `abandoned`
  with a one-line reason.
- Workers never spawn subagents and never message other sessions. All coordination goes through tracked records.
  A worker that splits its task works through the subtasks itself, one after another (§12).

## 11. Public projects

Your session context says `Project visibility: PUBLIC` or `private`. Private projects have no extra rules.

A public project is published on public GitHub, so every commit is public forever. In a public project:

- Never commit private keys (`id_rsa`, `*.pem`, `*.key`), tokens or API keys, passwords, connection strings with a
  password, `.env` files, credential files (`credentials.json`, `.npmrc` with a token, `.netrc`, `*.tfstate`), or
  personal data: real email addresses, phone numbers, home-folder paths (`C:\Users\<name>\...`), names of real
  people in fixtures.
- Read real values from the environment or an ignored file. Commit `.env.example` with names and placeholders only.
  Test data uses `example.com` addresses and obviously fake values.
- Never print a secret in a record, a question, an exit summary or a message to the human. Refer to it by name.
- Trio scans before every `git commit` (the shell guard) and on `merge.py land`, `commit-records`, `close-prompt`,
  `release` and `open-pr`. A finding is a refusal, not a warning. Remove the value, then rewrite **your own** branch
  so that no commit keeps it (a secret added and removed later is still in the history): for example
  `git reset --soft <prompt branch>` and commit again.
- False positive: do not reword code to dodge the scanner. Record a human question naming the file, line and rule.
  Only the human can allow it, in `.agents/security/allowlist.txt` on `dev`.
- A real secret that reached a pushed branch is a 🔴 human question: it must be rotated, not just deleted.

## 12. Subtasks (workers)

Architect gives you one task per run. When it is reasonable, split it into subtasks before you write code, so the
work goes in clear, checked steps and the next run knows exactly where you stopped.

**Split** when the task has two or more deliverables, touches more than one module or layer (schema, logic, API,
UI state, views, tests, infra), mixes a big change with other work, or will clearly take more than one commit.
**Do not split** a single focused change: one fix, one file, one small test. Then just do it; no plan entry.

1. **Plan.** Read the brief, your digest and the code it touches first. Add one entry to your own
   `subtasks.yaml` (format: [records](references/records.md)): `run` is your run id, `prompt`, `branch`, a short
   `title`, and 2 to 8 subtasks. Each subtask has one outcome, a `done_when` check you can actually run or see
   (a test, a command, a file that exists), and the order follows the dependencies. Put a contract or other big
   change first when the rest depends on it. Commit the plan ("Plan the orders API work").
2. **One at a time.** Set exactly one subtask to `doing`, do only that, then check its `done_when` and run the tests
   that cover it. Fix what you broke before moving on. Set it to `done` (with `change: be-0042` when it belongs to a
   registered change) in the same commit as the work. Every finished subtask ends with a commit.
3. **Keep the plan true.** Found more work? Add a subtask at the end. One no longer needed? Set it to `skipped`
   with a one-line `note`. Waiting on a human question or a ruling? `blocked` with a note naming it, and continue
   with subtasks that do not depend on it. Never delete or renumber subtasks.
4. **Big changes.** When a subtask produces a big change, land or exit `AWAITING_REVIEW` as §3 says once it is
   ready; the subtasks after it stay `todo` and the next run continues them.
5. **Exit.** `DONE` only when every subtask of the prompt in your `subtasks.yaml` is `done` or `skipped`; the Stop
   hook refuses otherwise. Any other state is fine with open subtasks: say in `next` which one comes next.
   The dispatcher reports your progress ("3/5 subtasks done") to Architect.
6. **Next run.** Your digest lists unfinished subtasks from earlier runs. Continue them before new work, or mark
   them `skipped` with a note when the new brief replaces them.

Subtasks stay inside your task, branch, worktree and paths. They never create branches of their own, never change
another role's work, and never run in parallel.

## Related

- Record templates: [records](references/records.md) (`changes.yaml`, `subtasks.yaml`, `exit.json`, corrections).
- How Architect writes to the human: the [messages](../messages/SKILL.md) skill (skills/messages).
