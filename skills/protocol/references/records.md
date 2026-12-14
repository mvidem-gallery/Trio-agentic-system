# Trio record formats

Templates for the records the [protocol](../SKILL.md) refers to. Copy the shape exactly: `scripts/records.py` and the
`merge.py` gates parse these files.

## changes.yaml

Every **big** and **medium** change gets one entry in the role's own `changes.yaml` (protocol §4).

```yaml
changes:
  - id: be-0042            # be-, fe- or ops- + 4 digits, never reused
    class: big             # big | medium
    branch: feat/orders-endpoint
    status: active         # active | merged | reverted | abandoned
    prompt: "0007"
    summary: Add POST /orders endpoint
    why_safe: null         # required for medium
```

## subtasks.yaml

A worker that splits its task (protocol §12) adds one entry to its own `subtasks.yaml` before writing code
(projects set up before 4.12.0 have no such file yet: create it with this shape).

```yaml
tasks:
  - run: 2026-12-14T10-55-00-backend-ab12   # your run id (session context / TRIO_RUN_ID)
    prompt: "0007"
    branch: feat/orders-api
    title: orders API                       # the task in a few words
    subtasks:                               # 2 to 8, in dependency order
      - id: 1
        title: Add the orders table and migration
        done_when: migration applies on an empty database; model tests pass
        status: done                        # todo | doing | done | skipped | blocked
        change: be-0042                     # the registered change it belongs to, if any
        note: null                          # required for skipped and blocked
      - id: 2
        title: Add GET /orders with paging
        done_when: contract tests for GET /orders pass
        status: doing
      - id: 3
        title: Add POST /orders validation errors
        done_when: invalid bodies return the documented 422 error
        status: todo
```

## Exit signal (exit.json)

Every worker run ends by writing `<worktree>/.agents/runtime/exit.json` (git-ignored) with a clean working tree
(protocol §6). `state` is one of `DONE`, `AWAITING_REVIEW`, `BLOCKED_HUMAN`, `BLOCKED_DISPUTE`, `FAILED`.

```json
{
  "role": "backend",
  "run_id": "<from the session context>",
  "state": "DONE",
  "prompt_id": "0007",
  "branch": "feat/orders-endpoint",
  "head_sha": "<git rev-parse HEAD>",
  "change_ids": ["be-0042"],
  "summary": "One paragraph of what was done.",
  "questions": [".agents/backend/questions/draft-db-index.md"],
  "next": "What you would do next if re-dispatched."
}
```

## Corrections (corrections.md)

A request, logged by the role that found the wrong note, in its own `corrections.md` (protocol §8):

```
## C-0004: architect README says orders use UUIDs
Kind: request
Owner: architect
Target: .agents/architect/README.md#shared-facts
Status: open
What is wrong / what is true: ...
```

The owner fixes its file and logs the fix in its own `corrections.md`:

```
## C-0011: fix architect README order ids
Kind: fix
Fixes: backend/C-0004
Commit: <sha>
```
