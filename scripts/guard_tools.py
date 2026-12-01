"""PreToolUse hook for Agent | Task | SendMessage (spec §4.3).

Workers may not spawn subagents or message other sessions.
Architect may use read-only subagents (code search, planning) but not editing ones.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402
import trio_role  # noqa: E402

READ_ONLY_AGENTS = {"explore", "plan", "claude-code-guide", "web-fetch"}


def check(who, tool_name: str, tool_input: dict) -> str | None:
    if who.is_worker:
        return (f"{who.role} may not use {tool_name}. Workers never spawn agents or talk to other sessions; "
                "coordinate through your .agents/ records and your exit.json.")
    if who.role == "architect" and tool_name in ("Agent", "Task"):
        st = str(tool_input.get("subagent_type") or "general-purpose").lower()
        if st not in READ_ONLY_AGENTS:
            return (f"Architect may only use read-only subagents ({', '.join(sorted(READ_ONLY_AGENTS))}). "
                    "Dispatch a worker with dispatch.py for anything that edits files.")
    return None


def main():
    data = T.read_hook_input()
    who = trio_role.resolve(data)
    if who.role in ("outside", "none"):
        return 0
    reason = check(who, data.get("tool_name") or "", data.get("tool_input") or {})
    if reason:
        T.block(reason)
    return 0


if __name__ == "__main__":
    sys.exit(main())
