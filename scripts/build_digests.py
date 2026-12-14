"""Builds the per-role digests in .agents/runtime/digests/ (spec §5.5).

Digests are derived, deterministic and never committed. Usage:
    python build_digests.py [--role backend] [--project <root>]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402
import records as R  # noqa: E402

DIGEST_NAME = {"architect": "architect", "backend": "backend", "frontend": "frontend", "architect-ops": "ops"}
def architect_ref(root, cfg) -> str:
    p = T.open_prompt(root, cfg)
    if p:
        b = T.work_branches(root, cfg, T.prompt_number(root, p), "architect")
        return b[0] if b else p
    return T.idle_records(root) or cfg["git"]["dev_branch"]


def _plan_step(root, ref) -> str:
    txt = T.show_file(root, ref, ".agents/architect/notes/plan.md") or ""
    for line in txt.splitlines():
        if line.lower().startswith(("current step:", "current:")):
            return line.split(":", 1)[1].strip()
    return "(see .agents/architect/notes/plan.md)" if txt else "(no plan yet)"


def human_commits(root, cfg, since: str | None) -> list[str]:
    """Commits made on main or dev by hand. Trio commits as the human too, so it tells them apart by place:
    Trio's own work reaches main and dev only inside the merges (and reverts) it makes there, which it notes
    in .agents/runtime/trio-commits.txt. What else sits on the first-parent line of main or dev is the human's."""
    out = []
    mine = T.trio_commits(root)
    for br in (cfg["git"]["main_branch"], cfg["git"]["dev_branch"]):
        if not T.branch_exists(root, br):
            continue
        rng = f"{since}..{br}" if since and T.rev(root, since) else br
        log = T.git_out(root, "log", "--first-parent", "--format=%H%x09%h %an %s%x09%an", "-n", "30", rng, check=False)
        for l in log.splitlines():
            full, _, tail = l.partition("\t")
            rest, _, author = tail.rpartition("\t")
            if full in mine or author.startswith("trio-"):
                continue  # Trio's merges; before 4.6 Trio also committed under its own role names
            if not any(o.split(": ", 1)[1] == rest for o in out):
                out.append(f"{br}: {rest}")
    return out


def last_runs(root, role=None, n=8) -> list[dict]:
    d = T.agents_dir(root) / "runtime" / "runs"
    if not d.is_dir():
        return []
    runs = [T.read_json(p, {}) for p in sorted(d.glob("*.json"))]
    runs = [r for r in runs if r and (role is None or r.get("role") == role)]
    return runs[-n:]


def _progress(run: dict) -> str:
    p = run.get("subtasks")
    return f" ({p.get('done')}/{p.get('total')} subtasks)" if isinstance(p, dict) and p.get("total") else ""


def build(root, cfg, role) -> str:
    dev = cfg["git"]["dev_branch"]
    prompt = T.open_prompt(root, cfg)
    aref = architect_ref(root, cfg)
    reviews = R.reviews_at(root, prompt or dev)
    lines = [f"# Digest: {role}", f"Generated {T.now_iso()} from dev={T.rev(root, dev) and T.rev(root, dev)[:8]}"
             + (f", prompt={prompt}" if prompt else ", no open prompt"), ""]

    # ---------------------------------------------- all roles
    lines.append(f"**Plan step:** {_plan_step(root, aref)}")
    if prompt:
        num = T.prompt_number(root, prompt)
        recs = [r for r in R.prompt_records(root, aref) if r["number"] == num]
        lines.append(f"**Open prompt:** {prompt}" + (f" ({recs[0]['title']})" if recs else ""))
    qs = R.open_questions(root, aref)
    lines.append("")
    lines.append("## Open human questions")
    lines += [f"- {q['file']}: {q['title']}" for q in qs] or ["- none"]
    rl = R.rulings_for(root, aref, role)
    lines.append("## Rulings affecting you")
    lines += [f"- {r['id']}: {r['title']}" for r in rl] or ["- none"]
    corr = [c for c in R.corrections(root, prompt or dev) if role in (c["owner"].lower(), "")
            or c["target"].startswith(f".agents/{T.ROLE_RECORD_DIR[role]}/")]
    lines.append("## Correction requests addressed to you")
    lines += [f"- {c['id']} from {c['from']}: {c['target']}: {c['title']}" for c in corr] or ["- none"]

    if role == "architect":
        lines.append("## Unreviewed changes per role (cap %d)" % cfg["limits"]["unreviewed_cap"])
        for r in T.WORKERS:
            ref = R.best_ref_for_role(root, cfg, r)
            un = R.unreviewed(R.changes_at(root, ref, r), reviews)
            lines.append(f"- {r}: {len(un)}" + (": " + ", ".join(f"{c.get('id')} ({c.get('class')})" for c in un) if un else ""))
        lines.append("## Disputes")
        ds = [d for d in R.disputes(root, prompt or dev) if d["state"] != "closed"]
        lines += [f"- {d['id']} [{d['state']}]: {d['title']}" for d in ds] or ["- none"]
        lines.append("## Drafts to promote")
        drafts = []
        for r in T.ROLES:
            ref = R.best_ref_for_role(root, cfg, r) if r != "architect" else aref
            drafts += [f"{T.ROLE_RECORD_DIR[r]}/questions/{n}" for n in R.draft_files(root, ref, r, "questions")]
            drafts += [f"{T.ROLE_RECORD_DIR[r]}/proposals/{n}" for n in R.draft_files(root, ref, r, "proposals")]
        lines += [f"- {d}" for d in drafts] or ["- none"]
        lines.append("## Human commits since last session close")
        hc = human_commits(root, cfg, R.last_close(root, aref))
        lines += [f"- {c}" for c in hc] or ["- none"]
        lines.append("## Worker branches and last exits")
        wbs = T.work_branches(root, cfg)
        lines += [f"- branch {b}" for b in wbs] or ["- no work branches"]
        for run in last_runs(root):
            lines.append(f"- run {run.get('run_id')} {run.get('role')}: {run.get('state')}{_progress(run)}: "
                         f"{str(run.get('summary', ''))[:160]}")
        lines.append("## Unfinished subtasks per role")
        sub_lines = []
        for r in T.WORKERS:
            for t in R.open_tasks(R.subtasks_at(root, R.best_ref_for_role(root, cfg, r), r),
                                  T.prompt_number(root, prompt) if prompt else None):
                sub_lines.append(f"- {r}: {t['title']} ({t['done']}/{t['total']} done); open: {'; '.join(t['open'])}")
        lines += sub_lines or ["- none"]
        q = R.queue(root)
        lines.append(f"## Prompt queue ({len(q)})")
        lines += [f"{i + 1}. {str(e.get('text', ''))[:120]}" for i, e in enumerate(q)] or ["- empty"]
    else:
        ref = R.best_ref_for_role(root, cfg, role)
        ch = R.changes_at(root, ref, role)
        rv = reviews.get("reviews") or {}
        lines.append("## Your active change entries")
        act = [c for c in ch if str(c.get("status", "active")).lower() in ("active", "merged")][-15:]
        for c in act:
            v = (rv.get(c.get("id")) or {}).get("verdict", "unreviewed")
            lines.append(f"- {c.get('id')} [{c.get('class')}/{c.get('status')}] {v}: {c.get('summary', '')}")
        if not act:
            lines.append("- none")
        flagged = [c for c in ch if str((rv.get(c.get("id")) or {}).get("verdict", "")) == "reviewed-flagged"]
        lines.append("## Flagged by review (fix on a new branch, new entry)")
        lines += [f"- {c.get('id')}: {(rv.get(c.get('id')) or {}).get('notes', '')}" for c in flagged] or ["- none"]
        lines.append(f"## Unreviewed entries: {len(R.unreviewed(ch, reviews))} of cap {cfg['limits']['unreviewed_cap']}")
        ds = [d for d in R.disputes(root, prompt or dev) if d["state"] != "closed"]
        if role in ("backend", "frontend"):
            lines.append("## Open disputes")
            for d in ds:
                tag = " (needs your answer)" if role == "backend" and d["state"] == "unanswered" else ""
                lines.append(f"- {d['id']} [{d['state']}]{tag}: {d['title']}")
            if not ds:
                lines.append("- none")
        if role == "frontend":
            lines.append(f"**approved_contract_sha:** {reviews.get('approved_contract_sha') or 'none yet'}")
        lines.append("## Your unfinished subtasks (continue these first, or mark them skipped with a note)")
        ot = R.open_tasks(R.subtasks_at(root, ref, role))
        for t in ot:
            lines.append(f"- {t['title']} ({t['done']}/{t['total']} done, planned in run {t['run']})")
            lines += [f"  - {o}" for o in t["open"]]
        if not ot:
            lines.append("- none")
        wb = T.work_branches(root, cfg, role=role)
        lines.append("## Your open work branches")
        lines += [f"- {b}" for b in wb] or ["- none"]
        for run in last_runs(root, role, 3):
            lines.append(f"- last run {run.get('run_id')}: {run.get('state')}{_progress(run)}: "
                         f"{str(run.get('next', ''))[:160]}")
    lines.append("")
    lines.append("Open full files with `git show <ref>:<path>` or read them in your worktree.")
    return "\n".join(lines) + "\n"


def build_all(root, cfg, roles=None) -> list[Path]:
    out = []
    d = T.runtime_dir(root) / "digests"
    d.mkdir(parents=True, exist_ok=True)
    for r in roles or T.ROLES:
        p = d / f"{DIGEST_NAME[r]}.md"
        T.write_text(p, build(root, cfg, r))
        out.append(p)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--role", choices=T.ROLES)
    ap.add_argument("--project")
    a = ap.parse_args()
    root = Path(a.project) if a.project else T.find_project_root()
    if not root:
        print("Not inside a Trio project.", file=sys.stderr)
        return 1
    cfg = T.load_config(root)
    for p in build_all(root, cfg, [a.role] if a.role else None):
        print(p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
