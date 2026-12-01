"""PreToolUse hook for Write | Edit | MultiEdit | NotebookEdit (spec §4.3).

Blocks (exit 2, reason on stderr) when:
  * a worker writes outside its own worktree,
  * Architect writes outside its worktree, .agents/runtime/ and .agents/queue.yaml,
  * the repo-relative path is not owned by the role in trio.yaml,
  * the path is human-owned (always).
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402
import trio_role  # noqa: E402


def resolving_conflict(tree, rel: str, cfg) -> bool:
    """True while a merge, rebase, cherry-pick or revert in `tree` has `rel` unmerged (Architect may then
    edit it to resolve the conflict, even if another role owns it; human-owned files stay off limits)."""
    if not rel or T.owner_of(cfg, rel) == "human":
        return False
    in_progress = False
    for marker in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply"):
        p = T.git_out(tree, "rev-parse", "--git-path", marker, check=False)
        if p and (Path(tree) / p if not Path(p).is_absolute() else Path(p)).exists():
            in_progress = True
            break
    if not in_progress:
        return False
    unmerged = T.git_out(tree, "diff", "--name-only", "--diff-filter=U", check=False).splitlines()
    return rel.lower() in {u.replace("\\", "/").lower() for u in unmerged}


def check(who, cfg, target: str) -> str | None:
    """Return a reason string if the write must be blocked, else None."""
    role = who.role
    tgt = T.to_native(target)
    if not Path(tgt).is_absolute():
        base = who.worktree if who.is_worker and who.worktree else (who.worktree or who.root)
        tgt = str(Path(base) / tgt)
    root = who.root

    def judge_in_tree(tree) -> str | None:
        rel = T.rel_posix(tgt, tree)
        if rel.startswith(".agents/runtime/") or rel == ".agents/runtime":
            return None
        owner = T.owner_of(cfg, rel)
        if owner == "human":
            return f"'{rel}' is human-owned. No role may write it. If it must change, draft a question for the human."
        if owner != role:
            who_owns = owner or "no role"
            return (f"'{rel}' is owned by {who_owns}, not {role}. Log a correction request or a question in your "
                    f"own .agents/{T.ROLE_RECORD_DIR[role]}/ folder instead of editing it.")
        return None

    if who.is_worker:
        if not who.worktree:
            return "TRIO_WORKTREE is not set; workers must be started by dispatch.py."
        if not T.is_within(tgt, who.worktree):
            return f"{role} may only write inside its own worktree ({who.worktree}); refused: {target}"
        return judge_in_tree(who.worktree)

    if role == "architect":
        arch = T.worktree_path(root, cfg, "architect")
        wt_root = Path(root) / cfg["worktrees"]["root"]
        for tree in (arch, root):
            if T.is_within(tgt, tree) and (tree == arch or not T.is_within(tgt, wt_root)):
                if resolving_conflict(tree, T.rel_posix(tgt, tree), cfg):
                    return None
                break
        if T.is_within(tgt, arch):
            return judge_in_tree(arch)
        if T.is_within(tgt, T.agents_dir(root) / "runtime"):
            return None
        if T.norm(tgt) == T.norm(T.agents_dir(root) / "queue.yaml"):
            return None
        wt_root = Path(root) / cfg["worktrees"]["root"]
        if T.is_within(tgt, wt_root):
            return "Architect may not write inside another role's worktree. Dispatch that role instead."
        return (f"Architect writes only its records in {arch} (on its records branch), .agents/runtime/ and "
                f".agents/queue.yaml. The project root belongs to the human. Refused: {target}")
    return None


def main():
    data = T.read_hook_input()
    who = trio_role.resolve(data)
    if who.role in ("outside", "none"):
        return 0
    trio_role.remember_session(who, data)
    ti = data.get("tool_input") or {}
    target = ti.get("file_path") or ti.get("notebook_path") or ti.get("path")
    if not target:
        return 0
    try:
        cfg = T.load_config(who.root)
    except Exception as e:  # a broken config must not let writes through
        T.block(f"cannot read .agents/trio.yaml ({e}); refusing writes until it is fixed.")
    reason = check(who, cfg, target)
    if reason:
        T.block(reason)
    return 0


if __name__ == "__main__":
    sys.exit(main())
