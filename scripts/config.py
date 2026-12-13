"""trio.yaml rendering and the ways to change it.

No role edits .agents/trio.yaml with a file tool (spec §2.5). Architect updates the settings it is in charge of
(ownership of the roles, paths, commands, limits, models, dispatch, git.prompt_commits) in one call:
    python config.py update --json <file-with-changes> [--message "<commit subject>"]
which validates the change, writes .agents/trio.yaml, commits it on dev as the human, prints the diff and deletes
the JSON file when it is a scratch file under .agents/runtime/. Workers cannot run it.

Everything else stays the human's: security (visibility), schema_version, plugin_min_version, the branch names,
git.remote, git.release, worktrees and ownership.human. A change to those is not applied; Architect proposes it:
    python config.py propose --json <file-with-changes>      (writes .agents/runtime/trio.yaml.proposed)
    python config.py diff
and the human applies it in their own shell, or in Claude Code with a leading `!`:
    python config.py apply

The JSON file is merged into the current config; lists replace lists. Example:
    {"ownership": {"backend": [".agents/backend/**", ".agents/contracts/**", "server/**"]},
     "paths": {"api_client": "packages/api-client"},
     "commands": {"backend_test": "npm --prefix server test"}}
"""
from __future__ import annotations

import argparse
import copy
import difflib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402

BASE_OWNERSHIP = {
    "human": [".agents/trio.yaml", ".agents/security/**", ".agents/ci/**", ".github/workflows/trio.yml"],
    "architect": [".agents/architect/**"],
    "backend": [".agents/backend/**", ".agents/contracts/**"],
    "frontend": [".agents/frontend/**"],
    "architect-ops": [".agents/ops/**"],
}

HEADER = """# Trio configuration. Architect keeps ownership, paths, commands, limits, models, dispatch and
# git.prompt_commits up to date itself (config.py update, committed on dev). The other settings are yours:
# change them by hand, or apply an Architect proposal with:  python <trio>/scripts/config.py apply
"""

# What Architect may change with `config.py update`; everything else is human-only.
ARCHITECT_KEYS = ("ownership", "paths", "commands", "limits", "models", "dispatch")
ARCHITECT_GIT_KEYS = ("prompt_commits",)


def default_config(main="main", dev="dev", remote="none", visibility=None) -> dict:
    cfg = {
        "schema_version": T.SCHEMA_VERSION,
        "plugin_min_version": T.plugin_version(),
        "git": {"main_branch": main, "dev_branch": dev, "prompt_merge": "no-ff", "prompt_commits": "grouped", "release": "ask", "remote": remote, "autocrlf": "false"},
        "models": {"architect": "opus", "backend": "sonnet", "frontend": "sonnet", "architect-ops": "sonnet"},
        "worktrees": {"root": ".agents/wt", "names": dict(T.DEFAULT_WT_NAMES)},
        "ownership": copy.deepcopy(BASE_OWNERSHIP),
        "paths": {"contract": ".agents/contracts/openapi.yaml", "api_client": None, "e2e": None, "contract_tests": None},
        "commands": {"backend_test": None, "frontend_test": None, "ops_test": None, "e2e": None},
        "limits": {"unreviewed_cap": 3, "big_lines": 250, "big_files": 8},
        "dispatch": {"timeout_minutes": 60},
    }
    if visibility:
        cfg["security"] = {"visibility": visibility}
    return cfg


COMMENTS = {
    "security": "# private: personal use, no extra rules. public: published on public GitHub; Trio refuses commits\n"
                "# and merges that add secrets or personal data. Allow a false positive in .agents/security/allowlist.txt.\n",
    "git": "# main: release branch (only the human merges into it). dev: every Trio change lands here first.\n"
           "# prompt_commits: grouped = each finished prompt reaches dev as a few commits (plan, then one per part of\n"
           "# the project), then the merge; all = keep every step's commit.\n"
           "# release: ask = Trio asks \"Merge dev into main?\" after each prompt; auto = local-only projects merge dev\n"
           "# into main on their own after each prompt has passed its tests and the secret scan. Only you change this.\n"
           "# remote: none = local-only (D8). Set e.g. origin to enable pushes, PR offers and CI.\n",
    "models": "# Overrides the agent frontmatter defaults.\n",
    "worktrees": "# One worktree per role, inside .agents/ (D6). Short names keep Windows paths short.\n",
    "ownership": "# Globs relative to the repo root; first match wins, in this order.\n"
                 "# Product paths are added once the plan's folder structure is approved.\n",
    "paths": "# Product artifacts Trio needs to know about (the contract is the one Trio file products read).\n",
    "commands": "# What 'tests pass' means per role. Leave null if the role has no tests yet.\n",
    "limits": "# Review backpressure and auto-promotion thresholds.\n",
}


def render(cfg: dict) -> str:
    out = [HEADER]
    order = ["schema_version", "plugin_min_version", "security", "git", "models", "worktrees", "ownership", "paths", "commands",
             "limits", "dispatch"]
    keys = order + [k for k in cfg if k not in order]
    for k in keys:
        if k not in cfg:
            continue
        if k in COMMENTS:
            out.append("\n" + COMMENTS[k])
        out.append(T.yaml_dump({k: cfg[k]}))
    return "".join(out)


def deep_merge(base: dict, extra: dict) -> dict:
    res = copy.deepcopy(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(res.get(k), dict):
            res[k] = deep_merge(res[k], v)
        else:
            res[k] = v
    return res


def check(cfg: dict) -> list[str]:
    errs = T.validate(cfg, T.load_schema("trio"))
    own = cfg.get("ownership") or {}
    for must in BASE_OWNERSHIP["human"]:
        if must not in (own.get("human") or []):
            errs.append(f"ownership.human must keep {must}")
    for role, globs in own.items():
        if role == "human":
            continue
        for g in globs or []:
            if T.owner_of({"ownership": {"human": own.get("human")}}, g.replace("**", "x").replace("*", "x")) == "human":
                errs.append(f"{role} may not own a human path ({g})")
    return errs


def human_only_changes(cur: dict, new: dict) -> list[str]:
    """The settings that differ between cur and new and that only the human may change."""
    out = []
    for k in sorted(set(cur) | set(new), key=str):
        a, b = cur.get(k), new.get(k)
        if k == "git":
            a, b = a or {}, b or {}
            for g in sorted(set(a) | set(b), key=str):
                if g not in ARCHITECT_GIT_KEYS and a.get(g) != b.get(g):
                    out.append(f"git.{g}")
        elif k == "ownership":
            if (a or {}).get("human") != (b or {}).get("human"):
                out.append("ownership.human")
        elif k not in ARCHITECT_KEYS and a != b:
            out.append(k)
    return out


def update(root, json_file: str, message: str) -> int:
    """Architect's own settings change: validate, commit on dev as the human, print the diff."""
    import os
    if os.environ.get("TRIO_ROLE") in T.WORKERS:
        print("workers do not change trio.yaml; ask Architect", file=sys.stderr)
        return 2
    dev = T.load_config(root)["git"]["dev_branch"]
    if T.current_branch(root) == dev and T.git_out(root, "status", "--porcelain", "--", ".agents/trio.yaml"):
        print("the human has uncommitted edits in .agents/trio.yaml; ask them to commit or discard them first",
              file=sys.stderr)
        return 1
    cur_text = T.show_file(root, dev, ".agents/trio.yaml")
    if cur_text is None:
        print(f"no .agents/trio.yaml on {dev}", file=sys.stderr)
        return 1
    src = Path(json_file)
    extra = json.loads(src.read_text("utf-8"))
    cur = T.yaml_load(cur_text) or {}
    new = deep_merge(cur, extra)
    locked = human_only_changes(cur, new)
    if locked:
        print("not applied: only the human changes " + ", ".join(locked) + ".\n"
              "Propose it with `config.py propose --json <file>` and ask the human to apply it.", file=sys.stderr)
        return 3
    errs = check(T.with_defaults(copy.deepcopy(new)))
    if errs:
        print("update rejected:\n- " + "\n- ".join(errs), file=sys.stderr)
        return 1
    text = render(new)
    if T.yaml_load(text) == cur:
        print("trio.yaml already has these settings; nothing to change.")
    else:
        commit_config_on_dev(root, text, message)
        print("".join(difflib.unified_diff(cur_text.splitlines(True), text.splitlines(True), "trio.yaml", "updated")))
        print(f"trio.yaml updated and committed on {dev}.")
    if T.is_within(src.resolve(), T.runtime_dir(root).resolve()):
        src.unlink(missing_ok=True)
    return 0


def proposed_path(root) -> Path:
    return T.runtime_dir(root) / "trio.yaml.proposed"


def commit_config_on_dev(root, cfg_text: str, message: str):
    T.require_identity(root)
    dev = (T.yaml_load(cfg_text) or {}).get("git", {}).get("dev_branch", "dev")
    loc = T.checked_out_at(root, dev)
    if loc:
        T.write_text((Path(loc) / ".agents" / "trio.yaml"), cfg_text)
        T.git(loc, "add", ".agents/trio.yaml")
        T.git(loc, "commit", "-m", message, "--", ".agents/trio.yaml")
        return
    import merge as M
    old = T.rev(root, dev)
    tmp = M.temp_worktree(root, dev)
    try:
        T.write_text((tmp / ".agents" / "trio.yaml"), cfg_text)
        T.git(tmp, "add", ".agents/trio.yaml")
        T.git(tmp, "commit", "-m", message)
        T.git(root, "update-ref", f"refs/heads/{dev}", T.git_out(tmp, "rev-parse", "HEAD"), old)
    finally:
        M.drop_worktree(root, tmp)


def set_visibility(root, value: str) -> int:
    """Write security.visibility into trio.yaml on dev (as the human) and report what it means."""
    import security as S
    cfg = T.load_config(root)
    dev = cfg["git"]["dev_branch"]
    text = T.show_file(root, dev, ".agents/trio.yaml")
    if text is None:
        print(f"no .agents/trio.yaml on {dev}", file=sys.stderr)
        return 1
    if S.visibility(T.yaml_load(text)) == value:
        print(f"visibility is already {S.DESCRIBE[value]}")
        return 0
    commit_config_on_dev(root, S.set_visibility_text(text, value), f"Mark the project as {value} in Trio settings")
    print(f"visibility set to {S.DESCRIBE[value]} and committed on {dev}.")
    if value == "public":
        miss = S.missing_gitignore(root)
        if miss:
            print("Recommended .gitignore lines not present yet: " + ", ".join(miss))
            print(f'Add them (commits .gitignore on {dev}):  python "{Path(__file__).resolve().parent / "security.py"}" gitignore --write')
        found = S.scan_tree(root, S.load_allow(root, cfg))
        if found:
            print(f"{len(found)} finding(s) in files already committed (removing them does not remove them from "
                  "history; rotate real secrets before publishing):\n" + S.report(found))
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("propose")
    p.add_argument("--json", required=True)
    p.add_argument("--reason", default="")
    sp.add_parser("diff")
    p = sp.add_parser("apply")
    p.add_argument("--message", default="Update Trio settings (.agents/trio.yaml)")
    sp.add_parser("validate")
    p = sp.add_parser("update", help="Architect: change its own settings and commit them on dev")
    p.add_argument("--json", required=True)
    p.add_argument("--message", default="Update the project settings for Trio")
    p = sp.add_parser("visibility", help="human only: set the project to private or public and commit it on dev")
    p.add_argument("value", choices=["private", "public"])
    a = ap.parse_args()
    root = T.find_project_root()
    if not root:
        print("not inside a Trio project", file=sys.stderr)
        return 1
    cur_text = (T.agents_dir(root) / "trio.yaml").read_text("utf-8") if (T.agents_dir(root) / "trio.yaml").exists() \
        else T.show_file(root, "dev", ".agents/trio.yaml") or ""
    cur = T.yaml_load(cur_text) or {}
    if a.cmd == "validate":
        errs = check(T.with_defaults(cur))
        print("\n".join(errs) or "trio.yaml is valid")
        return 1 if errs else 0
    if a.cmd == "update":
        return update(root, a.json, a.message)
    if a.cmd == "propose":
        extra = json.loads(Path(a.json).read_text("utf-8"))
        new = deep_merge(cur, extra)
        errs = check(T.with_defaults(copy.deepcopy(new)))
        if errs:
            print("proposal rejected:\n- " + "\n- ".join(errs), file=sys.stderr)
            return 1
        text = render(new)
        T.write_text(proposed_path(root), text)
        print("".join(difflib.unified_diff(cur_text.splitlines(True), text.splitlines(True), "trio.yaml", "proposed")))
        print(f"\nProposed config written to {proposed_path(root)}.\nThe human applies it with:\n"
              f'  ! python "{Path(__file__).resolve()}" apply')
        return 0
    if a.cmd == "visibility":
        import os
        if os.environ.get("TRIO_ROLE"):
            print("only the human changes the project's visibility", file=sys.stderr)
            return 2
        return set_visibility(root, a.value)
    pp = proposed_path(root)
    if not pp.exists():
        print("no proposal pending", file=sys.stderr)
        return 1
    text = pp.read_text("utf-8")
    if a.cmd == "diff":
        print("".join(difflib.unified_diff(cur_text.splitlines(True), text.splitlines(True), "trio.yaml", "proposed")))
        return 0
    if a.cmd == "apply":
        import os
        if os.environ.get("TRIO_ROLE"):
            print("only the human applies trio.yaml changes", file=sys.stderr)
            return 2
        errs = check(T.with_defaults(T.yaml_load(text)))
        if errs:
            print("proposal invalid:\n- " + "\n- ".join(errs), file=sys.stderr)
            return 1
        commit_config_on_dev(root, text, a.message)
        pp.unlink()
        print("trio.yaml updated and committed on dev.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
