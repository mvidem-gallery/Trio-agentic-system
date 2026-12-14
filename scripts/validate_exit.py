"""Stop hook (spec §4.3, §4.5).

Workers only: the run may stop only when <worktree>/.agents/runtime/exit.json
validates against exit.schema.json, the role's subtasks.yaml (if any) is well formed,
a DONE exit leaves no open subtask of the prompt, and the working tree is clean.
Otherwise exit 2 with the reason, so the worker continues. After three failed
attempts it writes a FAILED exit itself and lets the run stop, to avoid an
endless loop.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402
import trio_role  # noqa: E402
import records as R  # noqa: E402

MAX_ATTEMPTS = 3


def problems(worktree: Path, role: str) -> list[str]:
    errs = []
    exit_file = worktree / ".agents" / "runtime" / "exit.json"
    data = T.read_json(exit_file)
    if data is None:
        errs.append(f"write your exit signal to {exit_file} (see the protocol: role, run_id, state, summary, ...)")
    else:
        errs += [f"exit.json {e}" for e in T.validate(data, T.load_schema("exit"))]
        if data.get("role") not in (None, role):
            errs.append(f"exit.json role must be '{role}'")
        rid = os.environ.get("TRIO_RUN_ID")
        if rid and data.get("run_id") not in (None, rid):
            errs.append(f"exit.json run_id must be '{rid}'")
    tasks, sub_errs = R.subtasks_in(worktree, role)
    errs += sub_errs
    if data is not None and data.get("state") == "DONE":
        prompt = data.get("prompt_id") or os.environ.get("TRIO_PROMPT_ID")
        for t in R.open_tasks(tasks, prompt):
            errs.append(f"state DONE but task '{t['title']}' still has open subtasks ({'; '.join(t['open'])}). "
                        "Finish them, mark the ones no longer needed 'skipped' with a note, or exit with the state "
                        "that fits (AWAITING_REVIEW, BLOCKED_HUMAN, ...)")
    try:
        dirty = T.git_out(worktree, "status", "--porcelain")
    except Exception as e:
        dirty = f"(git status failed: {e})"
    if dirty:
        errs.append("the working tree is not clean; commit your work on your work branch (or revert it):\n" + dirty[:1500])
    return errs


def main():
    data = T.read_hook_input()
    who = trio_role.resolve(data)
    if not who.is_worker or not who.worktree:
        return 0
    wt = Path(who.worktree)
    errs = problems(wt, who.role)
    counter = wt / ".agents" / "runtime" / "stop_attempts"
    if not errs:
        try:
            counter.unlink()
        except FileNotFoundError:
            pass
        return 0
    n = 0
    try:
        n = int(counter.read_text().strip() or 0)
    except Exception:
        pass
    n += 1
    if n >= MAX_ATTEMPTS:
        exit_file = wt / ".agents" / "runtime" / "exit.json"
        prev = T.read_json(exit_file, {}) or {}
        T.write_json(exit_file, {
            "role": who.role,
            "run_id": os.environ.get("TRIO_RUN_ID", prev.get("run_id", "unknown")),
            "state": "FAILED",
            "prompt_id": prev.get("prompt_id") or os.environ.get("TRIO_PROMPT_ID", ""),
            "branch": T.current_branch(wt) or "",
            "head_sha": T.git_out(wt, "rev-parse", "HEAD", check=False),
            "change_ids": prev.get("change_ids", []),
            "summary": "Stop check failed repeatedly: " + " | ".join(errs)[:1500],
            "questions": prev.get("questions", []),
            "next": prev.get("next", "Architect: inspect the run log and the worktree."),
            "synthetic": True,
        })
        try:
            counter.unlink()
        except FileNotFoundError:
            pass
        return 0
    counter.parent.mkdir(parents=True, exist_ok=True)
    counter.write_text(str(n))
    T.block("you cannot stop yet:\n- " + "\n- ".join(errs))


if __name__ == "__main__":
    sys.exit(main())
