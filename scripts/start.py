"""/trio:start preflight (spec §5.1). Prints a report for the Architect session.

    python start.py --session-id <id> [--apply-migration]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402
import records as R  # noqa: E402
import build_digests as D  # noqa: E402
import migrate  # noqa: E402
import scan_tools  # noqa: E402
import merge as M  # noqa: E402

AUTOMATIC_MODES = {"bypassPermissions", "auto", "dontAsk"}


def repair_worktrees(root, cfg, out):
    T.git(root, "worktree", "prune", check=False)
    start_ref = T.open_prompt(root, cfg) or cfg["git"]["dev_branch"]
    for role in T.ROLES:
        wt = T.worktree_path(root, cfg, role)
        if (wt / ".git").exists():
            r = T.git(wt, "status", "--porcelain", check=False)
            if r.returncode != 0:
                T.git(root, "worktree", "repair", str(wt), check=False)
                r = T.git(wt, "status", "--porcelain", check=False)
                if r.returncode != 0:
                    out.append(f"- worktree {role} is broken and could not be repaired: {r.stderr.strip()[:200]}")
                    continue
                out.append(f"- repaired worktree {role}")
            if r.stdout.strip():
                out.append(f"- worktree {role} has uncommitted changes (on {T.current_branch(wt) or 'detached'}): "
                           "the role must commit or discard them at its next dispatch")
        else:
            wt.parent.mkdir(parents=True, exist_ok=True)
            T.git(root, "worktree", "add", "--detach", str(wt), start_ref, env=T.git_config_env(cfg))
            out.append(f"- recreated worktree {role} at {start_ref}")
    arch = T.worktree_path(root, cfg, "architect")
    if T.current_branch(arch) is None:
        p = T.open_prompt(root, cfg)
        if p:
            num = T.prompt_number(root, p)
            rb = M.records_branch(root, num)
            if rb:
                T.git(arch, "switch", rb, check=False)
            else:
                T.switch_marked(arch, root, M.new_records_branch(root, cfg, p), p, num, "architect")
        else:
            idle = T.idle_records(root)
            if idle:
                T.git(arch, "switch", idle, check=False)
            else:
                T.switch_idle_records(arch, root, cfg["git"]["dev_branch"])


def recover_runtime(root, out):
    rt = T.runtime_dir(root)
    old = T.read_json(rt / "session.json")
    if old:
        out.append(f"- the previous session {old.get('session_id', '?')[:8]} (started {old.get('started')}) "
                   "was not closed: append its close marker after reviewing its state")
    for f in sorted((rt / "runs").glob("*.json")) if (rt / "runs").is_dir() else []:
        r = T.read_json(f, {})
        if r.get("state") == "RUNNING":
            pid = r.get("pid")
            alive = False
            if pid:
                try:
                    import subprocess
                    if sys.platform == "win32":
                        alive = str(pid) in subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True,
                                                           text=True).stdout
                    else:
                        import os
                        os.kill(pid, 0)
                        alive = True
                except Exception:
                    alive = False
            if not alive:
                r.update(state="FAILED", summary="crashed or interrupted (no exit recorded)", synthetic=True,
                         ended=T.now_iso())
                T.write_json(f, r)
                out.append(f"- run {r.get('run_id')} ({r.get('role')}) had no exit: marked FAILED")
    tmp = rt / "tmp"
    if tmp.is_dir():
        for d in tmp.iterdir():
            M.drop_worktree(root, d)
    lock = rt / "merge.lock"
    if lock.exists():
        lock.unlink()
        out.append("- removed a stale merge lock")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--session-id", required=True)
    ap.add_argument("--apply-migration", action="store_true")
    a = ap.parse_args()
    root = T.find_project_root()
    if not root:
        print("NOT_A_TRIO_PROJECT: no .agents/trio.yaml here. Run /trio:init first.")
        return 1
    cfg = T.load_config(root)
    problem = T.identity_problem(root)  # every Trio commit carries the human's own git identity
    if problem:
        print(problem)
        return 5
    rep = [f"# Trio preflight ({T.now_iso()})", f"Project: {root}", f"Plugin: {T.plugin_version()}  "
           f"schema: {cfg.get('schema_version')}  remote: {T.remote_of(cfg) or 'none (local-only)'}", ""]

    # 1. version / migration
    code, msgs = migrate.status(root)
    if code == 4:
        print("\n".join(rep + ["STOP: " + m for m in msgs]))
        return 4
    if code == 3:
        if a.apply_migration:
            migrate.apply(root)
            rep.append("Applied migration: " + "; ".join(msgs))
        else:
            print("\n".join(rep + ["MIGRATION_NEEDED (show the human, then rerun with --apply-migration):"] + msgs))
            return 3

    # permission mode and model (recorded by the hooks for this session)
    hs = T.read_json(T.agents_dir(root) / "runtime" / "hookstate" / f"{a.session_id}.json", {}) or {}
    mode = hs.get("permission_mode")
    rep.append("## Session")
    if mode and mode not in AUTOMATIC_MODES:
        rep.append(f"- PERMISSION MODE is '{mode}'. Trio's dispatch and merges should not stop for approval. "
                   "Restart Claude Code in this folder with:  claude --permission-mode bypassPermissions   "
                   "(or pick Bypass permissions / Auto in the mode picker), then /trio:start again.")
    else:
        rep.append(f"- permission mode: {mode or 'unknown'}")
    want = cfg["models"].get("architect", "opus")
    rep.append(f"- Architect model should be '{want}' (if the session runs another model, ask the human to use /model {want}).")

    # health
    fixes: list[str] = []
    recover_runtime(root, fixes)
    repair_worktrees(root, cfg, fixes)
    rep.append("## Health")
    rep += fixes or ["- worktrees healthy, no stale state"]

    # 2. branch sync
    rep.append("## Branch sync")
    import io
    import contextlib
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            M.cmd_sync_main(root, cfg, a)
        rep.append("- " + buf.getvalue().strip().replace("\n", "\n- "))
    except M.Refused as e:
        rep.append(f"- STOP: syncing {cfg['git']['main_branch']} into {cfg['git']['dev_branch']} failed. "
                   f"This is a human question:\n{e}")

    # build-tool scan
    rep.append("## Build-tool scan")
    rep.append(scan_tools.report(scan_tools.scan(root)))

    # 3. digests
    D.build_all(root, cfg)
    rep.append("## Digests\n- rebuilt in .agents/runtime/digests/")

    # 5. register
    T.write_json(T.runtime_dir(root) / "session.json", {
        "session_id": a.session_id, "started": T.now_iso(),
        "start_commit": T.rev(root, cfg["git"]["dev_branch"]), "plugin_version": T.plugin_version()})
    rep.append(f"## Registered\n- this session ({a.session_id[:8]}) is now Architect")

    # 6. state for the Architect startup routine
    prompt = T.open_prompt(root, cfg)
    rep.append("## Prompts")
    if prompt:
        n = T.prompt_number(root, prompt)
        rep.append(f"- OPEN PROMPT from an earlier session: {prompt}; work branches: "
                   + (", ".join(T.work_branches(root, cfg, n)) or "none") + ". Offer to resume it.")
    else:
        rep.append("- no open prompt")
    q = R.queue(root)
    rep.append(f"- queue: {len(q)} waiting" + "".join(f"\n  {i + 1}. {str(e.get('text', ''))[:100]}" for i, e in enumerate(q)))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        M.cmd_release_info(root, cfg, a)
    rep.append("## Release\n" + buf.getvalue().strip())
    rep.append("\n## Architect digest\n" + (T.runtime_dir(root) / "digests" / "architect.md").read_text("utf-8"))
    print("\n".join(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
