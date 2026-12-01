"""Resolves "who am I" for every Trio hook (spec §4.2).

Order:
  1. TRIO_ROLE in the environment (workers; set by dispatch.py).
  2. The hook input's session_id matches .agents/runtime/session.json -> architect.
  3. Otherwise "none" (the human, or a session that has not run /trio:start).

If no Trio project is found above the current folder the role is "outside" and
every hook must exit 0 immediately: the plugin is installed at user scope, so
its hooks fire in every project the user opens.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402


class Who:
    def __init__(self, role: str, root: Path | None, worktree: Path | None, session_id: str | None):
        self.role = role
        self.root = root
        self.worktree = worktree
        self.session_id = session_id

    @property
    def is_worker(self) -> bool:
        return self.role in T.WORKERS

    def __repr__(self):
        return f"Who(role={self.role!r}, root={self.root}, worktree={self.worktree})"


def resolve(hook_input: dict | None = None) -> Who:
    hook_input = hook_input or {}
    sid = hook_input.get("session_id")
    env_role = os.environ.get("TRIO_ROLE")
    if env_role:
        root = os.environ.get("TRIO_PROJECT_ROOT")
        wt = os.environ.get("TRIO_WORKTREE")
        return Who(env_role, Path(root) if root else T.find_project_root(hook_input.get("cwd")),
                   Path(wt) if wt else None, sid)
    root = T.find_project_root(hook_input.get("cwd") or os.getcwd())
    if root is None:
        return Who("outside", None, None, sid)
    sess = T.read_json(T.agents_dir(root) / "runtime" / "session.json", {}) or {}
    if sid and sess.get("session_id") == sid:
        try:
            cfg = T.load_config(root)
            wt = T.worktree_path(root, cfg, "architect")
        except Exception:
            wt = None
        return Who("architect", root, wt, sid)
    return Who("none", root, None, sid)


def remember_session(who: Who, hook_input: dict):
    """Keep the session's permission mode and model so /trio:start can check them."""
    if who.root is None or not who.session_id:
        return
    try:
        d = T.agents_dir(who.root) / "runtime" / "hookstate"
        f = d / f"{who.session_id}.json"
        data = T.read_json(f, {}) or {}
        changed = False
        for k in ("permission_mode", "model"):
            v = hook_input.get(k)
            if v and data.get(k) != v:
                data[k] = v
                changed = True
        if changed:
            data["updated"] = T.now_iso()
            T.write_json(f, data)
    except Exception:
        pass


if __name__ == "__main__":
    w = resolve(T.read_hook_input())
    print(w.role)
