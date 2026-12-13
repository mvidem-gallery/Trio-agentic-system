"""/trio:version: installed plugin version, the project's .agents/ schema, and whether they fit.

Read-only. Prints one fact per line, then a `Compatibility:` line with one token:
  OK                  the plugin can run this project as it is
  MIGRATION_NEEDED    .agents/ uses an older schema; /trio:start applies the migration itself
  PLUGIN_TOO_OLD      the plugin is older than the project needs; update the plugin
  NOT_A_PROJECT       no .agents/ above the current folder
  CONFIG_ERROR        .agents/trio.yaml could not be read
Then the changelog entry for the installed version. Exits 0 in every state above.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402
import migrate  # noqa: E402

MAX_BULLETS = 6


def changelog_entry(version: str) -> tuple[str, list[str]] | None:
    """The `## <version> ...` heading and its first bullets, or the newest entry if none matches."""
    f = T.PLUGIN_ROOT / "CHANGELOG.md"
    if not f.is_file():
        return None
    sections, cur = [], None
    for line in f.read_text("utf-8").splitlines():
        if line.startswith("## "):
            cur = (line[3:].strip(), [])
            sections.append(cur)
        elif cur and line.startswith("- "):
            cur[1].append(line[2:].strip())
        elif cur and cur[1] and line.startswith("  ") and line.strip():
            cur[1][-1] += " " + line.strip()
    if not sections:
        return None
    for head, bullets in sections:
        if re.match(rf"{re.escape(version)}\b", head):
            return head, bullets
    return sections[0]


def main() -> int:
    # the changelog holds non-ASCII text (arrows, quotes); a Windows console code page cannot print it
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    pv = T.plugin_version()
    out = [f"Plugin: {pv} ({T.PLUGIN_ROOT})", f"Supported .agents/ schema: {T.SCHEMA_VERSION}"]
    root = T.find_project_root()
    if not root:
        out += ["Project: none", "Compatibility: NOT_A_PROJECT", "  This folder is not a Trio project (run /trio:init)."]
    else:
        out.append(f"Project: {root}")
        try:
            cfg = T.load_config(root)
            out.append(f"Project schema: {cfg.get('schema_version', 1)}")
            out.append(f"Project needs plugin >= {cfg.get('plugin_min_version') or 'any'}")
            code, msgs = migrate.status(root)
            token = {0: "OK", 3: "MIGRATION_NEEDED", 4: "PLUGIN_TOO_OLD"}.get(code, "CONFIG_ERROR")
        except Exception as e:  # noqa: BLE001 - report, never crash a read-only command
            token, msgs = "CONFIG_ERROR", [f".agents/trio.yaml could not be read: {e}"]
        out.append(f"Compatibility: {token}")
        out += [f"  {m}" for m in msgs]
    entry = changelog_entry(pv)
    if entry:
        head, bullets = entry
        note = "" if head.startswith(pv) else f" (no entry for {pv}; newest shown)"
        shown = min(len(bullets), MAX_BULLETS)
        out.append(f"\nChangelog {head}{note} ({len(bullets)} change(s), first {shown} shown)")
        out += [f"  - {b}" for b in bullets[:MAX_BULLETS]]
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
