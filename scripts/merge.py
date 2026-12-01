"""Gated, serialized merges (spec §6.0, §7, §8).

Commands
  next-number                 print the next free prompt number (NNNN)
  open-prompt NNNN TITLE      create prompt/NNNN-title from dev (Architect)
  commit-records -m MSG       commit Architect's records in its worktree as trio-architect
  land                        land the current work branch of a role's worktree into the prompt branch
                              (runs from the worktree; role from TRIO_ROLE or --role)
  close-prompt                merge the finished prompt branch into dev with one --no-ff merge commit
  sync-main                   merge main into dev when main has commits dev lacks
  release-info                how far dev is ahead of main, and the release commands
  release --yes               local-only projects: merge dev into main (only after the human's explicit yes)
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

IDLE_RECORDS = "work/0000/architect/records"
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
    T.git(root, "worktree", "add", "--detach", str(p), ref)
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
    env = T.trio_identity(role)  # Trio settings are added automatically inside .agents/ checkouts only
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
        return T.rev(root, target)
    old = T.rev(root, target)
    tmp = temp_worktree(root, target)
    try:
        r = T.git(tmp, "merge", *ff, *msg_args, source, check=False, env=env)
        if r.returncode != 0:
            T.git(tmp, "merge", "--abort", check=False)
            raise Refused(f"merging {source} into {target} conflicts:\n{r.stdout}{r.stderr}")
        new = T.git_out(tmp, "rev-parse", "HEAD")
        T.git(root, "update-ref", f"refs/heads/{target}", new, old)
        return new
    finally:
        drop_worktree(root, tmp)


def prompt_title(prompt_branch, cfg) -> str:
    tail = prompt_branch[len(cfg["git"]["prompt_prefix"]):]
    return tail.split("-", 1)[1].replace("-", " ") if "-" in tail else tail


def slug(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:40].strip("-") or "untitled"


def records_branch(cfg, number) -> str:
    return f"{cfg['git']['work_prefix'].rstrip('/')}/{number}/architect/records"


def ensure_role_worktree(root, cfg, role, start_ref) -> Path:
    wt = T.worktree_path(root, cfg, role)
    if not (wt / ".git").exists():
        wt.parent.mkdir(parents=True, exist_ok=True)
        T.git(root, "worktree", "prune", check=False)
        T.git(root, "worktree", "add", "--detach", str(wt), start_ref, env=T.git_config_env(cfg))
    return wt


# ------------------------------------------------------------------ commands
def cmd_next_number(root, cfg, a):
    nums = [0]
    for ref in (cfg["git"]["dev_branch"], IDLE_RECORDS, T.open_prompt(root, cfg)):
        if ref and T.rev(root, ref):
            nums += [int(r["number"]) for r in R.prompt_records(root, ref) if r["number"].isdigit()]
    for b in T.open_prompt_branches(root, cfg):
        n = T.prompt_number(b, cfg)
        if n.isdigit():
            nums.append(int(n))
    print(f"{max(nums) + 1:04d}")


def cmd_open_prompt(root, cfg, a):
    if T.open_prompt(root, cfg):
        raise Refused(f"prompt {T.open_prompt(root, cfg)} is still open. Only one prompt runs at a time; "
                      "add the new one to .agents/queue.yaml instead.")
    num = a.number.zfill(4)
    title = slug(a.title)
    pbranch = f"{cfg['git']['prompt_prefix']}{num}-{title}"
    dev = cfg["git"]["dev_branch"]
    env = {**T.trio_identity("architect"), **T.git_config_env(cfg)}
    with T.FileLock(T.runtime_dir(root) / "merge.lock"):
        arch = ensure_role_worktree(root, cfg, "architect", dev)
        if not T.is_clean(arch):
            raise Refused(f"the Architect worktree {arch} has uncommitted changes; commit the prompt record first.")
        start = dev
        if T.branch_exists(root, IDLE_RECORDS):
            if T.current_branch(arch) != IDLE_RECORDS:
                T.git(arch, "switch", IDLE_RECORDS, env=env)
            r = T.git(arch, "rebase", dev, check=False, env=env)
            if r.returncode != 0:
                T.git(arch, "rebase", "--abort", check=False)
                raise Refused(f"rebasing Architect's idle records onto {dev} conflicts:\n{r.stdout}{r.stderr}")
            start = T.rev(root, IDLE_RECORDS)
        T.git(root, "branch", pbranch, start)
        rb = records_branch(cfg, num)
        T.git(arch, "switch", "-C", rb, pbranch, env=env)
        if T.branch_exists(root, IDLE_RECORDS):
            T.git(root, "branch", "-D", IDLE_RECORDS)
        push(root, cfg, pbranch)
    print(f"[trio] opened {pbranch} from {dev}. Architect records branch: {rb}")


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
    num = T.prompt_number(prompt, cfg)
    env = {**T.trio_identity(role), **T.git_config_env(cfg)}
    with T.FileLock(T.runtime_dir(root) / "merge.lock"):
        branch = T.current_branch(wt)
        want = f"{cfg['git']['work_prefix'].rstrip('/')}/{num}/{role}/"
        if not branch or not branch.startswith(want):
            raise Refused(f"{wt} is on '{branch}', not a work branch of {role} for prompt {num} ({want}...)")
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
        # 1) ownership per commit
        for line in T.git_out(wt, "log", "--format=%H%x09%an", f"{prompt}..HEAD").splitlines():
            sha, author = line.split("\t", 1)
            if author != f"trio-{role}":
                raise Refused(f"commit {sha[:8]} is authored by '{author}', not trio-{role}")
            files = T.git_out(wt, "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", sha).splitlines()
            for f in files:
                o = T.owner_of(cfg, f)
                if o != role:
                    raise Refused(f"commit {sha[:8]} changes '{f}', owned by {o or 'no role'}, not {role}")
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
        T.git(wt, "switch", "-C", records_branch(cfg, num), prompt, env=env)
        print(f"[trio] Architect continues on {records_branch(cfg, num)}")


def _remote_has(root, cfg, branch) -> bool:
    r = T.git(root, "ls-remote", "--heads", T.remote_of(cfg), branch, check=False)
    return bool(r.stdout.strip())


def cmd_commit_records(root, cfg, a):
    """Commit everything in the Architect worktree as trio-architect (records only)."""
    arch = T.worktree_path(root, cfg, "architect")
    br = T.current_branch(arch)
    if not br or not br.startswith(cfg["git"]["work_prefix"]) or "/architect/" not in br:
        raise Refused(f"the Architect worktree is on '{br}', not an Architect records branch; run /trio:start to repair")
    env = {**T.trio_identity("architect"), **T.git_config_env(cfg)}
    T.git(arch, "add", "-A", "--", ".agents/architect")
    other = T.git_out(arch, "status", "--porcelain")
    stray = [l for l in other.splitlines() if not l[3:].startswith(".agents/architect/")]
    if stray:
        raise Refused("the Architect worktree has changes outside .agents/architect/: " + "; ".join(stray[:5]))
    if not T.git_out(arch, "diff", "--cached", "--name-only"):
        print("[trio] nothing to commit")
        return
    T.git(arch, "commit", "-m", a.message, env=env)
    print(f"[trio] committed Architect records on {br}: {T.git_out(arch, 'rev-parse', '--short', 'HEAD')}")


def cmd_close_prompt(root, cfg, a):
    prompt = T.open_prompt(root, cfg)
    if not prompt:
        raise Refused("no prompt branch is open")
    num = T.prompt_number(prompt, cfg)
    dev = cfg["git"]["dev_branch"]
    arch = T.worktree_path(root, cfg, "architect")
    rb = records_branch(cfg, num)
    # land Architect's own outstanding records first
    if T.branch_exists(root, rb) and int(T.git_out(root, "rev-list", "--count", f"{prompt}..{rb}")) > 0:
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
    title = recs[0]["title"]
    title = re.sub(r"^Prompt\s+\d+:\s*", "", title)
    with T.FileLock(T.runtime_dir(root) / "merge.lock"):
        if T.git(root, "merge-base", "--is-ancestor", dev, prompt, check=False).returncode != 0:
            print(f"[trio] {dev} moved since {prompt} was opened; merging {dev} into the prompt branch first")
            merge_into(root, cfg, prompt, dev, f"Merge {dev} into {prompt}", no_ff=False)
        if not a.skip_tests:
            tmp = temp_worktree(root, prompt)
            try:
                for r in T.WORKERS:
                    cmd = T.role_test_command(cfg, r)
                    if cmd:
                        run_tests(tmp, cmd, f"{r} tests on {prompt}")
            finally:
                drop_worktree(root, tmp)
        summary = recs[0]["summary"]
        new = merge_into(root, cfg, dev, prompt, f"Prompt {num}: {title}", body=summary)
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
            T.git(arch, "switch", "-C", IDLE_RECORDS, dev, env={**T.trio_identity("architect"), **T.git_config_env(cfg)})
    print(f"[trio] merged {prompt} into {dev} as {new[:8]} ('Prompt {num}: {title}')")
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


def released_prompts(root, cfg) -> list[tuple[str, str, str]]:
    main_b, dev = cfg["git"]["main_branch"], cfg["git"]["dev_branch"]
    out = T.git_out(root, "log", "--merges", "--first-parent", "--format=%H%x09%s", f"{main_b}..{dev}", check=False)
    res = []
    for line in reversed(out.splitlines()):
        sha, _, subj = line.partition("\t")
        m = re.match(r"Prompt (\d+): (.*)", subj)
        if m:
            res.append((m.group(1), m.group(2), sha))
    return res


def release_title(prompts) -> str:
    if not prompts:
        return "Release"
    nums = [p[0] for p in prompts]
    return f"Release: prompt {nums[0]}" if len(nums) == 1 else f"Release: prompts {nums[0]}-{nums[-1]}"


def release_body(root, cfg, prompts) -> str:
    lines = []
    for num, title, sha in prompts:
        body = T.git_out(root, "log", "-1", "--format=%b", sha, check=False).strip()
        lines.append(f"## Prompt {num}: {title}\n\n{body or '(no summary)'}\n")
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
    print(f"[trio] {dev} is {ahead} commit(s) ahead of {main_b}; prompts: " +
          (", ".join(f"{n} ({t})" for n, t, _ in prompts) or "none (other commits only)"))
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
    print(f"[trio] {title}: merged {dev} into {main_b} at {new[:8]}")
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
    num = T.prompt_number(prompt, cfg)
    with T.FileLock(T.runtime_dir(root) / "merge.lock"):
        branches = T.work_branches(root, cfg, num) + [prompt]
        for w in T.worktrees(root):
            br = str(w.get("branch", "")).removeprefix("refs/heads/")
            if br in branches:
                T.git(w["worktree"], "switch", "--detach", check=False)
        rb = records_branch(cfg, num)
        if T.branch_exists(root, rb):
            # keep Architect's records (with the abandoned prompt record) for the next prompt
            T.git(root, "branch", "-f", IDLE_RECORDS, rb)
        for b in branches:
            T.git(root, "branch", "-D", b, check=False)
            if T.remote_of(cfg) and _remote_has(root, cfg, b):
                push(root, cfg, b, delete=True)
        arch = T.worktree_path(root, cfg, "architect")
        if (arch / ".git").exists():
            if T.branch_exists(root, IDLE_RECORDS):
                T.git(arch, "switch", IDLE_RECORDS)
            else:
                T.git(arch, "switch", "-C", IDLE_RECORDS, cfg["git"]["dev_branch"])
    print(f"[trio] abandoned {prompt}; dev is untouched.")


def cmd_revert_prompt(root, cfg, a):
    dev = cfg["git"]["dev_branch"]
    env = T.trio_identity("architect")
    with T.FileLock(T.runtime_dir(root) / "merge.lock"):
        loc = T.checked_out_at(root, dev)
        if loc:
            if not T.is_clean(loc):
                raise Refused(f"{dev} is checked out at {loc} with uncommitted changes")
            T.git(loc, "revert", "-m", "1", "--no-edit", a.sha, env=env)
        else:
            old = T.rev(root, dev)
            tmp = temp_worktree(root, dev)
            try:
                T.git(tmp, "revert", "-m", "1", "--no-edit", a.sha, env=env)
                T.git(root, "update-ref", f"refs/heads/{dev}", T.git_out(tmp, "rev-parse", "HEAD"), old)
            finally:
                drop_worktree(root, tmp)
        push(root, cfg, dev)
    print(f"[trio] reverted {a.sha[:8]} on {dev}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("next-number")
    p = sp.add_parser("open-prompt")
    p.add_argument("number")
    p.add_argument("title")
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
        fn = globals()["cmd_" + a.cmd.replace("-", "_")]
        fn(root, cfg, a)
        return 0
    except (Refused, T.GitError, TimeoutError, urllib.error.URLError, subprocess.CalledProcessError) as e:
        print(f"[trio] REFUSED: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
