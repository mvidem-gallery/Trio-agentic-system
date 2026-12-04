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
        n = T.prompt_number(p, cfg)
        mine = [b for b in T.work_branches(root, cfg, n) if f"/{role}/" in b]
        if mine:
            return mine[0]
        return p
    return cfg["git"]["dev_branch"]
