"""SessionStart hook (spec §4.3).

Workers: inject the shared protocol, the role digest and the task brief.
Architect (a resumed or compacted session already registered by /trio:start):
inject the protocol and the Architect digest.
Anyone else inside a Trio project: one line saying how to start Trio.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402
import trio_role  # noqa: E402

DIGEST_NAME = {"architect": "architect", "backend": "backend", "frontend": "frontend", "architect-ops": "ops"}


def _read(p: Path, limit=60000) -> str:
    try:
        return p.read_text("utf-8")[:limit]
    except Exception:
        return ""


def protocol_text() -> str:
    """The protocol skill body plus its record formats (references/records.md), which workers need inline."""
    base = T.PLUGIN_ROOT / "skills" / "protocol"
    txt = _read(base / "SKILL.md")
    if txt.startswith("---"):
        txt = txt.split("---", 2)[-1]
    records = _read(base / "references" / "records.md").strip()
    if records:
        body = records.split("\n", 1)[-1].strip()  # drop the file's own "# ..." title
        txt = txt.strip() + "\n\n## Record formats (references/records.md)\n\n" + body
    return txt.strip()


def visibility_line(root) -> str:
    try:
        import security as S
        vis = S.visibility(T.load_config(root))
    except Exception:
        vis = None
    if vis == "public":
        return ("Project visibility: PUBLIC. This repository is published on public GitHub. Never commit secrets or "
                "personal data: no private keys, tokens, passwords, .env files, credential files, personal email "
                "addresses or home-folder paths. Real values go in ignored files; commit placeholders "
                "(.env.example). Trio scans every commit and merge and refuses findings; see the protocol's "
                "'Public projects' section.")
    if vis == "private":
        return "Project visibility: private (personal use, no extra rules)."
    return "Project visibility: not set yet (/trio:start asks the human)."


def build(who, source: str) -> str | None:
    if who.role == "outside":
        return None
    root = Path(who.root)
    if who.role == "none":
        return ("This folder is a Trio project (.agents/ belongs to the Trio plugin). "
                "Run /trio:start to act as Architect, or /trio:status for an overview.")
    digest = _read(root / ".agents" / "runtime" / "digests" / f"{DIGEST_NAME[who.role]}.md")
    parts = [f"# Trio: you are {who.role}", f"Project root: {root}"]
    if who.worktree:
        parts.append(f"Your worktree (work only here): {who.worktree}")
    parts.append(f"Trio plugin scripts: {T.PLUGIN_ROOT / 'scripts'}")
    parts.append(visibility_line(root))
    if who.is_worker:
        parts.append(f"Run id: {os.environ.get('TRIO_RUN_ID', '?')}  Prompt: {os.environ.get('TRIO_PROMPT_ID', '?')}  "
                     f"Branch: {os.environ.get('TRIO_BRANCH', '?')}")
        parts.append(f"Exit signal file: {Path(who.worktree) / '.agents' / 'runtime' / 'exit.json'}")
    parts.append("## Protocol\n" + protocol_text())
    if digest:
        parts.append("## Your digest\n" + digest)
    task = os.environ.get("TRIO_TASK_FILE")
    if who.is_worker and task:
        parts.append("## Task brief\n" + _read(Path(task)))
    if who.role == "architect" and source in ("compact", "resume", "clear"):
        parts.append("You were compacted or resumed: re-read architect/README.md in your worktree and "
                     f"{T.PLUGIN_ROOT / 'agents' / 'architect.md'} before continuing.")
    return "\n\n".join(parts)


def main():
    data = T.read_hook_input()
    who = trio_role.resolve(data)
    trio_role.remember_session(who, data)
    ctx = build(who, data.get("source") or "startup")
    if ctx:
        sys.stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ctx}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
