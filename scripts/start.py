"""/trio:start preflight (spec §5.1). Prints a report for the Architect session.

    python start.py --session-id <id> [--apply-migration] [--set-visibility private|public]

--set-visibility records the human's answer to VISIBILITY_NOT_SET (projects set up before Trio 4.8.0).
It only fills in a missing choice; changing it later is the human's own command (config.py visibility).
A schema migration of trio.yaml is applied and committed on dev on its own (SETTINGS_UPGRADED in the report);
--apply-migration is still accepted and changes nothing.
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
import security as S  # noqa: E402
import config as C  # noqa: E402

AUTOMATIC_MODES = {"bypassPermissions", "auto", "dontAsk"}


def view_mode(root) -> str | None:
    """Claude Code's `viewMode` setting (default, verbose or focus), read-only, highest precedence first.
    Trio never writes Claude Code settings; /focus is the human's own toggle."""
    import json
    import os
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude"))
    for f in (Path(root) / ".claude" / "settings.local.json", Path(root) / ".claude" / "settings.json",
              home / "settings.json"):
        try:
            v = json.loads(f.read_text("utf-8")).get("viewMode")
        except Exception:
            continue
        if v:
            return str(v)
    return None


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
    ap.add_argument("--set-visibility", choices=S.VISIBILITIES)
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
    vis = S.visibility(cfg)
    if not vis and a.set_visibility:
        dev = cfg["git"]["dev_branch"]
        text = T.show_file(root, dev, ".agents/trio.yaml")
        C.commit_config_on_dev(root, S.set_visibility_text(text, a.set_visibility),
                               f"Mark the project as {a.set_visibility} in Trio settings")
        cfg = T.load_config(root)
        vis = S.visibility(cfg)
    elif vis and a.set_visibility and a.set_visibility != vis:
        print(f"STOP: this project is already {vis}. Only the human changes it, in their own shell:\n"
              f'  ! python "{Path(__file__).resolve().parent / "config.py"}" visibility {a.set_visibility}')
        return 4
    if not vis:
        print("VISIBILITY_NOT_SET: is this project private (personal use, no extra rules) or public (published on "
              "public GitHub: Trio refuses commits and merges that add secrets or personal data)? Ask the human, "
              "then rerun with --set-visibility private or --set-visibility public.")
        return 6
    rep = [f"# Trio preflight ({T.now_iso()})", f"Project: {root}", f"Plugin: {T.plugin_version()}  "
           f"schema: {cfg.get('schema_version')}  remote: {T.remote_of(cfg) or 'none (local-only)'}",
           f"Visibility: {S.DESCRIBE[vis]}", ""]

    # 1. version / migration
    code, msgs = migrate.status(root)
    if code == 4:
        print("\n".join(rep + ["STOP: " + m for m in msgs]))
        return 4
    if code == 3:  # applied on its own and committed on dev; the human sees it in the report
        migrate.apply(root)
        rep.append("SETTINGS_UPGRADED: " + "; ".join(msgs))
        cfg = T.load_config(root)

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
    if view_mode(root) != "focus":
        rep.append("- VIEW_TIP: Claude Code shows every tool call in full. For a quieter view the human can run /focus "
                   "(prompt, one-line tool summary and the final answer; needs the fullscreen renderer, /tui fullscreen). "
                   "Mention it once in the startup message.")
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

    if vis == "public":
        rep.append("## Public project")
        rep.append("- every commit and merge is scanned for secrets and personal data; a finding blocks it "
                   f"(the human allows false positives in {S.ALLOWLIST})")
        miss = S.missing_gitignore(root)
        if miss:
            rep.append("- GITIGNORE_PROPOSAL: the root .gitignore does not ignore " + ", ".join(miss) + ". Offer to add "
                       f'them; on the human\'s yes run: python "{Path(__file__).resolve().parent / "security.py"}" gitignore --write')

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
