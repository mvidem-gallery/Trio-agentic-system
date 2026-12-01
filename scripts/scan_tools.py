"""Finds build tools that would look inside .agents/ (spec §2.4, layer 4).

    python scan_tools.py [--project <root>] [--deep]

Reports each finding with the one-line ignore entry that would fix it. Never
changes product files (D13: Architect proposes the fix as a normal prompt).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402

VSCODE_SNIPPET = """{
  "files.exclude": { "**/.agents/wt": true },
  "search.exclude": { "**/.agents/wt": true, "**/.agents/runtime": true },
  "files.watcherExclude": { "**/.agents/wt/**": true, "**/.agents/runtime/**": true }
}"""

SKIP_DIRS = {".git", ".agents", "node_modules", ".venv", "venv", "dist", "build", "__pycache__", ".next", "target"}


def _files(root: Path, patterns, max_depth=3):
    out = []

    def walk(d: Path, depth):
        if depth > max_depth:
            return
        try:
            entries = list(d.iterdir())
        except OSError:
            return
        for e in entries:
            if e.is_dir():
                if e.name not in SKIP_DIRS:
                    walk(e, depth + 1)
            elif any(re.fullmatch(p, e.name, re.I) for p in patterns):
                out.append(e)
    walk(root, 0)
    return out


def _text(p: Path) -> str:
    try:
        return p.read_text("utf-8", errors="replace")
    except OSError:
        return ""


def scan(root: Path, deep=False) -> list[dict]:
    f = []

    def add(path, tool, problem, fix):
        f.append({"file": str(Path(path).relative_to(root)).replace("\\", "/") if path else "-", "tool": tool,
                  "problem": problem, "fix": fix})

    for p in _files(root, [r"tsconfig.*\.json", r"jsconfig\.json"]):
        t = _text(p)
        if re.search(r'"include"\s*:\s*\[[^\]]*(\.\*|"\./?\.agents|\*\*/\.[^"]*")', t, re.S):
            add(p, "TypeScript", "include pattern names dot-folders explicitly",
                'add ".agents" to "exclude" in ' + p.name)
        if '"include"' not in t and '"files"' not in t and ".agents" not in t:
            add(p, "TypeScript", "no include/files: tsc compiles every .ts below this folder (dot-folders are skipped "
                "by default, but verify with --listFilesOnly)", 'optionally add "exclude": [".agents"]')
    for p in _files(root, [r"jest\.config\.(js|ts|cjs|mjs|json)", r"package\.json"]):
        t = _text(p)
        if p.name == "package.json" and '"jest"' not in t:
            continue
        if ".agents" not in t:
            add(p, "Jest", "Jest crawls dot-folders with its haste map (duplicate package names under .agents/wt)",
                "modulePathIgnorePatterns: ['<rootDir>/.agents/'], testPathIgnorePatterns: ['<rootDir>/.agents/'], "
                "watchPathIgnorePatterns: ['<rootDir>/.agents/']")
    for p in _files(root, [r"vitest\.config\.(js|ts|mjs|cjs|mts)", r"vite\.config\.(js|ts|mjs|cjs|mts)"]):
        t = _text(p)
        if ".agents" not in t:
            add(p, "Vite/Vitest", "the dev-server watcher and Vitest can see the worktrees under .agents/wt",
                "server: { watch: { ignored: ['**/.agents/**'] } }  and  test: { exclude: [...configDefaults.exclude, '**/.agents/**'] }")
    for p in _files(root, [r"eslint\.config\.(js|mjs|cjs|ts)"]):
        if ".agents" not in _text(p):
            add(p, "ESLint (flat config)", "flat config does not ignore dot-folders by default",
                "add { ignores: ['.agents/**'] } as the first config object")
    for p in _files(root, [r"\.eslintignore"]):
        pass
    for p in _files(root, [r"webpack\.config\.(js|ts|cjs|mjs)"]):
        if ".agents" not in _text(p):
            add(p, "webpack", "watchOptions does not exclude .agents", "watchOptions: { ignored: ['**/.agents/**', '**/node_modules'] }")
    for p in _files(root, [r"nodemon\.json"]):
        if ".agents" not in _text(p):
            add(p, "nodemon", "nodemon watches the whole project", '"ignore": [".agents/*"]')
    pkg = root / "package.json"
    if pkg.is_file():
        try:
            pj = json.loads(_text(pkg) or "{}")
        except ValueError:
            pj = {}
        if "nodemonConfig" in pj and ".agents" not in json.dumps(pj["nodemonConfig"]):
            add(pkg, "nodemon", "nodemonConfig watches the whole project", '"ignore": [".agents/*"]')
        if "workspaces" in pj and re.search(r"\*\*", json.dumps(pj["workspaces"])):
            add(pkg, "npm workspaces", "a ** workspace glob can match package.json files under .agents/wt",
                "use explicit workspace folders")
    dockerfiles = _files(root, [r"Dockerfile(\..*)?", r".*\.dockerfile"])
    if dockerfiles:
        di = root / ".dockerignore"
        if not di.is_file():
            add(dockerfiles[0], "Docker", "no .dockerignore: the build context includes .agents/ (all worktrees)",
                "create .dockerignore with the line: .agents")
        elif ".agents" not in _text(di):
            add(di, "Docker", ".dockerignore does not exclude .agents", "add the line: .agents")
    for p in [root / "pyproject.toml", root / "pytest.ini", root / "setup.cfg", root / "tox.ini"]:
        t = _text(p) if p.is_file() else ""
        if re.search(r"norecursedirs\s*=", t) and ".*" not in t and ".agents" not in t:
            add(p, "pytest", "norecursedirs overrides the default that skips dot-folders",
                "add .agents to norecursedirs")
    vs = root / ".vscode" / "settings.json"
    if vs.is_file() and ".agents" not in _text(vs):
        add(vs, "VS Code (workspace)", "workspace settings do not hide .agents/wt",
            "prefer user-level settings (see snippet) so the project is untouched")
    if deep:
        tsc = root / "node_modules" / ".bin" / ("tsc.cmd" if sys.platform == "win32" else "tsc")
        if tsc.exists() and (root / "tsconfig.json").exists():
            try:
                r = subprocess.run([str(tsc), "--listFilesOnly"], cwd=str(root), capture_output=True, text=True, timeout=120)
                hits = [l for l in r.stdout.splitlines() if "/.agents/" in l.replace("\\", "/")]
                if hits:
                    add(root / "tsconfig.json", "TypeScript", f"tsc lists {len(hits)} files under .agents/, e.g. {hits[0]}",
                        'add ".agents" to "exclude"')
            except Exception:
                pass
    return f


def report(findings) -> str:
    if not findings:
        return "Build-tool scan: no tool found that would look inside .agents/."
    lines = ["Build-tool scan: these tools may look inside .agents/ (fix with one ignore line each; "
             "Architect proposes it as a normal prompt, D13):"]
    for x in findings:
        lines.append(f"- [{x['tool']}] {x['file']}: {x['problem']}\n    fix: {x['fix']}")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project")
    ap.add_argument("--deep", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--snippet", action="store_true", help="print the user-level VS Code settings snippet")
    a = ap.parse_args()
    root = Path(a.project) if a.project else (T.find_project_root() or Path.cwd())
    if a.snippet:
        print(VSCODE_SNIPPET)
        return 0
    res = scan(root, a.deep)
    print(json.dumps(res, indent=2) if a.json else report(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
