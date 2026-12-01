"""PreToolUse hook for Bash (and PowerShell) commands (spec §4.3, §4.6).

Best effort only. Workers run in bypassPermissions mode, so this is the local
guard; the binding gate is CI (phase 2). Catches Bash syntax as well as commands
wrapped in `powershell -Command`, `pwsh -c` and `cmd /c`, and Windows paths.
"""
from __future__ import annotations

import os
import re
import shlex
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402
import trio_role  # noqa: E402
import enforce_ownership  # noqa: E402

SEG_SPLIT = re.compile(r"\|\||&&|;|\||\n|`n")
WRITE_MARKERS = re.compile(
    r"(?<![<>=-])>{1,2}(?!&)|\btee\b|\bsed\s+(-[a-z]*\s+)*-i|\bcp\b|\bmv\b|\brm\b|\brmdir\b|\bdel\b|\berase\b|"
    r"\bcopy\b|\bmove\b|\bxcopy\b|\brobocopy\b|\bren\b|\brename\b|set-content|add-content|out-file|new-item|"
    r"remove-item|copy-item|move-item|rename-item|clear-content|\btruncate\b|\bdd\b|\btouch\b|\bln\b|"
    r"\bchmod\b|\binstall\b|\bunlink\b|\bperl\s+-[a-z]*i|write_text|open\(.*['\"][wa]")
NETWORK = re.compile(r"(?<![\w.-])(curl|wget|invoke-webrequest|iwr|invoke-restmethod|irm|ssh|scp|sftp|ftp|nc|ncat|"
                     r"telnet|start-bitstransfer)(\.exe)?(?![\w-])")
LOCALHOST = re.compile(r"(localhost|127\.0\.0\.1|\[::1\])")
ABS_PATH = re.compile(
    r"(?<![\w:/.-])("
    r"[a-z]:[\\/][^\s'\";|&><`)]*"          # C:\x  C:/x
    r"|/[a-z](?:/[^\s'\";|&><`)]*)?(?=[\s'\";|&><`)]|$)"  # /c/x (Git Bash)
    r"|\\\\[^\s'\";|&><`]+"                 # \\server\share
    r"|~(?:[\\/][^\s'\";|&><`)]*)?(?=[\s'\";|&><`)]|$)"
    r"|/(?:etc|usr|var|home|root|opt|bin|sbin|windows|users|program files|programdata)\b[^\s'\";|&><`]*"
    r")")
ENV_HOME = re.compile(r"%userprofile%|%appdata%|%localappdata%|%homepath%|\$env:(userprofile|appdata|localappdata|home)"
                      r"|\$home\b|\$\{?home\}?|%systemroot%|%windir%|%programfiles%")


def _norm_text(cmd: str) -> str:
    return cmd.replace("\\\\", "\\").lower()


def _tokens(seg: str) -> list[str]:
    try:
        return shlex.split(seg, posix=True)
    except ValueError:
        return seg.split()


def _git_args(seg: str) -> list[str] | None:
    """Return lower-cased args after `git` (skipping -c options) if the segment is a git call.
    A `-C <dir>` option is returned first as ["-C", dir]."""
    toks = _tokens(seg)
    for i, t in enumerate(toks):
        base = t.replace("\\", "/").rsplit("/", 1)[-1].lower()
        if base in ("git", "git.exe"):
            rest = toks[i + 1:]
            out, j = [], 0
            cdir = None
            while j < len(rest):
                if rest[j] == "-c" and j + 1 < len(rest):
                    j += 2
                    continue
                if rest[j] == "-C" and j + 1 < len(rest):
                    cdir = rest[j + 1]
                    j += 2
                    continue
                out.append(rest[j].lower())
                j += 1
            return out if cdir is None else ["-C", cdir, *out]
    return None


def check(who, cfg, command: str, cwd: str | None) -> str | None:
    role = who.role
    root = Path(who.root)
    low = _norm_text(command)
    flat = low.replace("\\", "/")
    cwd = cwd or (str(who.worktree) if who.worktree else str(root))
    home_tree = who.worktree if who.is_worker else root
    protected = {cfg["git"]["main_branch"].lower(), cfg["git"]["dev_branch"].lower()}
    prompt_prefix = cfg["git"]["prompt_prefix"].lower()
    writes = bool(WRITE_MARKERS.search(low))
    plugin_root = T.norm(T.PLUGIN_ROOT)

    def is_protected(name: str) -> bool:
        name = name.strip("'\"").removeprefix("refs/heads/").removeprefix("origin/")
        return name in protected or name.startswith(prompt_prefix)

    # ---------------------------------------------------------------- keys
    if ".trio/keys" in flat or "\\.trio\\keys" in low:
        return "the Trio signing-key folder is off limits."

    if re.search(r"config\.py[\"']?\s+apply\b", flat):
        return "only the human applies trio.yaml changes (they run it themselves with a leading !)."

    # ----------------------------------------------------- spawning / tools
    if who.is_worker and re.search(r"dispatch\.py|(?<![\w-])claude(\.exe)?\s+(-p|--print)\b", flat):
        return "workers may not start other agents."

    # -------------------------------------------------------------- gh / api
    if re.search(r"\bgh(\.exe)?\s+pr\s+(merge|create|close|ready|edit)\b", flat):
        return "Trio never merges, creates or edits PRs directly. merge.py open-pr opens the dev -> main PR after the human's yes."
    if re.search(r"\bgh(\.exe)?\s+pr\s+review\b", flat) and re.search(r"--approve|\s-a\b", flat):
        return "Trio never approves pull requests."
    if re.search(r"\bgh(\.exe)?\s+api\b", flat) and re.search(r"\s(-x|--method)\s*(post|put|patch|delete)|\s(-f|--field|-f|--raw-field|--input)\s", flat):
        return "write calls to the GitHub API are not allowed."
    if "api.github.com" in flat and re.search(r"-x\s*(post|put|patch|delete)|--request\s+(post|put|patch|delete)|-method\s+(post|put|patch|delete)|\s-d\s|--data", flat):
        return "write calls to the GitHub API are not allowed."

    # ------------------------------------------------------------------ git
    segments = [s.strip() for s in SEG_SPLIT.split(command) if s.strip()]
    for seg in segments:
        seg_low = seg.lower()
        if "merge.py" in seg_low.replace("\\", "/"):
            continue
        args = _git_args(seg)
        if args is None:
            continue
        gcwd = cwd
        if args[:1] == ["-C"]:
            gcwd = str(Path(cwd) / T.to_native(args[1])) if not Path(T.to_native(args[1])).is_absolute() else T.to_native(args[1])
            if not T.is_within(gcwd, home_tree):
                return f"git -C may only point inside {'your worktree' if who.is_worker else 'the project'}."
            args = args[2:]
        if not args:
            continue
        sub, rest = args[0], args[1:]
        if sub == "push":
            return "pushes are done only by merge.py (and only when a remote is configured)."
        if sub == "update-ref" or (sub == "symbolic-ref" and len([a for a in rest if not a.startswith("-")]) >= 2):
            return "moving refs directly is not allowed; use merge.py."
        if sub == "worktree" and rest and rest[0] in ("add", "remove", "move", "prune", "repair", "lock", "unlock"):
            return "worktrees are managed by dispatch.py and /trio:start, not by roles."
        if sub == "config":
            bad_opts = {"--global", "--system", "--unset", "--unset-all", "--add", "--replace-all", "--rename-section",
                        "--remove-section", "-e", "--edit", "set", "unset", "--file", "-f"}
            if any(a in bad_opts for a in rest):
                return "git config writes are not allowed (Trio passes settings per process)."
            positional = [a for a in rest if not a.startswith("-")]
            read_opts = {"--get", "--get-all", "--get-regexp", "--list", "-l", "get", "list"}
            if len(positional) >= 2 and not any(a in read_opts for a in rest):
                return "git config writes are not allowed (Trio passes settings per process)."
        if sub in ("switch", "checkout"):
            names = [a for a in rest if not a.startswith("-")]
            if any(is_protected(n) for n in names):
                return f"roles never check out {', '.join(sorted(protected))} or prompt branches; work only on your own work/ branch."
        if sub == "branch":
            mod = any(a in ("-f", "--force", "-d", "-D".lower(), "--delete", "-m", "--move", "-c", "--copy") for a in rest)
            names = [a for a in rest if not a.startswith("-")]
            if mod and any(is_protected(n) for n in names):
                return "protected branches (main, dev, prompt/*) can only be moved by merge.py."
            if who.is_worker and mod and any(n.startswith(cfg["git"]["work_prefix"].lower()) and f"/{role}/" not in n for n in names):
                return "you may only change your own work branches."
        if sub in ("commit", "merge", "rebase", "reset", "pull", "cherry-pick", "revert", "am", "fetch"):
            if sub == "fetch":
                continue  # read-only for local branches; merge.py does real syncs
            if sub == "rebase" and any(a in ("--abort", "--continue", "--skip") for a in rest):
                continue
            br = T.current_branch(gcwd)
            if br is None:
                return f"git {sub} on a detached HEAD is not allowed; dispatch.py puts you on your work branch."
            if is_protected(br.lower()):
                return f"git {sub} on '{br}' is not allowed. main, dev and prompt branches change only through merge.py."
            if who.is_worker and not br.lower().startswith(f"{cfg['git']['work_prefix'].lower()}"):
                return f"workers commit only on their own work/ branch (current: {br})."
            if who.is_worker and f"/{role}/" not in br.lower():
                return f"'{br}' is not one of your work branches."

    # ------------------------------------------------------------- cd
    for m in re.finditer(r"(?:^|[;&|\s(])(?:cd|pushd|set-location|sl|chdir)\s+(\"[^\"]*\"|'[^']*'|[^\s;&|)]+)", low):
        target = m.group(1).strip("'\"")
        if target in ("-", ""):
            continue
        p = Path(T.to_native(target))
        p = p if p.is_absolute() else Path(cwd) / p
        if not T.is_within(p, home_tree):
            return f"cd outside {'your worktree' if who.is_worker else 'the project folder'} is not allowed ({target})."

    # ------------------------------------------- human-owned paths by name
    for g in cfg["ownership"].get("human") or []:
        lit = g.lower().replace("\\", "/").split("*", 1)[0].rstrip("/")
        if lit and lit in flat and writes:
            return f"the command names the human-owned path '{lit}' and looks like it writes. Only the human changes it."

    # ---------------------------------------------- other roles' worktrees
    wt_root_rel = cfg["worktrees"]["root"].lower().replace("\\", "/").rstrip("/")
    for r, short in cfg["worktrees"]["names"].items():
        if r == role:
            continue
        pat = re.compile(rf"(?:{re.escape(wt_root_rel)}|(?<![\w])wt)/{re.escape(short.lower())}(?:/|\b)")
        if pat.search(flat):
            if who.is_worker or writes:
                return f"the command touches {r}'s worktree. Roles never work in another role's worktree."

    # ------------------------------------------------- paths outside
    allowed_roots = [home_tree, T.PLUGIN_ROOT, Path(tempfile.gettempdir())]
    if who.is_worker:
        allowed_roots.append(root / ".agents" / "runtime")  # task briefs and digests (read)
    if ENV_HOME.search(low):
        return "the command names a folder outside the project (user profile or system folder)."
    for m in ABS_PATH.finditer(low):
        raw = m.group(1).rstrip(".,")
        if raw in ("/dev/null",) or raw.startswith(("/dev/", "/tmp")) or raw.startswith("/c/windows/system32/cmd"):
            continue
        if re.fullmatch(r"/[a-z]", raw):  # e.g. "cmd /c", "/s" switches
            continue
        if raw.startswith("/") and not re.match(r"^/[a-z](/|$)", raw) and not re.match(r"^/(etc|usr|var|home|root|opt|bin|sbin|windows|users|program files|programdata)\b", raw):
            continue
        native = T.to_native(raw)
        if raw.startswith("~"):
            native = os.path.expanduser(raw)
        try:
            ok = any(T.is_within(native, a) for a in allowed_roots)
        except Exception:
            ok = False
        if not ok:
            if re.search(r"python(3|w)?(\.exe)?$|py\.exe$|git(\.exe)?$|bash(\.exe)?$|node(\.exe)?$|npm(\.cmd)?$", raw):
                continue  # an interpreter called by absolute path
            return f"the command names a path outside {'your worktree' if who.is_worker else 'the project'}: {raw}"

    # ------------------------------------------------ write targets
    for tgt in _write_targets(command):
        t = tgt.strip("'\"")
        if not t or t.lower() in ("/dev/null", "nul", "$null") or t.startswith("&"):
            continue
        reason = enforce_ownership.check(who, cfg, str(Path(cwd) / T.to_native(t)) if not Path(T.to_native(t)).is_absolute() else t)
        if reason:
            return "write through the shell refused: " + reason

    # ---------------------------------------------------- package installs
    if re.search(r"\b(npm|pnpm)(\.cmd)?\s+(i|install|add)\b[^;&|]*\s(-g|--global)\b|\byarn\s+global\b|"
                 r"\b(choco|winget|scoop|brew|apt|apt-get|dnf|yum)\s+(install|add)\b|\bcargo\s+install\b|\bgo\s+install\b|"
                 r"\bpip3?\s+install\b[^;&|]*--user|\bnpx\s+--global\b|install-module|install-package", low):
        return "installs outside the worktree (global, user or system level) are not allowed."
    for m in re.finditer(r"(\S*)\s+-m\s+pip\s+install\b|(?:^|[\s;&|(])(\S*pip3?(?:\.exe)?)\s+install\b", low):
        exe = (m.group(1) or m.group(2) or "").replace("\\", "/")
        if "venv" not in exe and "uv" != exe:
            return ("pip installs must go into a virtual environment inside your worktree "
                    "(e.g. `python -m venv .venv` then `.venv/Scripts/python -m pip install ...`).")

    # ---------------------------------------------------------- network
    if NETWORK.search(low) and not LOCALHOST.search(low):
        configured = {str(v).strip().lower() for v in (cfg.get("commands") or {}).values() if v}
        if low.strip() not in configured:
            return "network tools are not allowed except the role's configured commands and localhost."
    return None


def _write_targets(command: str) -> list[str]:
    out = []
    for m in re.finditer(r"(?<![<>=&\d-])\d?>{1,2}\s*(\"[^\"]+\"|'[^']+'|[^\s;&|)]+)", command):
        out.append(m.group(1))
    for m in re.finditer(r"\btee\s+(?:-a\s+)?(\"[^\"]+\"|'[^']+'|[^\s;&|)]+)", command):
        out.append(m.group(1))
    for m in re.finditer(r"(?i)\b(?:set-content|add-content|out-file|new-item|remove-item|clear-content)\b"
                         r"(?:\s+-(?:path|filepath|literalpath))?\s+(\"[^\"]+\"|'[^']+'|[^\s;&|)-][^\s;&|)]*)", command):
        out.append(m.group(1))
    for seg in SEG_SPLIT.split(command):
        toks = _tokens(seg.strip())
        if not toks:
            continue
        cmd = toks[0].lower().replace("\\", "/").rsplit("/", 1)[-1]
        args = [t for t in toks[1:] if not t.startswith("-")]
        if cmd in ("cp", "mv", "copy", "move", "xcopy", "copy-item", "move-item", "rename-item", "ren") and args:
            out.append(args[-1])
            if cmd in ("mv", "move", "move-item", "rename-item", "ren"):
                out.extend(args[:-1])
        elif cmd in ("rm", "del", "erase", "rmdir", "rd", "unlink", "touch", "truncate"):
            out.extend(args)
        elif cmd == "sed" and any(t.startswith("-i") or t == "--in-place" for t in toks[1:]):
            out.extend(args[1:])
    return out


def main():
    data = T.read_hook_input()
    who = trio_role.resolve(data)
    if who.role == "outside":
        return 0
    trio_role.remember_session(who, data)
    if who.role == "none":
        return 0
    command = (data.get("tool_input") or {}).get("command") or ""
    if not command.strip():
        return 0
    try:
        cfg = T.load_config(who.root)
    except Exception as e:
        T.block(f"cannot read .agents/trio.yaml ({e}); refusing shell commands until it is fixed.")
    reason = check(who, cfg, command, data.get("cwd"))
    if reason:
        T.block(reason)
    return 0


if __name__ == "__main__":
    sys.exit(main())
