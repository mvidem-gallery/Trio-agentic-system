"""Path-filtered patch-id used to pin reviews (spec §6.1 step 5).

    python patch_id.py <work-branch> [--base <prompt-branch>]

The role record folders and the generated API client are excluded, so a role
updating its own notes does not invalidate a review. The contract folder is
deliberately NOT excluded: a contract change always needs re-review.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402

EXCLUDES = [".agents/architect", ".agents/backend", ".agents/frontend", ".agents/ops"]


def compute(root, cfg, base: str, branch: str) -> str | None:
    excl = list(EXCLUDES)
    client = (cfg.get("paths") or {}).get("api_client")
    if client:
        excl.append(str(client).rstrip("/"))
    args = ["diff", f"{base}...{branch}", "--", "."] + [f":(exclude){e}" for e in excl]
    diff = T.git(root, *args).stdout
    if not diff.strip():
        return None
    r = subprocess.run(["git", "patch-id", "--stable"], cwd=str(root), input=diff, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    out = r.stdout.strip()
    return out.split()[0] if out else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("branch")
    ap.add_argument("--base")
    a = ap.parse_args()
    root = T.find_project_root()
    cfg = T.load_config(root)
    base = a.base or T.open_prompt(root, cfg)
    if not base:
        print("no open prompt branch; pass --base", file=sys.stderr)
        return 1
    pid = compute(root, cfg, base, a.branch)
    print(pid or "(empty diff)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
