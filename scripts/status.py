"""/trio:status: read-only overview of a Trio project."""
from __future__ import annotations

import contextlib
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402
import records as R  # noqa: E402
import build_digests as D  # noqa: E402
import merge as M  # noqa: E402
import security as S  # noqa: E402


def main():
    root = T.find_project_root()
    if not root:
        print(f"Trio plugin {T.plugin_version()}. This folder is not a Trio project (run /trio:init).")
        return 0
    cfg = T.load_config(root)
    dev = cfg["git"]["dev_branch"]
    out = [f"Trio plugin {T.plugin_version()}, .agents/ schema {cfg.get('schema_version')}, "
           f"remote: {T.remote_of(cfg) or 'none (local-only)'}",
           f"Visibility: {S.DESCRIBE.get(S.visibility(cfg), 'not set (/trio:start asks for it)')}"]
    sess = T.read_json(T.agents_dir(root) / "runtime" / "session.json")
    out.append(f"Architect session: {sess['session_id'][:8] + ' since ' + sess['started'] if sess else 'none running'}")
    prompt = T.open_prompt(root, cfg)
    if prompt:
        n = T.prompt_number(root, prompt)
        out.append(f"\nOpen prompt: {prompt}")
        for b in T.work_branches(root, cfg, n):
            ahead = T.git_out(root, "rev-list", "--count", f"{prompt}..{b}", check=False)
            out.append(f"  - {b} ({ahead} commit(s) not landed)")
    else:
        out.append("\nOpen prompt: none")
    q = R.queue(root)
    out.append(f"Queue ({len(q)}):" + "".join(f"\n  {i + 1}. {str(e.get('text', ''))[:100]}" for i, e in enumerate(q)))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        M.cmd_release_info(root, cfg, None)
    out.append("\n" + buf.getvalue().strip())
    out.append("\nWorker runs (latest):")
    runs = D.last_runs(root, None, 10)
    out += [f"  - {r.get('run_id')} {r.get('role')}: {r.get('state')}{D._progress(r)}" for r in runs] or ["  - none"]
    if prompt:
        n = T.prompt_number(root, prompt)
        subs = [(r, t) for r in T.WORKERS
                for t in R.open_tasks(R.subtasks_at(root, R.best_ref_for_role(root, cfg, r), r), n)]
        out.append("Unfinished subtasks:" + ("".join(f"\n  - {r}: {t['title']} ({t['done']}/{t['total']} done)"
                                                     for r, t in subs) or " none"))
    reviews = R.reviews_at(root, prompt or dev)
    out.append("\nUnreviewed changes (cap %s):" % cfg["limits"]["unreviewed_cap"])
    for r in T.WORKERS:
        un = R.unreviewed(R.changes_at(root, R.best_ref_for_role(root, cfg, r), r), reviews)
        out.append(f"  - {r}: {len(un)}")
    ds = [d for d in R.disputes(root, prompt or dev) if d["state"] != "closed"]
    out.append("Open disputes:" + ("".join(f"\n  - {d['id']} [{d['state']}] {d['title']}" for d in ds) or " none"))
    qs = R.open_questions(root, D.architect_ref(root, cfg))
    out.append("Open human questions:" + ("".join(f"\n  - {x['file']}: {x['title']}" for x in qs) or " none"))
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
