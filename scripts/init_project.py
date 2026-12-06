"""/trio:init: set up a project for Trio. Touches nothing outside .agents/.

    python init_project.py --check                 # prerequisites only
    python init_project.py --visibility private|public [--config-json FILE] [--remote origin] [--main main] [--dev dev]
                           [--git-init] [--initial-commit] [--switch-root] [--repair]

* --visibility: private (personal use, no extra rules) or public (published on public GitHub: Trio refuses
  commits and merges that add secrets or personal data). Required for a new setup; ask the human.
* --config-json: product paths, ownership globs and test commands (merged into trio.yaml).
* --git-init / --initial-commit: allowed only after the human agreed (new repo / empty repo).
* --switch-root: switch the project root checkout from main to dev (recommended: Trio
  projects are worked from dev; main only receives releases).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402
import config as C  # noqa: E402
import scan_tools  # noqa: E402
import dispatch  # noqa: E402
import security as S  # noqa: E402

def prerequisites() -> tuple[list[str], list[str]]:
    ok, bad = [], []
    g = shutil.which("git")
    (ok if g else bad).append(f"Git: {g or 'NOT FOUND (install Git for Windows: https://git-scm.com/download/win)'}")
    if g:
        v = T.git_out(".", "--version", check=False)
        ok.append(f"  {v}")
    pv = sys.version_info
    (ok if pv >= (3, 9) else bad).append(f"Python {pv.major}.{pv.minor} ({sys.executable})"
                                          + ("" if pv >= (3, 9) else ": need 3.9+ from python.org"))
    c = dispatch.find_claude()
    (ok if c else bad).append(f"Claude Code CLI: {c or 'NOT FOUND (workers need it; install Claude Code or set TRIO_CLAUDE_BIN)'}")
    if c:
        if dispatch.auth_ok(c, dispatch.worker_env(os.environ)):
            ok.append("Claude Code CLI sign-in: ok")
        else:
            bad.append(f'Claude Code CLI sign-in: NOT SIGNED IN. Workers run as separate CLI processes; run once:  "{c}" auth login')
    if os.name == "nt":
        gb = os.environ.get("CLAUDE_CODE_GIT_BASH_PATH") or shutil.which("bash")
        cand = [gb] if gb else []
        cand += [r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files\Git\usr\bin\bash.exe"]
        found = next((x for x in cand if x and Path(x).exists()), None)
        (ok if found else bad).append(f"Git Bash: {found or 'NOT FOUND (Claude Code runs Bash commands in Git Bash)'}")
        try:
            import winreg
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem")
            v, _ = winreg.QueryValueEx(k, "LongPathsEnabled")
            if v == 1:
                ok.append("Windows long paths: enabled")
            else:
                bad.append("Windows long paths: DISABLED. Nested worktrees can exceed 260 characters. To enable "
                           "(admin PowerShell): New-ItemProperty -Path 'HKLM:\\SYSTEM\\CurrentControlSet\\Control\\FileSystem' "
                           "-Name LongPathsEnabled -Value 1 -PropertyType DWORD -Force   (Trio never changes this itself)")
        except Exception:
            bad.append("Windows long paths: could not read LongPathsEnabled")
    return ok, bad


def render_skeleton(dest: Path, cfg: dict):
    src = T.PLUGIN_ROOT / "templates" / "agents"
    for p in src.rglob("*"):
        rel = p.relative_to(src)
        out = dest / ".agents" / rel
        if p.is_dir():
            out.mkdir(parents=True, exist_ok=True)
        elif not out.exists():
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, out)
    T.write_text((dest / ".agents" / "trio.yaml"), C.render(cfg))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--project", default=".")
    ap.add_argument("--config-json")
    ap.add_argument("--remote", default="none")
    ap.add_argument("--main", default="main")
    ap.add_argument("--dev", default="dev")
    ap.add_argument("--git-init", action="store_true")
    ap.add_argument("--initial-commit", action="store_true")
    ap.add_argument("--switch-root", action="store_true")
    ap.add_argument("--repair", action="store_true", help="only recreate missing worktrees")
    ap.add_argument("--ci", action="store_true")
    ap.add_argument("--visibility", choices=S.VISIBILITIES)
    a = ap.parse_args()

    ok, bad = prerequisites()
    print("Prerequisites:\n  " + "\n  ".join(ok + bad))
    if a.check:
        return 0 if not bad else 3
    if any(b.startswith(("Git:", "Python")) for b in bad):
        print("\nFix the prerequisites above first.", file=sys.stderr)
        return 3
    if a.ci:
        print("\n--ci is a phase-2 feature and is not part of Trio v1 yet. Nothing was added.")

    root = Path(a.project).resolve()
    if T.git(root, "rev-parse", "--is-inside-work-tree", check=False).returncode != 0:
        if not a.git_init:
            print("NEEDS_CONFIRMATION git-init: this folder is not a git repository. Ask the human, then rerun "
                  "with --git-init.")
            return 4
        T.git(root, "init", "-b", a.main)
    top = Path(T.git_out(root, "rev-parse", "--show-toplevel"))
    if T.norm(top) != T.norm(root):
        print(f"Run init at the repository root ({top}).", file=sys.stderr)
        return 1
    problem = T.identity_problem(root)  # Trio commits as the human; it never sets user.name / user.email itself
    if problem:
        print(problem, file=sys.stderr)
        return 5
    if not T.rev(root, "HEAD") and not T.branch_exists(root, a.main):
        if not a.initial_commit:
            print(f"NEEDS_CONFIRMATION initial-commit: the repository has no commits. Trio needs one commit on "
                  f"{a.main}. Ask the human, then rerun with --initial-commit (it makes an empty commit).")
            return 4
        T.git(root, "commit", "--allow-empty", "-m", "Initial commit")
    if not T.branch_exists(root, a.main):
        print(f"Branch '{a.main}' does not exist. Pass --main <your release branch>.", file=sys.stderr)
        return 1

    already = T.show_file(root, a.dev, ".agents/trio.yaml") is not None if T.branch_exists(root, a.dev) else False
    if already and not a.repair:
        print(f"Trio is already initialized on {a.dev}. Use --repair to recreate missing worktrees.")
        return 0

    if not already and not a.visibility:
        print("NEEDS_CONFIRMATION visibility: is this project private (personal use, no extra rules) or public "
              "(published on public GitHub: no secrets or personal data may be committed)? Ask the human, then rerun "
              "with --visibility private or --visibility public.")
        return 4

    if not already:
        cfg = C.default_config(a.main, a.dev, a.remote, a.visibility)
        if a.config_json:
            cfg = C.deep_merge(cfg, json.loads(Path(a.config_json).read_text("utf-8")))
        errs = C.check(T.with_defaults(json.loads(json.dumps(cfg))))
        if errs:
            print("config invalid:\n- " + "\n- ".join(errs), file=sys.stderr)
            return 1
        if a.remote != "none" and T.git(root, "remote", "get-url", a.remote, check=False).returncode != 0:
            print(f"remote '{a.remote}' does not exist", file=sys.stderr)
            return 1
        if not T.branch_exists(root, a.dev):
            T.git(root, "branch", a.dev, a.main)
            print(f"created {a.dev} from {a.main}")
        # write and commit the skeleton on dev, as the human
        cur = T.current_branch(root)
        if a.switch_root and cur == a.main:
            r = T.git(root, "switch", a.dev, check=False)
            if r.returncode != 0:
                print(f"could not switch the root to {a.dev}: {r.stderr.strip()}", file=sys.stderr)
                return 1
            cur = a.dev
        msg = f"Set up Trio in .agents/ (plugin {T.plugin_version()})"
        if cur == a.dev:
            render_skeleton(root, cfg)
            T.git(root, "add", "-f", ".agents")
            T.git(root, "commit", "-m", msg, "--", ".agents")
        else:
            tmp = Path(tempfile.mkdtemp(prefix="trio-init-"))
            wt = tmp / "wt"
            old = T.rev(root, a.dev)
            T.git(root, "worktree", "add", "--detach", str(wt), a.dev)
            try:
                render_skeleton(wt, cfg)
                T.git(wt, "add", "-f", ".agents")
                T.git(wt, "commit", "-m", msg)
                T.git(root, "update-ref", f"refs/heads/{a.dev}", T.git_out(wt, "rev-parse", "HEAD"), old)
            finally:
                T.git(root, "worktree", "remove", "--force", str(wt), check=False)
                shutil.rmtree(tmp, ignore_errors=True)
        print(f"committed the .agents/ skeleton on {a.dev}")

    cfg = T.load_config(root)
    # role worktrees
    (root / ".agents" / "runtime").mkdir(parents=True, exist_ok=True)
    T.git(root, "worktree", "prune", check=False)
    for role in T.ROLES:
        wt = T.worktree_path(root, cfg, role)
        if (wt / ".git").exists():
            continue
        wt.parent.mkdir(parents=True, exist_ok=True)
        T.git(root, "worktree", "add", "--detach", str(wt), a.dev, env=T.git_config_env(cfg))
        print(f"worktree {role}: {wt}")
    arch = T.worktree_path(root, cfg, "architect")
    if T.current_branch(arch) is None and not T.open_prompt(root, cfg):
        T.switch_idle_records(arch, root, a.dev)
    remote = T.remote_of(cfg)
    if remote:
        T.retry(lambda: T.git(root, "push", "-u", remote, a.dev), attempts=4, delay=2)
        print(f"pushed {a.dev} to {remote}")

    vis = S.visibility(cfg)
    print(f"\nProject visibility: {S.DESCRIBE.get(vis, 'not set')}")
    if vis == "public":
        miss = S.missing_gitignore(root)
        if miss:
            print("GITIGNORE_PROPOSAL: the root .gitignore does not ignore these secret files yet: " + ", ".join(miss))
            print(f'  After the human says yes:  python "{Path(__file__).resolve().parent / "security.py"}" gitignore --write')
        found = S.scan_tree(root, S.load_allow(root, cfg))
        if found:
            print(f"SECRETS_FOUND: {len(found)} finding(s) in files already committed. Removing them does not remove "
                  "them from git history; real secrets must be rotated before the repository is published.\n"
                  + S.report(found))
        else:
            print("Secret scan of the committed files: nothing found.")

    print()
    print(scan_tools.report(scan_tools.scan(root)))
    print("\nOptional, user-level VS Code settings (keeps editors out of .agents/wt without touching the project):")
    print(scan_tools.VSCODE_SNIPPET)
    if remote:
        print("\nRecommended GitHub settings (Trio never changes them itself):\n"
              f"  1. Settings > Branches: protect '{a.main}' so it only accepts pull requests.\n"
              f"  2. Optionally make '{a.dev}' the default branch, so clones and PRs start there.")
    if T.current_branch(root) == a.main:
        print(f"\nNOTE: the project root is still on {a.main}, which has no .agents/ yet. Trio works from "
              f"{a.dev}; run `git switch {a.dev}` before /trio:start (the first release brings .agents/ to {a.main}).")
    print("\nTrio is ready. Run /trio:start to begin a session.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
