"""/trio:delete: remove Trio from a project without touching the product.

    python delete_project.py --plan
    python delete_project.py --yes [--move-contract contracts/openapi.yaml] [--archive]
                             [--delete-dev] [--force-open]

Steps (in order): optional contract move, optional archive tag of the records,
delete the prompt and role branches Trio made, remove the worktrees and prune their
metadata, commit the removal of .agents/ on dev, remove the local .agents/
folder. Never touches main. Deletes dev only with --delete-dev.
"""
from __future__ import annotations

import argparse
import os
import shutil
import tempfile
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402


def references(root, dev, needle=".agents/contracts") -> list[str]:
    r = T.git(root, "grep", "-l", "-I", needle, dev, "--", ".", ":(exclude).agents", check=False)
    return [l.split(":", 1)[1] if ":" in l else l for l in r.stdout.splitlines() if l]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--move-contract", metavar="DEST")
    ap.add_argument("--archive", action="store_true", help="tag dev's records as trio/archive first")
    ap.add_argument("--delete-dev", action="store_true")
    ap.add_argument("--force-open", action="store_true", help="delete even with an open prompt or unlanded work")
    a = ap.parse_args()
    if os.environ.get("TRIO_ROLE"):
        print("only the human runs /trio:delete", file=sys.stderr)
        return 2
    root = T.find_project_root()
    if not root:
        print("not inside a Trio project")
        return 1
    cfg = T.load_config(root)
    dev, main_b = cfg["git"]["dev_branch"], cfg["git"]["main_branch"]
    prompt = T.open_prompt(root, cfg)
    work = T.work_branches(root, cfg)
    contract = cfg["paths"].get("contract")
    has_contract = bool(contract) and T.show_file(root, dev, contract) is not None
    refs = references(root, dev) if has_contract else []
    plan = [f"Project: {root}",
            f"Open prompt: {prompt or 'none'}; Trio branches: {', '.join(work + ([prompt] if prompt else [])) or 'none'}",
            f"Contract: {contract if has_contract else 'none on ' + dev}",
            "Product files referencing .agents/contracts/: " + (", ".join(refs) or "none"),
            f"Will delete: the branches listed above, worktrees under {cfg['worktrees']['root']}, .agents/ "
            f"(committed as a removal on {dev}), and the local .agents/ folder.",
            f"Will NOT touch {main_b}." + (f" Will delete {dev}." if a.delete_dev else f" Keeps {dev}.")]
    if Path(root, ".github/workflows/trio.yml").exists():
        plan.append("Will remove .github/workflows/trio.yml (the CI stub).")
    print("\n".join(plan))
    if a.plan or not a.yes:
        if not a.yes:
            print("\nNothing changed. Rerun with --yes after the human confirms.")
        return 0
    if (prompt or [b for b in work if b != T.idle_records(root)]) and not a.force_open:
        print("REFUSED: there is an open prompt or unlanded work. Confirm with the human and pass --force-open.",
              file=sys.stderr)
        return 1
    T.require_identity(root)  # the removal is committed as the human; check before changing anything

    if a.archive:
        src = T.idle_records(root) or dev
        T.git(root, "tag", "-f", "trio/archive", src)
        print(f"tagged {src} as trio/archive (records preserved)")

    # worktrees and branches
    for role in T.ROLES:
        wt = T.worktree_path(root, cfg, role)
        if wt.exists():
            T.retry(lambda: T.git(root, "worktree", "remove", "--force", str(wt)), attempts=5)
    T.git(root, "worktree", "prune")
    for b in work + ([prompt] if prompt else []):
        T.git(root, "branch", "-D", b, check=False)
        print(f"deleted branch {b}")

    # commit the removal on dev (as the human's own git identity)
    def remove_in(tree: Path):
        if has_contract and a.move_contract:
            dest = tree / a.move_contract
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(tree / contract, dest)
            T.git(tree, "add", a.move_contract)
        T.git(tree, "rm", "-r", "-q", "--cached", ".agents", check=False)
        if (tree / ".github/workflows/trio.yml").exists():
            T.git(tree, "rm", "-q", ".github/workflows/trio.yml", check=False)
        msg = "Remove Trio (.agents/)" + (f" and move the API contract to {a.move_contract}" if a.move_contract else "")
        T.git(tree, "commit", "-m", msg, check=False)

    loc = T.checked_out_at(root, dev)
    if loc:
        remove_in(Path(loc))
    else:
        old = T.rev(root, dev)
        tmp = Path(tempfile.mkdtemp(prefix="trio-del-")) / "wt"
        T.git(root, "worktree", "add", "--detach", str(tmp), dev)
        try:
            remove_in(tmp)
            T.git(root, "update-ref", f"refs/heads/{dev}", T.git_out(tmp, "rev-parse", "HEAD"), old)
        finally:
            T.git(root, "worktree", "remove", "--force", str(tmp), check=False)
    print(f"committed the removal of .agents/ on {dev}")
    if refs and a.move_contract:
        print("Update these product files to the new contract path: " + ", ".join(refs))

    def rm_local():
        shutil.rmtree(T.agents_dir(root))
    try:
        T.retry(rm_local, attempts=5)
    except Exception as e:
        print(f"could not remove {T.agents_dir(root)} completely ({e}); a process may hold a file open.")
    if a.delete_dev:
        if T.current_branch(root) == dev:
            print(f"not deleting {dev}: it is checked out in the project root")
        else:
            T.git(root, "branch", "-D", dev, check=False)
            print(f"deleted {dev}")
    if T.remote_of(cfg):
        print(f"Remote branches were not deleted. To remove them: git push {T.remote_of(cfg)} --delete <branch>")
    print("Trio removed. Uninstall the plugin with /plugin if you no longer need it anywhere.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
