---
name: protocol
description: Shared Trio rules every role follows (ownership, branches, exit signals, change classification, record formats, disputes, corrections, questions, proposals). Loaded automatically for Trio workers and by /trio:start; not a user command.
user-invocable: false
---

# Trio protocol (v4)

Trio is three stateless roles on one git repository: **Architect**, **Backend**, **Frontend**, plus **architect-ops**
for infra and E2E. All durable state lives in tracked files under `.agents/`. Conversation history is not memory:
if it is not committed, it did not happen.

Scripts live in the plugin's `scripts/` folder (the path is given at session start). Call them with `python`.

## 1. One writer per path

`.agents/trio.yaml` → `ownership` decides who may write each path (first matching glob wins). Hooks block
writes to paths you do not own, writes outside your worktree, and human-owned paths
(`.agents/trio.yaml`, `.agents/security/**`, `.agents/ci/**`, `.github/workflows/trio.yml`).

| Role | Writes |
| :-- | :-- |
| Architect | `.agents/architect/**` (in its worktree), `.agents/runtime/**` and `.agents/queue.yaml` (project root) |
| Backend | `.agents/backend/**`, `.agents/contracts/**`, its product paths (server, API client until phase 3) |
| Frontend | `.agents/frontend/**`, its product paths (web, consumer contract tests) |
| architect-ops | `.agents/ops/**`, infra, `.github/**` except the Trio stub, `.env.example`, E2E |
| Human | `trio.yaml`, `security/`, `ci/`, direct hotfixes on `main` |

- Never edit another role's file. Log a **correction request** in your own `corrections.md` instead (§8).
- Ambiguous ownership: the role whose code would change more asks Architect for a ruling (question draft).
- Secrets are never committed. `.env.example` holds names only.
- Hooks are an early warning, not a wall. Do not try to get around them through the shell: that is a protocol violation
  even when it works.

## 2. Branches

```
main  ← human only (PR or local merge on the human's yes)
 └ dev  ← one --no-ff merge per finished prompt (Architect)
    └ prompt/NNNN-title  ← workers land through merge.py land; Architect may also merge directly
       └ work/NNNN/<role>/<short-title>  ← that role only, in its own worktree
```

- Workers work only in their worktree (`.agents/wt/<be|fe|ops>`) on the work branch the dispatcher checked out.
- Workers never check out, commit to, merge into, rebase, reset or push `main`, `dev` or a prompt branch;
  `merge.py land` does that for them.
- Architect may run git directly on `dev`, prompt branches and its own records branch (commit, merge, rebase,
  branch, worktree, push). Nobody but the human touches `main`, and nobody force-pushes.
- Commit format: `<type>(<scope>): <summary>`, type ∈ feat | fix | refactor | test | docs | chore. Every completed step
  ends with a commit. The dispatcher sets your git identity (`trio-<role>`); do not change it.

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

`changes.yaml`:

```yaml
changes:
  - id: be-0042            # be-, fe- or ops- + 4 digits, never reused
    class: big             # big | medium
    branch: work/0007/backend/orders-endpoint
    status: active         # active | merged | reverted | abandoned
    prompt: "0007"
    summary: Add POST /orders endpoint
    why_safe: null         # required for medium
```

## 5. Contract first (features with API changes)

1. Backend changes `.agents/contracts/openapi.yaml` on its own branch, registers it **big**, exits `AWAITING_REVIEW`.
2. After `reviewed-ok`, Backend regenerates the API client in the same change (v1) and lands it.
3. Architect records the prompt-branch commit with the client as `approved_contract_sha` in `reviews.yaml`.
4. Frontend builds against the client at `approved_contract_sha`; Backend implements the server on a separate branch.

## 6. Exit signal (workers)

Every run ends by writing `<worktree>/.agents/runtime/exit.json` (git-ignored) with a clean working tree. The Stop hook
refuses to let you stop otherwise.

```json
{
  "role": "backend",
  "run_id": "<from the session context>",
  "state": "DONE",
  "prompt_id": "0007",
  "branch": "work/0007/backend/orders-endpoint",
  "head_sha": "<git rev-parse HEAD>",
  "change_ids": ["be-0042"],
  "summary": "One paragraph of what was done.",
  "questions": [".agents/backend/questions/draft-db-index.md"],
  "next": "What you would do next if re-dispatched."
}
```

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

When a note in another role's file is wrong, log in **your own** `corrections.md`:

```
## C-0004: architect README says orders use UUIDs
Kind: request
Owner: architect
Target: .agents/architect/README.md#shared-facts
Status: open
What is wrong / what is true: ...
```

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
