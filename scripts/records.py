"""Readers for Trio's tracked records (formats: skills/protocol/SKILL.md and skills/protocol/references/records.md)."""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402

ENTRY_RX = re.compile(r"^##\s+([A-Za-z]+-\d+[A-Za-z0-9-]*)\s*[:\-]?\s*(.*)$")
FIELD_RX = re.compile(r"^([A-Za-z][A-Za-z _-]{0,30}):\s*(.*)$")


def parse_entries(text: str | None) -> list[dict]:
    """Markdown entries: '## ID: title' then 'Key: value' lines, then free text."""
    out, cur = [], None
    for line in (text or "").splitlines():
        m = ENTRY_RX.match(line)
        if m:
            cur = {"id": m.group(1), "title": m.group(2).strip(), "fields": {}, "body": []}
            out.append(cur)
            continue
        if cur is None:
            continue
        f = FIELD_RX.match(line.strip())
        if f and not cur["body"]:
            cur["fields"][f.group(1).strip().lower()] = f.group(2).strip()
        elif line.strip():
            cur["body"].append(line)
    return out


def fields_of(text: str | None) -> dict:
    """Top-of-file 'Key: value' fields of a single-record markdown file."""
    out = {}
    for line in (text or "").splitlines():
        f = FIELD_RX.match(line.strip())
        if f:
            out.setdefault(f.group(1).strip().lower(), f.group(2).strip())
    return out


def section(text: str | None, heading: str) -> str:
    m = re.search(rf"^##\s+{re.escape(heading)}\s*$(.*?)(?=^##\s|\Z)", text or "", re.M | re.S | re.I)
    return m.group(1).strip() if m else ""


def yaml_at(root, ref, path, default):
    txt = T.show_file(root, ref, path)
    if txt is None:
        return default
    try:
        v = T.yaml_load(txt)
        return v if v is not None else default
    except T.YamlError:
        return default


def changes_at(root, ref, role) -> list[dict]:
    d = yaml_at(root, ref, f".agents/{T.ROLE_RECORD_DIR[role]}/changes.yaml", {}) or {}
    return [c for c in (d.get("changes") or []) if isinstance(c, dict)]


SUBTASK_OPEN = ("todo", "doing", "blocked")
SUBTASK_LIMIT = 8


def parse_subtasks(text: str | None) -> tuple[list[dict], list[str]]:
    """The tasks of a subtasks.yaml text and the problems found in it (schema plus the rules of protocol §12)."""
    if text is None or not text.strip():
        return [], []
    try:
        d = T.yaml_load(text)
    except T.YamlError as e:
        return [], [f"subtasks.yaml is not valid YAML: {e}"]
    if d is None:
        return [], []
    errs = [f"subtasks.yaml {e}" for e in T.validate(d, T.load_schema("subtasks"))]
    tasks = [t for t in ((d.get("tasks") if isinstance(d, dict) else None) or []) if isinstance(t, dict)]
    for i, t in enumerate(tasks):
        subs = [s for s in (t.get("subtasks") or []) if isinstance(s, dict)]
        if len(subs) > SUBTASK_LIMIT:
            errs.append(f"subtasks.yaml task '{t.get('title')}': {len(subs)} subtasks; keep it to {SUBTASK_LIMIT} or fewer "
                        "(a bigger task is a question for Architect)")
        ids = [s.get("id") for s in subs]
        if len(set(map(str, ids))) != len(ids):
            errs.append(f"subtasks.yaml task '{t.get('title')}': subtask ids must be unique")
        doing = [s for s in subs if s.get("status") == "doing"]
        if len(doing) > 1:
            errs.append(f"subtasks.yaml task '{t.get('title')}': only one subtask may be 'doing' at a time")
        for s in subs:
            if s.get("status") in ("skipped", "blocked") and not str(s.get("note") or "").strip():
                errs.append(f"subtasks.yaml task '{t.get('title')}' subtask {s.get('id')}: "
                            f"'{s.get('status')}' needs a one-line note saying why")
    return tasks, errs


def subtasks_at(root, ref, role) -> list[dict]:
    return parse_subtasks(T.show_file(root, ref, f".agents/{T.ROLE_RECORD_DIR[role]}/subtasks.yaml"))[0]


def subtasks_in(worktree, role) -> tuple[list[dict], list[str]]:
    f = Path(worktree) / ".agents" / T.ROLE_RECORD_DIR[role] / "subtasks.yaml"
    return parse_subtasks(f.read_text("utf-8") if f.is_file() else None)


def task_progress(task: dict) -> dict:
    subs = [s for s in (task.get("subtasks") or []) if isinstance(s, dict)]
    done = [s for s in subs if s.get("status") in ("done", "skipped")]
    return {"title": task.get("title"), "run": task.get("run"), "done": len(done), "total": len(subs),
            "open": [f"{s.get('id')}. {s.get('title')} [{s.get('status')}]" for s in subs
                     if s.get("status") in SUBTASK_OPEN]}


def open_tasks(tasks: list[dict], prompt=None) -> list[dict]:
    """Progress of the tasks that still have unfinished subtasks (of one prompt when given)."""
    out = []
    for t in tasks:
        if prompt is not None and str(t.get("prompt")) != str(prompt):
            continue
        p = task_progress(t)
        if p["open"]:
            out.append(p)
    return out


def run_progress(tasks: list[dict], run_id: str, prompt=None) -> dict | None:
    """Subtask progress to report for a run: the tasks it planned, else the open tasks of its prompt it continued."""
    mine = [t for t in tasks if t.get("run") == run_id]
    if not mine and prompt is not None:
        mine = [t for t in tasks if str(t.get("prompt")) == str(prompt)]
    if not mine:
        return None
    ps = [task_progress(t) for t in mine]
    return {"done": sum(p["done"] for p in ps), "total": sum(p["total"] for p in ps),
            "open": [o for p in ps for o in p["open"]]}


def reviews_at(root, ref) -> dict:
    d = yaml_at(root, ref, ".agents/architect/reviews.yaml", {}) or {}
    d.setdefault("reviews", {})
    if d["reviews"] is None:
        d["reviews"] = {}
    return d


def ls(root, ref, folder) -> list[str]:
    out = T.git_out(root, "ls-tree", "--name-only", f"{ref}:{folder}", check=False)
    return [l for l in out.splitlines() if l and not l.startswith("fatal")]


def prompt_records(root, ref) -> list[dict]:
    res = []
    for name in ls(root, ref, ".agents/architect/prompts"):
        if not name.endswith(".md"):
            continue
        txt = T.show_file(root, ref, f".agents/architect/prompts/{name}") or ""
        f = fields_of(txt)
        title = (re.search(r"^#\s+(.*)$", txt, re.M) or [None, name])[1]
        res.append({"file": name, "number": name.split("-", 1)[0], "title": title, "status": f.get("status", "?"),
                    "branch": f.get("branch", ""), "summary": section(txt, "Summary")})
    return sorted(res, key=lambda r: r["number"])


def open_questions(root, ref) -> list[dict]:
    res = []
    for name in ls(root, ref, ".agents/architect/questions"):
        txt = T.show_file(root, ref, f".agents/architect/questions/{name}") or ""
        f = fields_of(txt)
        if f.get("status", "open").lower().startswith("open"):
            title = (re.search(r"^#\s+(.*)$", txt, re.M) or [None, name])[1]
            res.append({"file": name, "title": title, "checkpoints": f.get("checkpoints", "0")})
    return res


def draft_files(root, ref, role, kind) -> list[str]:
    return [n for n in ls(root, ref, f".agents/{T.ROLE_RECORD_DIR[role]}/{kind}") if n.startswith("draft-")]


def disputes(root, ref) -> list[dict]:
    fe = parse_entries(T.show_file(root, ref, ".agents/frontend/disputes.md"))
    be = {e["id"]: e for e in parse_entries(T.show_file(root, ref, ".agents/backend/disputes.md"))}
    rulings = {}
    for r in parse_entries(T.show_file(root, ref, ".agents/architect/rulings.md")):
        tgt = r["fields"].get("dispute") or r["title"]
        rulings[tgt.split()[0] if tgt else r["id"]] = r
    res = []
    for d in fe:
        st = d["fields"].get("status", "disputed").lower()
        resp = be.get(d["id"])
        ruling = rulings.get(d["id"])
        state = "ruled" if ruling else ("answered" if resp else "unanswered")
        if st in ("resolved", "withdrawn", "closed"):
            state = "closed"
        res.append({"id": d["id"], "title": d["title"], "state": state,
                    "backend": resp["fields"].get("decision") if resp else None,
                    "ruling": ruling["fields"].get("ruling") or (ruling["title"] if ruling else None) if ruling else None})
    return res


def corrections(root, ref) -> list[dict]:
    """Open correction requests from every role, with their target owner."""
    res = []
    for role in T.ROLES:
        for e in parse_entries(T.show_file(root, ref, f".agents/{T.ROLE_RECORD_DIR[role]}/corrections.md")):
            if e["fields"].get("status", "open").lower() == "open" and e["fields"].get("kind", "request").lower() == "request":
                res.append({"id": e["id"], "from": role, "target": e["fields"].get("target", ""),
                            "owner": e["fields"].get("owner", ""), "title": e["title"]})
    return res


def rulings_for(root, ref, role) -> list[dict]:
    out = []
    for r in parse_entries(T.show_file(root, ref, ".agents/architect/rulings.md")):
        aff = r["fields"].get("affects", "").lower()
        if not aff or role in aff or "all" in aff:
            out.append(r)
    return out[-10:]


def last_close(root, ref) -> str | None:
    txt = T.show_file(root, ref, ".agents/architect/notes/sessions.md") or ""
    shas = re.findall(r"close:\s*([0-9a-f]{7,40})", txt)
    return shas[-1] if shas else None


def queue(root) -> list[dict]:
    f = T.agents_dir(root) / "queue.yaml"
    if not f.is_file():
        return []
    try:
        d = T.yaml_load(f.read_text("utf-8")) or {}
    except T.YamlError:
        return []
    return [q for q in (d.get("queue") or []) if isinstance(q, dict)]


def unreviewed(changes: list[dict], reviews: dict) -> list[dict]:
    rv = reviews.get("reviews") or {}
    out = []
    for c in changes:
        if str(c.get("class", "")).lower() not in ("big", "medium"):
            continue
        if str(c.get("status", "active")).lower() in ("reverted", "abandoned"):
            continue
        v = rv.get(c.get("id")) or {}
        if not str(v.get("verdict", "")).startswith("reviewed"):
            out.append(c)
    return out


def best_ref_for_role(root, cfg, role) -> str:
    """The most current ref holding a role's records: its open work branch, else the prompt branch, else dev."""
    p = T.open_prompt(root, cfg)
    if p:
        mine = T.work_branches(root, cfg, T.prompt_number(root, p), role)
        if mine:
            return mine[0]
        return p
    return cfg["git"]["dev_branch"]
