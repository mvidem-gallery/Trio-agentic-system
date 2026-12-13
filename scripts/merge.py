"""Gated, serialized merges (spec §6.0, §7, §8).

Commands
  next-number                 print the next free prompt number (NNNN; used only inside .agents/)
  open-prompt [NNNN] TITLE --record FILE
                              one step: take the next number, create the prompt branch from dev, named after the
                              change ("Add login form" -> feat/login-form; --branch NAME to choose it), write the
                              prompt record from FILE (its "## Original prompt" / "## Plan" body) with the header
                              filled in, and commit it. TITLE becomes the merge commit subject. Without --record,
                              NNNN is required and the record must already be committed (older flow).
  commit-records -m MSG       commit Architect's records in its worktree (as the human's own git identity)
  land                        land the current work branch of a role's worktree into the prompt branch
                              (runs from the worktree; role from TRIO_ROLE or --role)
  close-prompt                merge the finished prompt branch into dev with one --no-ff merge commit named
                              after the change (the prompt record's title, e.g. "Add login form validation")
                              over a few grouped commits (plan, then one per part of the project; git.prompt_commits)
  sync-main                   merge main into dev when main has commits dev lacks
  release-info                how far dev is ahead of main, and the release commands
  release --yes               local-only projects: merge dev into main (only after the human's explicit yes;
                              with git.release: auto, close-prompt does it on its own)
  open-pr                     GitHub remote: open or update the dev -> main pull request (after the human's yes)
  abandon-prompt --yes        delete the open prompt branch and its work branches (after the human confirms)
  revert-prompt SHA           revert one prompt's merge commit on dev
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402
import records as R  # noqa: E402
import patch_id as P  # noqa: E402
import security as S  # noqa: E402

IDLE_RECORDS = T.IDLE_RECORDS
DEP_MANIFESTS = re.compile(r"(^|/)(package\.json|package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|"
                           r"requirements[^/]*\.txt|pyproject\.toml|poetry\.lock|pipfile(\.lock)?|uv\.lock|setup\.(py|cfg)|"
                           r"go\.(mod|sum)|cargo\.(toml|lock)|gemfile(\.lock)?|composer\.(json|lock)|[^/]*\.csproj|"
                           r"packages\.config|build\.gradle(\.kts)?|pom\.xml)$", re.I)
SENSITIVE = re.compile(r"(^|/)(migrations?|alembic|prisma/migrations|db/migrate)(/|$)|(^|/)[^/]*(auth|security|guard|"
                       r"permission|middleware/auth|session|crypto|jwt|oauth)[^/]*(/|$)", re.I)
NON_RUNTIME = re.compile(r"\.(md|mdx|txt|rst|adoc)$|(^|/)(docs?|tests?|__tests__|spec|e2e)/|\.(test|spec)\.[a-z]+$|"
                         r"(^|/)\.agents/", re.I)


class Refused(Exception):
    pass


# ------------------------------------------------------------------ helpers
def ctx():
    root = T.find_project_root()
    if root is None:
        raise Refused("not inside a Trio project (no .agents/trio.yaml found)")
    return root, T.load_config(root)


def push(root, cfg, *refspecs, delete=False):
    remote = T.remote_of(cfg)
    if not remote:
        return
    args = ["push", remote] + (["--delete"] if delete else []) + list(refspecs)
    T.retry(lambda: T.git(root, *args), attempts=4, delay=2)


def run_tests(cwd, command: str, label: str):
    print(f"[trio] running {label}: {command}")
    r = subprocess.run(command, shell=True, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=60 * 30)
    if r.returncode != 0:
        tail = (r.stdout + "\n" + r.stderr).strip()[-3000:]
        raise Refused(f"{label} failed (exit {r.returncode}):\n{tail}")


def temp_worktree(root, ref) -> Path:
    p = T.runtime_dir(root) / "tmp" / f"wt-{uuid.uuid4().hex[:8]}"
    p.parent.mkdir(parents=True, exist_ok=True)
    # check the files out with Trio's settings (core.autocrlf=false), the same ones every later git call
    # inside the worktree uses: under the human's autocrlf=true they would look modified there
    env = {"GIT_CONFIG_COUNT": str(len(T.BASE_GIT_CONFIG))}
    for i, (k, v) in enumerate(T.BASE_GIT_CONFIG.items()):
        env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"] = k, v
    T.git(root, "worktree", "add", "--detach", str(p), ref, env=env)
    return p


def drop_worktree(root, p: Path):
    def _rm():
        T.git(root, "worktree", "remove", "--force", str(p))
    try:
        T.retry(_rm, attempts=5, delay=0.5)
    except Exception:
        shutil.rmtree(p, ignore_errors=True)
        T.git(root, "worktree", "prune", check=False)


def merge_into(root, cfg, target: str, source: str, message: str, role="architect", no_ff=True, body: str = ""):
    """Merge `source` into branch `target` without disturbing anybody's checkout.
    Returns the new tip of target."""
    env = None  # the human's own git identity; Trio settings are added automatically inside .agents/ checkouts
    msg_args = ["-m", message] + (["-m", body] if body else [])
    ff = ["--no-ff"] if no_ff else []
    loc = T.checked_out_at(root, target)
    if loc:
        if not T.is_clean(loc):
            raise Refused(f"'{target}' is checked out at {loc} with uncommitted changes. "
                          "Ask the human to commit or stash them first.")
        r = T.git(loc, "merge", *ff, *msg_args, source, check=False, env=env)
        if r.returncode != 0:
            T.git(loc, "merge", "--abort", check=False)
            raise Refused(f"merging {source} into {target} conflicts:\n{r.stdout}{r.stderr}")
        new = T.rev(root, target)
        if new != T.rev(root, source):  # a merge commit Trio made (a fast-forward makes none)
            T.note_trio_commit(root, new)
        return new
    old = T.rev(root, target)
    tmp = temp_worktree(root, target)
    try:
        r = T.git(tmp, "merge", *ff, *msg_args, source, check=False, env=env)
        if r.returncode != 0:
            T.git(tmp, "merge", "--abort", check=False)
            raise Refused(f"merging {source} into {target} conflicts:\n{r.stdout}{r.stderr}")
        new = T.git_out(tmp, "rev-parse", "HEAD")
        T.git(root, "update-ref", f"refs/heads/{target}", new, old)
        if new != T.rev(root, source):  # a merge commit Trio made (a fast-forward makes none)
            T.note_trio_commit(root, new)
        return new
    finally:
        drop_worktree(root, tmp)


def secret_gate(root, cfg, cwd, base, head, step):
    """Public projects: refuse when any commit in base..head adds secrets or personal data."""
    try:
        S.gate_range(root, cfg, cwd, base, head, step)
    except ValueError as e:
        raise Refused(str(e))


# subcommands that make commits or merges: they need the human's git identity (Trio never invents one)
COMMITTING = {"open-prompt", "land", "commit-records", "close-prompt", "sync-main", "release", "revert-prompt"}


def change_title(title: str) -> str:
    """The prompt record's heading without Trio's own prefix: '# Prompt 0007: Add login form' -> 'Add login form'."""
    t = re.sub(r"^\s*Prompt\s+\d+\s*[:.-]\s*", "", str(title or "")).strip()
    return (t[:1].upper() + t[1:]) if t else ""


def branch_title(branch: str) -> str:
    """'feat/login-form' -> 'Login form' (fallback when the prompt record has no title)."""
    t = branch.rsplit("/", 1)[-1].replace("-", " ").strip()
    return t[:1].upper() + t[1:]


def records_branch(root, number) -> str | None:
    """Architect's records branch for prompt `number`, if it exists."""
    b = T.work_branches(root, None, number, "architect")
    return b[0] if b else None


def new_records_branch(root, cfg, prompt_branch) -> str:
    return T.unique_branch(root, f"{prompt_branch}-notes", cfg)


def ensure_role_worktree(root, cfg, role, start_ref) -> Path:
    wt = T.worktree_path(root, cfg, role)
    if not (wt / ".git").exists():
        wt.parent.mkdir(parents=True, exist_ok=True)
        T.git(root, "worktree", "prune", check=False)
        T.git(root, "worktree", "add", "--detach", str(wt), start_ref, env=T.git_config_env(cfg))
    return wt


# ------------------------------------------------------------------ commands
def next_number(root, cfg) -> str:
    nums = [0]
    for ref in (cfg["git"]["dev_branch"], T.idle_records(root), T.open_prompt(root, cfg)):
        if ref and T.rev(root, ref):
            nums += [int(r["number"]) for r in R.prompt_records(root, ref) if r["number"].isdigit()]
    for b in T.open_prompt_branches(root, cfg):
        n = T.prompt_number(root, b)
        if n.isdigit():
            nums.append(int(n))
    return f"{max(nums) + 1:04d}"


def cmd_next_number(root, cfg, a):
    print(next_number(root, cfg))


def record_text(num: str, title: str, branch: str, body: str) -> str:
    """The prompt record: a filled-in header, then Architect's body (original prompt, plan), then ## Summary."""
    body = body.strip("\n")
    lines = body.splitlines()
    if lines and lines[0].startswith("# "):  # a header the Architect wrote itself is replaced
        lines = [l for l in lines[1:] if not re.match(r"(Status|Branch|Opened):", l)]
    body = "\n".join(lines).strip("\n")
    if "## Summary" not in body:
        body += "\n\n## Summary\n"
    return (f"# Prompt {num}: {title}\nStatus: open\nBranch: {branch}\nOpened: {T.now_iso()[:10]}\n\n"
            f"{body.rstrip()}\n")


def cmd_open_prompt(root, cfg, a):
    if T.open_prompt(root, cfg):
        raise Refused(f"prompt {T.open_prompt(root, cfg)} is still open. Only one prompt runs at a time; "
                      "add the new one to .agents/queue.yaml instead.")
    if a.title is None:  # open-prompt "Title" --record FILE: the number is taken automatically
        a.number, a.title = None, a.number
    if not a.title:
        raise Refused("give the title of the change: open-prompt \"Add login form validation\" --record <file>")
    body = None
    if a.record:
        try:
            body = Path(a.record).read_text("utf-8")
        except OSError as e:
            raise Refused(f"cannot read the record body {a.record}: {e}")
    elif not a.number:
        raise Refused("give --record <file> (the prompt's original text and plan), or the prompt number")
    num = (a.number or next_number(root, cfg)).zfill(4)
    want = a.branch or T.branch_name(a.title)
    if not T.valid_branch_name(root, want):
        raise Refused(f"'{want}' is not a valid branch name")
    dev = cfg["git"]["dev_branch"]
    env = T.git_config_env(cfg)
    with T.FileLock(T.runtime_dir(root) / "merge.lock"):
        arch = ensure_role_worktree(root, cfg, "architect", dev)
        if not T.is_clean(arch):
            raise Refused(f"the Architect worktree {arch} has uncommitted changes; commit the prompt record first.")
        start = dev
        idle = T.idle_records(root)
        if idle:
            if T.current_branch(arch) != idle:
                T.git(arch, "switch", idle, env=env)
            r = T.git(arch, "rebase", dev, check=False, env=env)
            if r.returncode != 0:
                T.git(arch, "rebase", "--abort", check=False)
                raise Refused(f"rebasing Architect's idle records onto {dev} conflicts:\n{r.stdout}{r.stderr}")
            start = T.rev(root, idle)
        pbranch = T.unique_branch(root, want, cfg)
        T.git(root, "branch", pbranch, start)
        T.mark_branch(root, pbranch, num)
        rb = T.switch_marked(arch, root, new_records_branch(root, cfg, pbranch), pbranch, num, "architect", env)
        if idle:
            T.git(root, "branch", "-D", idle)
        push(root, cfg, pbranch)
    if body is None:
        print(f"[trio] opened {pbranch} from {dev}. Architect records branch: {rb}")
        if pbranch != want:
            print(f"[trio] '{want}' was taken, so the branch is {pbranch}. Put that in the prompt record's Branch line.")
        return
    rel = f".agents/architect/prompts/{num}-{T.slugify(a.title, 40) or 'prompt'}.md"
    T.write_text(arch / rel, record_text(num, a.title, pbranch, body))
    msg = "Plan the change to " + a.title[:1].lower() + a.title[1:]
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        cmd_commit_records(root, cfg, argparse.Namespace(message=msg))
    try:
        Path(a.record).unlink()
    except OSError:
        pass
    print(f"[trio] opened prompt {num} on {pbranch}; plan recorded in {rel}")


def _changed_files(cwd, base, head="HEAD") -> list[str]:
    out = T.git_out(cwd, "diff", "--name-only", f"{base}...{head}")
    return [l for l in out.splitlines() if l]


def _net_lines(cwd, base, head="HEAD", exclude=()) -> int:
    out = T.git_out(cwd, "diff", "--numstat", f"{base}...{head}")
    total = 0
    for l in out.splitlines():
        parts = l.split("\t")
        if len(parts) == 3 and parts[0] != "-" and not any(parts[2].startswith(e) for e in exclude):
            total += int(parts[0]) + int(parts[1])
    return total


def classify_check(cfg, files: list[str], lines: int, claimed: str) -> tuple[str, list[str]]:
    """Return (effective class, reasons for promotion)."""
    reasons = []
    contract = str(cfg["paths"].get("contract") or "").replace("\\", "/")
    contract_dir = contract.rsplit("/", 1)[0] if "/" in contract else contract
    product = [f for f in files if not f.startswith(".agents/") or f.startswith(contract_dir + "/") or f == contract]
    for f in product:
        if contract and (f == contract or (contract_dir and f.startswith(contract_dir + "/"))):
            reasons.append(f"touches the contract ({f})")
        elif DEP_MANIFESTS.search(f):
            reasons.append(f"touches a dependency manifest or lockfile ({f})")
        elif SENSITIVE.search(f):
            reasons.append(f"touches migrations, auth, security or routing guards ({f})")
    if lines > int(cfg["limits"]["big_lines"]):
        reasons.append(f"{lines} changed lines > big_lines {cfg['limits']['big_lines']}")
    if len(product) > int(cfg["limits"]["big_files"]):
        reasons.append(f"{len(product)} files > big_files {cfg['limits']['big_files']}")
    runtime_src = [f for f in product if not NON_RUNTIME.search(f)]
    if claimed == "trivial" and runtime_src:
        reasons.append("claims trivial (no change entry) but changes runtime source: " + ", ".join(runtime_src[:5]))
    if reasons and any(not r.startswith("claims trivial") for r in reasons):
        return "big", reasons
    if claimed == "trivial" and runtime_src:
        return "medium", reasons
    return claimed, reasons


def cmd_land(root, cfg, a):
    role = a.role or os.environ.get("TRIO_ROLE") or "architect"
    if role not in T.ROLES:
        raise Refused(f"unknown role {role}")
    wt = Path(a.worktree or os.environ.get("TRIO_WORKTREE") or T.worktree_path(root, cfg, role))
    prompt = T.open_prompt(root, cfg)
    if not prompt:
        raise Refused("no prompt branch is open")
    num = T.prompt_number(root, prompt)
    env = T.git_config_env(cfg)
    with T.FileLock(T.runtime_dir(root) / "merge.lock"):
        branch = T.current_branch(wt)
        if not branch:
            raise Refused(f"{wt} is not on a branch; commit your work on a branch of your own and retry")
        meta = T.branch_meta(root).get(branch)
        if meta is None and T.is_within(wt, T.worktree_path(root, cfg, role)) and branch not in (
                cfg["git"]["main_branch"], cfg["git"]["dev_branch"]):
            T.mark_branch(root, branch, num, role)  # a branch the role made itself in its own worktree
            meta = {"task": num, "role": role}
        if not meta or meta.get("role") != role or meta.get("task") != num:
            raise Refused(f"{wt} is on '{branch}', not a branch of {role} for the open prompt ({prompt})")
        if not T.is_clean(wt):
            raise Refused("commit (or revert) your changes before landing")
        r = T.git(wt, "rebase", prompt, check=False, env=env)
        if r.returncode != 0:
            T.git(wt, "rebase", "--abort", check=False)
            raise Refused(f"rebasing {branch} onto {prompt} conflicts; resolve on your branch and retry:\n{r.stdout}{r.stderr}")
        ahead = int(T.git_out(wt, "rev-list", "--count", f"{prompt}..HEAD"))
        if ahead == 0:
            print(f"[trio] {branch} has nothing new; nothing to land.")
            _retire_branch(root, cfg, wt, role, branch, prompt, num, env)
            return
        # 1) identity and ownership per commit: every commit carries the human's own git identity, no trailers
        name, mail = T.git_identity(root)
        log = T.git_out(wt, "log", "-z", "--format=%H%x09%an%x09%ae%x09%cn%x09%ce%x09%B", f"{prompt}..HEAD")
        for rec in [r for r in log.split("\0") if r.strip()]:
            sha, an, ae, cn, ce, body = (rec.strip("\n").split("\t", 5) + [""] * 6)[:6]
            for who, n, m in (("author", an, ae), ("committer", cn, ce)):
                if (n, m) != (name, mail):
                    raise Refused(f"commit {sha[:8]} has {who} '{n} <{m}>', not your git identity '{name} <{mail}>'. "
                                  "Commit without author overrides (no --author, no GIT_AUTHOR_*/GIT_COMMITTER_*), "
                                  "then rewrite the branch: git rebase --exec \"git commit --amend --no-edit --reset-author\" "
                                  f"{prompt}")
            bad = T.message_problem(root, body)
            if bad:
                raise Refused(f"commit {sha[:8]}'s message is refused: {bad}. Reword it without trailers "
                              "(git commit --amend, or git rebase -i on your own branch).")
            files = T.git_out(wt, "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", sha).splitlines()
            for f in files:
                o = T.owner_of(cfg, f)
                if o != role:
                    raise Refused(f"commit {sha[:8]} changes '{f}', owned by {o or 'no role'}, not {role}")
        secret_gate(root, cfg, wt, prompt, "HEAD", f"landing {branch}")
        files = _changed_files(wt, prompt)
        if role != "architect":
            # 2) tests
            cmd = T.role_test_command(cfg, role)
            if cmd and not a.skip_tests:
                run_tests(wt, cmd, f"{role} tests")
            # 3) classification
            entries = [c for c in R.changes_at(root, branch, role)
                       if c.get("branch") == branch and str(c.get("status", "active")).lower() in ("active", "merged")]
            classes = {str(c.get("class", "")).lower() for c in entries}
            claimed = "big" if "big" in classes else "medium" if "medium" in classes else "trivial"
            excl = [".agents/architect", ".agents/backend", ".agents/frontend", ".agents/ops"]
            if cfg["paths"].get("api_client"):
                excl.append(str(cfg["paths"]["api_client"]))
            lines = _net_lines(wt, prompt, exclude=tuple(excl))
            eff, reasons = classify_check(cfg, files, lines, claimed)
            if claimed == "trivial" and eff != "trivial":
                raise Refused("this branch changes runtime source but has no change entry. Register a "
                              f"{eff} entry for branch {branch} in your changes.yaml. " + "; ".join(reasons))
            if eff == "big" and claimed != "big":
                raise Refused("AUTO-PROMOTED TO BIG: " + "; ".join(reasons) + ". Reclassify the entry as big, "
                              "commit, and exit with state AWAITING_REVIEW.")
            # 4) big-change gate
            reviews = R.reviews_at(root, prompt)
            rv = reviews.get("reviews") or {}
            pid = P.compute(root, cfg, prompt, branch)
            for c in entries:
                if str(c.get("class")).lower() != "big":
                    continue
                v = rv.get(c.get("id")) or {}
                if v.get("verdict") != "reviewed-ok":
                    raise Refused(f"AWAITING_REVIEW: big change {c.get('id')} has no reviewed-ok verdict on {prompt} "
                                  f"(patch_id {pid}).")
                if str(v.get("patch_id")) != str(pid):
                    raise Refused(f"AWAITING_REVIEW: the diff changed since review of {c.get('id')} "
                                  f"(reviewed {v.get('patch_id')}, now {pid}).")
            # 5) unreviewed cap
            un = R.unreviewed(R.changes_at(root, branch, role), reviews)
            cap = int(cfg["limits"]["unreviewed_cap"])
            if len(un) > cap:
                raise Refused(f"AWAITING_REVIEW: {len(un)} unreviewed entries exceed the cap of {cap}: "
                              + ", ".join(str(c.get("id")) for c in un))
        # 6) fast-forward the prompt branch
        old = T.rev(root, prompt)
        new = T.git_out(wt, "rev-parse", "HEAD")
        if T.git(root, "merge-base", "--is-ancestor", old, new, check=False).returncode != 0:
            raise Refused(f"{prompt} moved; run land again")
        T.git(root, "update-ref", f"refs/heads/{prompt}", new, old)
        push(root, cfg, prompt)
        print(f"[trio] landed {branch} ({ahead} commit(s)) into {prompt} at {new[:8]}")
        _retire_branch(root, cfg, wt, role, branch, prompt, num, env)


def _retire_branch(root, cfg, wt, role, branch, prompt, num, env):
    T.git(wt, "switch", "--detach", prompt, env=env)
    T.git(root, "branch", "-D", branch)
    push(root, cfg, branch, delete=True) if T.remote_of(cfg) and _remote_has(root, cfg, branch) else None
    if role == "architect":
        rb = T.switch_marked(wt, root, new_records_branch(root, cfg, prompt), prompt, num, "architect", env)
        print(f"[trio] Architect continues on {rb}")


def _remote_has(root, cfg, branch) -> bool:
    r = T.git(root, "ls-remote", "--heads", T.remote_of(cfg), branch, check=False)
    return bool(r.stdout.strip())


def cmd_commit_records(root, cfg, a):
    """Commit everything in the Architect worktree (records only), as the human's own git identity."""
    arch = T.worktree_path(root, cfg, "architect")
    br = T.current_branch(arch)
    if not br or T.branch_role(root, br) != "architect":
        raise Refused(f"the Architect worktree is on '{br}', not an Architect records branch; run /trio:start to repair")
    bad = T.message_problem(root, a.message)
    if bad:
        raise Refused(f"the commit message is refused: {bad}. Commits carry no trailers or attribution lines.")
    env = T.git_config_env(cfg)
    T.git(arch, "add", "-A", "--", ".agents/architect")
    other = T.git_out(arch, "status", "--porcelain")
    stray = [l for l in other.splitlines() if not l[3:].startswith(".agents/architect/")]
    if stray:
        raise Refused("the Architect worktree has changes outside .agents/architect/: " + "; ".join(stray[:5]))
    if not T.git_out(arch, "diff", "--cached", "--name-only"):
        print("[trio] nothing to commit")
        return
    if S.is_public(cfg):
        found = S.scan_staged(arch, S.load_allow(root, cfg))
        if found:
            raise Refused(S.refusal(found, "committing Architect's records"))
    T.git(arch, "commit", "-m", a.message, env=env)
    print(f"[trio] committed Architect records on {br}: {T.git_out(arch, 'rev-parse', '--short', 'HEAD')}")


# ------------------------------------------------------------------ grouped commits
# A finished prompt reaches dev as a handful of commits, not every step every role made: one commit per part of
# the project that changed (plan and records, server side, user interface, build and deployment), then the merge.
GROUP_ORDER = ("architect", "backend", "frontend", "architect-ops", None)
GROUP_LABEL = {"backend": "server side", "frontend": "user interface", "architect-ops": "build and deployment",
               None: "shared files"}
MAX_BODY_LINES = 20


def commit_mode(cfg) -> str:
    """git.prompt_commits: 'grouped' (default: a few commits per prompt) or 'all' (keep every step's commit)."""
    m = str((cfg.get("git") or {}).get("prompt_commits") or "grouped").lower()
    return m if m in ("grouped", "all") else "grouped"


def release_mode(cfg) -> str:
    """git.release: 'ask' (default: the human says yes to every dev -> main merge) or 'auto' (local-only projects
    merge dev into main after each prompt). Only the human sets it."""
    m = str((cfg.get("git") or {}).get("release") or "ask").lower()
    return m if m in ("ask", "auto") else "ask"


def _lower_first(t: str) -> str:
    return t[:1].lower() + t[1:] if t[1:2].islower() or len(t) < 2 else t


def group_message(group, title: str, subjects: list[str]) -> str:
    """Subject (and body listing the steps it gathers) for one grouped commit. No Trio terms or role names."""
    steps = list(dict.fromkeys(s for s in subjects if s))
    if group == "architect":
        subject = "Plan the change to " + _lower_first(title)
    elif len(steps) == 1:
        return steps[0]
    else:
        subject = f"{title}: {GROUP_LABEL[group]}"
    if len(steps) > MAX_BODY_LINES:
        steps = steps[:MAX_BODY_LINES - 1] + [f"and {len(steps) - MAX_BODY_LINES + 1} more steps"]
    return subject + ("\n\n" + "\n".join("- " + s for s in steps) if steps else "")


def group_commits(root, cfg, prompt: str, base: str, title: str) -> int:
    """Rewrite base..prompt as one commit per group of files (by owner), in GROUP_ORDER, with the same final tree.
    Returns the number of commits now on the prompt branch, or 0 when it was left as it was."""
    old = T.rev(root, prompt)
    if T.checked_out_at(root, prompt) or T.git(root, "merge-base", "--is-ancestor", base, old,
                                                check=False).returncode != 0:
        return 0
    files = [f for f in T.git_out(root, "diff", "--no-renames", "--name-only", "-z", base, old).split("\0") if f]
    if not files:
        return 0
    groups: dict = {}
    for f in files:
        groups.setdefault(T.owner_of(cfg, f) if T.owner_of(cfg, f) in GROUP_ORDER else None, []).append(f)
    # which step's subject belongs to which group: by the owner of the first file the step changed
    subjects: dict = {}
    for line in T.git_out(root, "log", "--reverse", "--no-merges", "--format=%H%x09%s", f"{base}..{old}").splitlines():
        sha, _, subj = line.partition("\t")
        changed = T.git_out(root, "diff-tree", "--no-commit-id", "--no-renames", "--name-only", "-r", sha).splitlines()
        if changed:
            o = T.owner_of(cfg, changed[0])
            subjects.setdefault(o if o in GROUP_ORDER else None, []).append(subj.strip())
    order = [g for g in GROUP_ORDER if g in groups]
    commits = int(T.git_out(root, "rev-list", "--count", f"{base}..{old}"))
    if commits <= len(order):
        return 0  # already as few commits as grouping would make
    tip = {}
    for entry in T.git_out(root, "ls-tree", "-r", "-z", "--full-tree", old).split("\0"):
        if entry:
            meta, _, path = entry.partition("\t")
            mode, _, sha = meta.split(" ")
            tip[path] = (mode, sha)
    index = T.runtime_dir(root) / f"group-{uuid.uuid4().hex[:8]}.index"
    env = {"GIT_INDEX_FILE": str(index)}
    try:
        T.git(root, "read-tree", base, env=env)
        parent = T.rev(root, base)
        for g in order:
            info = "".join((f"{tip[f][0]} {tip[f][1]}\t{f}\0" if f in tip else f"0 {'0' * 40}\t{f}\0")
                           for f in groups[g])
            T.git(root, "update-index", "-z", "--index-info", env=env, input=info)
            tree = T.git_out(root, "write-tree", env=env)
            msg = group_message(g, title, subjects.get(g, []))
            if T.message_problem(root, msg):
                return 0
            parent = T.git_out(root, "commit-tree", tree, "-p", parent, "-m", msg)
        if T.git_out(root, "rev-parse", f"{parent}^{{tree}}") != T.git_out(root, "rev-parse", f"{old}^{{tree}}"):
            return 0  # never change what the prompt delivers
        T.git(root, "update-ref", f"refs/heads/{prompt}", parent, old)
    finally:
        try:
            index.unlink()
        except OSError:
            pass
    return len(order)


def cmd_close_prompt(root, cfg, a):
    prompt = T.open_prompt(root, cfg)
    if not prompt:
        raise Refused("no prompt branch is open")
    num = T.prompt_number(root, prompt)
    dev = cfg["git"]["dev_branch"]
    arch = T.worktree_path(root, cfg, "architect")
    rb = records_branch(root, num)
    # land Architect's own outstanding records first
    if rb and int(T.git_out(root, "rev-list", "--count", f"{prompt}..{rb}")) > 0:
        a2 = argparse.Namespace(role="architect", worktree=str(arch), skip_tests=True)
        cmd_land(root, cfg, a2)
    left = [b for b in T.work_branches(root, cfg, num)
            if b != rb and int(T.git_out(root, "rev-list", "--count", f"{prompt}..{b}")) > 0]
    if left and not a.force:
        raise Refused("unlanded work branches remain: " + ", ".join(left) + " (land or abandon them, or pass --force)")
    recs = [r for r in R.prompt_records(root, prompt) if r["number"] == num]
    if not recs:
        raise Refused(f"no prompt record .agents/architect/prompts/{num}-*.md on {prompt}")
    if recs[0]["status"].lower() != "done" and not a.force:
        raise Refused(f"prompt record status is '{recs[0]['status']}', not 'done'. Finish step 4 of the prompt lifecycle first.")
    un = []
    reviews = R.reviews_at(root, prompt)
    for r in T.WORKERS:
        un += [c.get("id") for c in R.unreviewed(R.changes_at(root, prompt, r), reviews)]
    if un and not a.force:
        raise Refused("unreviewed entries on the prompt branch: " + ", ".join(map(str, un)) + ". Review them before closing.")
    title = change_title(recs[0]["title"]) or branch_title(prompt)
    with T.FileLock(T.runtime_dir(root) / "merge.lock"):
        if T.git(root, "merge-base", "--is-ancestor", dev, prompt, check=False).returncode != 0:
            print(f"[trio] {dev} moved since {prompt} was opened; merging {dev} into the prompt branch first")
            merge_into(root, cfg, prompt, dev, f"Merge {dev} into {prompt}", no_ff=False)
        secret_gate(root, cfg, root, dev, prompt, f"merging {prompt} into {dev}")
        if not a.skip_tests:
            tmp = temp_worktree(root, prompt)
            try:
                for r in T.WORKERS:
                    cmd = T.role_test_command(cfg, r)
                    if cmd:
                        run_tests(tmp, cmd, f"{r} tests on {prompt}")
            finally:
                drop_worktree(root, tmp)
        if commit_mode(cfg) == "grouped":
            before = int(T.git_out(root, "rev-list", "--count", f"{dev}..{prompt}"))
            n = group_commits(root, cfg, prompt, dev, title)
            if n:
                print(f"[trio] grouped {before} commits on {prompt} into {n}")
        summary = recs[0]["summary"]
        new = merge_into(root, cfg, dev, prompt, title, body=summary)
        push(root, cfg, dev)
        # clean up branches
        for w in T.worktrees(root):
            br = str(w.get("branch", "")).removeprefix("refs/heads/")
            if br == prompt or br in T.work_branches(root, cfg, num):
                T.git(w["worktree"], "switch", "--detach", check=False)
        for b in T.work_branches(root, cfg, num) + [prompt]:
            T.git(root, "branch", "-D", b, check=False)
            if T.remote_of(cfg) and _remote_has(root, cfg, b):
                push(root, cfg, b, delete=True)
        if (arch / ".git").exists():
            T.switch_idle_records(arch, root, dev, env=T.git_config_env(cfg))
    print(f"[trio] merged {prompt} into {dev} as {new[:8]} ('{title}')")
    if release_mode(cfg) == "auto" and not T.remote_of(cfg):
        # the tests just passed on this very tree (the --no-ff merge keeps the prompt branch's content)
        try:
            cmd_release(root, cfg, argparse.Namespace(yes=True, local=False, skip_tests=True, auto=True))
            return
        except (Refused, T.GitError, subprocess.CalledProcessError) as e:
            print(f"[trio] automatic release stopped: {e}")
    cmd_release_info(root, cfg, a)


def cmd_sync_main(root, cfg, a):
    main_b, dev = cfg["git"]["main_branch"], cfg["git"]["dev_branch"]
    remote = T.remote_of(cfg)
    if remote:
        T.git(root, "fetch", remote, check=False)
        rm = f"{remote}/{main_b}"
        if T.rev(root, rm) and T.rev(root, main_b) and \
                T.git(root, "merge-base", "--is-ancestor", main_b, rm, check=False).returncode == 0 and \
                T.rev(root, main_b) != T.rev(root, rm) and not T.checked_out_at(root, main_b):
            T.git(root, "update-ref", f"refs/heads/{main_b}", T.rev(root, rm))  # fast-forward local main only
    if not T.branch_exists(root, dev):
        T.git(root, "branch", dev, main_b)
        push(root, cfg, dev)
        print(f"[trio] created {dev} from {main_b}")
        return
    if T.git(root, "merge-base", "--is-ancestor", main_b, dev, check=False).returncode == 0:
        print(f"[trio] {dev} already contains {main_b}")
        return
    with T.FileLock(T.runtime_dir(root) / "merge.lock"):
        new = merge_into(root, cfg, dev, main_b, f"Sync {main_b} into {dev}", no_ff=False)
        push(root, cfg, dev)
    print(f"[trio] merged {main_b} into {dev} ({new[:8]})")


def released_prompts(root, cfg) -> list[tuple[str, str]]:
    """(title, sha) of each change merged into dev since main: the first-parent merges on dev, minus the merges
    that only brought main in (their second parent is already on main)."""
    main_b, dev = cfg["git"]["main_branch"], cfg["git"]["dev_branch"]
    out = T.git_out(root, "log", "--merges", "--first-parent", "--format=%H%x09%P%x09%s", f"{main_b}..{dev}",
                    check=False)
    res = []
    for line in reversed(out.splitlines()):
        sha, parents, subj = (line.split("\t", 2) + ["", ""])[:3]
        ps = parents.split()
        if len(ps) > 1 and T.git(root, "merge-base", "--is-ancestor", ps[1], main_b, check=False).returncode == 0:
            continue
        res.append((subj, sha))
    return res


def release_title(prompts) -> str:
    if not prompts:
        return "Release"
    titles = [t for t, _ in prompts]
    joined = "; ".join(titles)
    if len(titles) == 1 or len(joined) <= 60:
        return f"Release: {joined}"
    more = len(titles) - 1
    return f"Release: {titles[0]} and {more} more change{'s' if more > 1 else ''}"


def release_body(root, cfg, prompts) -> str:
    lines = []
    for title, sha in prompts:
        body = T.git_out(root, "log", "-1", "--format=%b", sha, check=False).strip()
        lines.append(f"## {title}\n\n{body or '(no summary)'}\n")
    return "\n".join(lines)


def github_slug(root, cfg) -> str | None:
    remote = T.remote_of(cfg)
    if not remote:
        return None
    url = T.git_out(root, "remote", "get-url", remote, check=False)
    m = re.search(r"github\.com[:/]+([^/]+)/([^/]+?)(\.git)?/?$", url)
    return f"{m.group(1)}/{m.group(2)}" if m else None


def cmd_release_info(root, cfg, a):
    main_b, dev = cfg["git"]["main_branch"], cfg["git"]["dev_branch"]
    ahead = int(T.git_out(root, "rev-list", "--count", f"{main_b}..{dev}", check=False) or 0)
    prompts = released_prompts(root, cfg)
    if ahead == 0:
        print(f"[trio] {dev} is level with {main_b}; nothing to release.")
        return
    title = release_title(prompts)
    print(f"[trio] {dev} is {ahead} commit(s) ahead of {main_b}; changes: " +
          ("; ".join(t for t, _ in prompts) or "none (other commits only)"))
    if T.remote_of(cfg):
        body_file = T.runtime_dir(root) / "pr-body.md"
        T.write_text(body_file, release_body(root, cfg, prompts))
        slug_ = github_slug(root, cfg)
        print("Offer: Open a pull request from dev to main?")
        print(f'  gh pr create --base {main_b} --head {dev} --title "{title}" --body-file .agents/runtime/pr-body.md')
        print("  gh pr merge <number> --merge      # the human runs this; Trio never does")
        if slug_:
            print(f"  https://github.com/{slug_}/compare/{main_b}...{dev}?expand=1")
    else:
        print(f"Offer: Merge {dev} into {main_b}?")
        print(f'  git switch {main_b} && git merge --no-ff {dev} -m "{title}"')


def cmd_release(root, cfg, a):
    if not a.yes:
        raise Refused("release needs --yes, given only after the human explicitly said yes to merging dev into main")
    if T.remote_of(cfg) and not a.local:
        raise Refused("a remote is configured: offer the pull request (merge.py open-pr) instead of a local release")
    main_b, dev = cfg["git"]["main_branch"], cfg["git"]["dev_branch"]
    if int(T.git_out(root, "rev-list", "--count", f"{main_b}..{dev}")) == 0:
        print(f"[trio] nothing to release: {dev} is level with {main_b}")
        return
    loc = T.checked_out_at(root, main_b)
    if loc and not T.is_clean(loc):
        raise Refused(f"{main_b} is checked out at {loc} with uncommitted changes. Please commit or stash them first.")
    secret_gate(root, cfg, root, main_b, dev, f"releasing {dev} into {main_b}")
    if not a.skip_tests:
        tmp = temp_worktree(root, dev)
        try:
            for r in T.WORKERS:
                cmd = T.role_test_command(cfg, r)
                if cmd:
                    run_tests(tmp, cmd, f"{r} tests on {dev}")
        finally:
            drop_worktree(root, tmp)
    prompts = released_prompts(root, cfg)
    title = release_title(prompts)
    with T.FileLock(T.runtime_dir(root) / "merge.lock"):
        new = merge_into(root, cfg, main_b, dev, title, body=release_body(root, cfg, prompts))
    how = " (automatic release, git.release: auto)" if getattr(a, "auto", False) else ""
    print(f"[trio] {title}: merged {dev} into {main_b} at {new[:8]}{how}")
    print(f"  (equivalent to: git switch {main_b} && git merge --no-ff {dev} -m \"{title}\")")


def _github_token(root) -> str | None:
    for k in ("GH_TOKEN", "GITHUB_TOKEN"):
        if os.environ.get(k):
            return os.environ[k]
    r = subprocess.run(["git", "credential", "fill"], cwd=str(root), input="protocol=https\nhost=github.com\n\n",
                       capture_output=True, text=True, timeout=120)
    for line in r.stdout.splitlines():
        if line.startswith("password="):
            return line.split("=", 1)[1]
    return None


def _api(method, url, token, data=None):
    req = urllib.request.Request(url, method=method, data=json.dumps(data).encode() if data is not None else None)
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("User-Agent", "trio-plugin")
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode() or "null")


def cmd_open_pr(root, cfg, a):
    remote = T.remote_of(cfg)
    if not remote:
        raise Refused("no remote configured (git.remote: none). Local-only projects use: merge.py release --yes")
    main_b, dev = cfg["git"]["main_branch"], cfg["git"]["dev_branch"]
    secret_gate(root, cfg, root, main_b, dev, f"pushing {dev} and opening the {dev} -> {main_b} pull request")
    push(root, cfg, dev)
    prompts = released_prompts(root, cfg)
    title = release_title(prompts)
    body = release_body(root, cfg, prompts)
    body_file = T.runtime_dir(root) / "pr-body.md"
    T.write_text(body_file, body)
    slug_ = github_slug(root, cfg)
    if not slug_:
        raise Refused("the remote is not a GitHub repository")
    owner = slug_.split("/")[0]
    if shutil.which("gh"):
        lst = subprocess.run(["gh", "pr", "list", "--repo", slug_, "--base", main_b, "--head", dev, "--state", "open",
                              "--json", "number,url"], capture_output=True, text=True)
        existing = json.loads(lst.stdout or "[]") if lst.returncode == 0 else []
        if existing:
            subprocess.run(["gh", "pr", "edit", str(existing[0]["number"]), "--repo", slug_, "--title", title,
                            "--body-file", str(body_file)], check=True)
            print(f"[trio] updated {existing[0]['url']}")
        else:
            r = subprocess.run(["gh", "pr", "create", "--repo", slug_, "--base", main_b, "--head", dev, "--title", title,
                                "--body-file", str(body_file)], capture_output=True, text=True, check=True)
            print(f"[trio] opened {r.stdout.strip()}")
        return
    token = _github_token(root)
    if not token:
        raise Refused("no GitHub credentials found (install the GitHub CLI or sign in to git for github.com)")
    api = f"https://api.github.com/repos/{slug_}"
    existing = _api("GET", f"{api}/pulls?state=open&base={main_b}&head={owner}:{dev}", token)
    if existing:
        pr = _api("PATCH", f"{api}/pulls/{existing[0]['number']}", token, {"title": title, "body": body})
        print(f"[trio] updated {pr['html_url']}")
    else:
        pr = _api("POST", f"{api}/pulls", token, {"title": title, "body": body, "head": dev, "base": main_b})
        print(f"[trio] opened {pr['html_url']}")


def cmd_abandon_prompt(root, cfg, a):
    if not a.yes:
        raise Refused("abandon-prompt deletes the prompt and work branches; pass --yes after the human confirms")
    prompt = T.open_prompt(root, cfg)
    if not prompt:
        raise Refused("no prompt branch is open")
    num = T.prompt_number(root, prompt)
    with T.FileLock(T.runtime_dir(root) / "merge.lock"):
        branches = T.work_branches(root, cfg, num) + [prompt]
        for w in T.worktrees(root):
            br = str(w.get("branch", "")).removeprefix("refs/heads/")
            if br in branches:
                T.git(w["worktree"], "switch", "--detach", check=False)
        rb = records_branch(root, num)
        idle = None
        if rb:
            # keep Architect's records (with the abandoned prompt record) for the next prompt
            idle = T.idle_records(root) or T.unique_branch(root, IDLE_RECORDS)
            T.git(root, "branch", "-f", idle, rb)
            T.mark_branch(root, idle, T.IDLE_TASK, "architect")
        for b in branches:
            T.git(root, "branch", "-D", b, check=False)
            if T.remote_of(cfg) and _remote_has(root, cfg, b):
                push(root, cfg, b, delete=True)
        arch = T.worktree_path(root, cfg, "architect")
        if (arch / ".git").exists():
            if idle:
                T.git(arch, "switch", idle)
            else:
                T.switch_idle_records(arch, root, cfg["git"]["dev_branch"])
    print(f"[trio] abandoned {prompt}; dev is untouched.")


def cmd_revert_prompt(root, cfg, a):
    dev = cfg["git"]["dev_branch"]
    with T.FileLock(T.runtime_dir(root) / "merge.lock"):
        loc = T.checked_out_at(root, dev)
        if loc:
            if not T.is_clean(loc):
                raise Refused(f"{dev} is checked out at {loc} with uncommitted changes")
            T.git(loc, "revert", "-m", "1", "--no-edit", a.sha)
        else:
            old = T.rev(root, dev)
            tmp = temp_worktree(root, dev)
            try:
                T.git(tmp, "revert", "-m", "1", "--no-edit", a.sha)
                T.git(root, "update-ref", f"refs/heads/{dev}", T.git_out(tmp, "rev-parse", "HEAD"), old)
            finally:
                drop_worktree(root, tmp)
        T.note_trio_commit(root, T.rev(root, dev))
        push(root, cfg, dev)
    print(f"[trio] reverted {a.sha[:8]} on {dev}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("next-number")
    p = sp.add_parser("open-prompt")
    p.add_argument("number", help="prompt number (optional with --record), or the title when no number is given")
    p.add_argument("title", nargs="?", help="what the change does, as a commit subject: 'Add login form validation'")
    p.add_argument("--record", help="markdown with the prompt's '## Original prompt' and '## Plan'; Trio adds the "
                                    "header, writes the record and commits it")
    p.add_argument("--branch", help="branch name to use instead of the one derived from the title (e.g. fix/login)")
    p = sp.add_parser("land")
    p.add_argument("--role", choices=T.ROLES)
    p.add_argument("--worktree")
    p.add_argument("--skip-tests", action="store_true")
    p = sp.add_parser("commit-records")
    p.add_argument("-m", "--message", required=True)
    p = sp.add_parser("close-prompt")
    p.add_argument("--force", action="store_true")
    p.add_argument("--skip-tests", action="store_true")
    sp.add_parser("sync-main")
    sp.add_parser("release-info")
    p = sp.add_parser("release")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--local", action="store_true", help="release locally even though a remote is configured")
    p.add_argument("--skip-tests", action="store_true")
    sp.add_parser("open-pr")
    p = sp.add_parser("abandon-prompt")
    p.add_argument("--yes", action="store_true")
    p = sp.add_parser("revert-prompt")
    p.add_argument("sha")
    a = ap.parse_args(argv)
    try:
        root, cfg = ctx()
        if a.cmd in COMMITTING:
            T.require_identity(root)
        fn = globals()["cmd_" + a.cmd.replace("-", "_")]
        fn(root, cfg, a)
        return 0
    except (Refused, T.GitError, TimeoutError, urllib.error.URLError, subprocess.CalledProcessError) as e:
        print(f"[trio] REFUSED: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
