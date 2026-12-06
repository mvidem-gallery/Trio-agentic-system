# .agents/ belongs to Trio

This folder holds everything the [Trio](https://github.com/mvidem-gallery/Trio-agentic-system) Claude Code
plugin needs in this project: its configuration (`trio.yaml`), each role's records, the API contract
(`contracts/`), and git-ignored local state (`wt/` worktrees, `runtime/`, `queue.yaml`).

- Start a session: run `claude` here, then `/trio:start`.
- Overview: `/trio:status`.
- Remove Trio: `/trio:delete` (offers to move the API contract to a product path first).

Whether the project is private or public is `security.visibility` in `trio.yaml`. In a public project, false
positives of the secret scan are allowed in `security/allowlist.txt` (one `<path glob> [<rule id>]` or
`match: <exact value>` per line).

Each folder has exactly one writer: `trio.yaml`, `security/` and `ci/` belong to the human, `architect/` to
Architect, `backend/` and `contracts/` to Backend, `frontend/` to Frontend, `ops/` to architect-ops.
