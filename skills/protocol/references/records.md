# Trio record formats

Templates for the records the [protocol](../SKILL.md) refers to. Copy the shape exactly: `scripts/records.py` and the
`merge.py` gates parse these files.

## changes.yaml

Every **big** and **medium** change gets one entry in the role's own `changes.yaml` (protocol §4).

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

## Exit signal (exit.json)

Every worker run ends by writing `<worktree>/.agents/runtime/exit.json` (git-ignored) with a clean working tree
(protocol §6). `state` is one of `DONE`, `AWAITING_REVIEW`, `BLOCKED_HUMAN`, `BLOCKED_DISPUTE`, `FAILED`.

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
