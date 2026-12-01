"""The prompt queue in .agents/queue.yaml (spec §6.0, D4). Git-ignored, kept across sessions.

    python queue_cmd.py list
    python queue_cmd.py add --text-file <file> [--note "..."]
    python queue_cmd.py drop <position>
    python queue_cmd.py move <from> <to>
    python queue_cmd.py pop            # print and remove the first entry (when it is started)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402
import records as R  # noqa: E402


def save(root, items):
    f = T.agents_dir(root) / "queue.yaml"
    f.write_text("# Trio prompt queue (git-ignored, never cleaned automatically). First entry runs next.\n"
                 + T.yaml_dump({"queue": items}), "utf-8")


def main():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("list")
    p = sp.add_parser("add")
    p.add_argument("--text-file", required=True)
    p.add_argument("--note", default="")
    p = sp.add_parser("drop")
    p.add_argument("pos", type=int)
    p = sp.add_parser("move")
    p.add_argument("src", type=int)
    p.add_argument("dst", type=int)
    sp.add_parser("pop")
    a = ap.parse_args()
    root = T.find_project_root()
    if not root:
        print("not inside a Trio project", file=sys.stderr)
        return 1
    q = R.queue(root)
    if a.cmd == "add":
        q.append({"text": Path(a.text_file).read_text("utf-8").strip(), "queued": T.now_iso(), "note": a.note or None})
        save(root, q)
        print(f"queued at position {len(q)}")
    elif a.cmd == "drop":
        item = q.pop(a.pos - 1)
        save(root, q)
        print(f"dropped: {item['text'][:100]}")
    elif a.cmd == "move":
        item = q.pop(a.src - 1)
        q.insert(a.dst - 1, item)
        save(root, q)
        print(f"moved to position {a.dst}")
    elif a.cmd == "pop":
        if not q:
            print("queue is empty")
            return 0
        item = q.pop(0)
        save(root, q)
        print(item["text"])
        return 0
    for i, e in enumerate(q):
        print(f"{i + 1}. [{e.get('queued')}] {str(e.get('text'))[:200]}" + (f"  (note: {e['note']})" if e.get("note") else ""))
    if not q:
        print("queue is empty")
    return 0


if __name__ == "__main__":
    sys.exit(main())
