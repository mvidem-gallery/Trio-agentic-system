"""Starts a worker as its own headless Claude Code process (spec §4.1, §4.6).

    python dispatch.py <backend|frontend|architect-ops> --task <brief.md> --title <short-title>
                       [--attach <file> ...] [--timeout-minutes N] [--dry-run]

--attach copies a file the worker needs (a spec, a design note, a sample) into the run's task folder and lists it
in the brief, so Architect never copies files around by hand.

Architect runs this through Bash in the background. When the worker ends, the
dispatcher reads <worktree>/.agents/runtime/exit.json, writes
.agents/runtime/runs/<run-id>.json and prints a one-line result.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402
import build_digests  # noqa: E402
import records as R  # noqa: E402


def find_claude() -> str | None:
    env = os.environ.get("TRIO_CLAUDE_BIN")
    if env and Path(env).exists():
        return env
    w = shutil.which("claude")
    if w:
        return w
    cands = []
    home = Path.home()
    cands += [str(home / ".local" / "bin" / "claude.exe"), str(home / ".local" / "bin" / "claude")]
    appdata = os.environ.get("APPDATA")
    if appdata:
        found = glob.glob(os.path.join(appdata, "Claude", "claude-code", "*", "*", "claude.exe"))

        def ver(p):
            v = Path(p).parent.parent.name
            return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.]", v))
        cands += sorted(found, key=ver, reverse=True)
    for c in cands:
        if Path(c).exists():
            return c
    return None


# Variables a host (the Claude desktop app, an SDK session, or the Architect's own session) sets for
# its own process. Passing them on would tie the worker to the parent session; CLAUDE_CODE_SIMPLE
# would even turn off hooks and plugins (it means --bare).
_HOST_VARS = {"CLAUDECODE", "CLAUDE_CODE_SIMPLE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT", "CLAUDE_PID",
              "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_EFFORT",
              "CLAUDE_CODE_EXECPATH", "CLAUDE_CODE_DESKTOP_APP_VERSION", "CLAUDE_CODE_ACCOUNT_UUID",
              "CLAUDE_CODE_ORGANIZATION_UUID", "CLAUDE_CODE_USER_EMAIL", "CLAUDE_CODE_OAUTH_SCOPES",
              "CLAUDE_CODE_STARTUP_FAILURE_RESULTS", "CLAUDE_CODE_TERMINAL_MCP_TOOLS", "CLAUDE_CODE_DISABLE_CRON",
              "CLAUDE_CODE_EAGER_FLUSH", "CLAUDE_CODE_DISABLE_TERMINAL_TITLE", "USE_LOCAL_OAUTH", "USE_STAGING_OAUTH",
              "CLAUDE_PLUGIN_ROOT", "CLAUDE_PLUGIN_DATA", "CLAUDE_PROJECT_DIR", "CLAUDE_ENV_FILE", "API_TIMEOUT_MS"}
_HOST_PREFIXES = ("CLAUDE_CODE_HOST_", "CLAUDE_CODE_MESSAGING_", "CLAUDE_CODE_SDK_", "CLAUDE_AGENT_SDK_",
                  "CLAUDE_CODE_EMIT_", "CLAUDE_CODE_ENABLE_SDK_", "CLAUDE_PREVIEW_")


# Workers commit with the human's git config identity and add nothing to commit messages: no inherited
# identity overrides, and Claude Code's own commit/PR attribution switched off for the worker process.
WORKER_SETTINGS = json.dumps({"includeCoAuthoredBy": False, "attribution": {"commit": "", "pr": ""}})


def worker_env(base) -> dict:
    env = {k: v for k, v in base.items() if k not in _HOST_VARS and not k.startswith(_HOST_PREFIXES)
           and k not in T.IDENTITY_ENV}
    if base.get("CLAUDE_CODE_DESKTOP_APP_VERSION") or base.get("CLAUDE_CODE_SDK_HAS_HOST_AUTH_REFRESH"):
        env.pop("ANTHROPIC_BASE_URL", None)  # the desktop host's local proxy, not a user setting
    return env


def auth_ok(claude: str, env: dict) -> bool:
    """True if the CLI can authenticate on its own (signed in, or an API key / 3P provider is configured)."""
    if any(env.get(k) for k in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK",
                                "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")):
        return True
    try:
        r = subprocess.run([claude, "auth", "status"], env=env, capture_output=True, text=True, timeout=60,
                           encoding="utf-8", errors="replace")
        return bool(json.loads(r.stdout or "{}").get("loggedIn"))
    except Exception:
        return True  # unknown: let the run try and report its own error


def plugin_installed() -> bool:
    """True when this plugin copy is an installed plugin (so `--agent trio:<role>` and the hooks load by themselves)."""
    p = T.norm(T.PLUGIN_ROOT)
    return "/.claude/plugins/" in p


# ---------------------------------------------------------------- Windows job object
class _Job:
    """Kill the whole process tree (dev servers included) when the worker ends."""

    def __init__(self):
        self.handle = None
        if os.name != "nt":
            return
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            self.k32 = k32
            h = k32.CreateJobObjectW(None, None)

            class IO_COUNTERS(ctypes.Structure):
                _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]

            class BASIC(ctypes.Structure):
                _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                            ("SchedulingClass", wintypes.DWORD)]

            class EXT(ctypes.Structure):
                _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS),
                            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]
            info = EXT()
            info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            k32.SetInformationJobObject(h, 9, ctypes.byref(info), ctypes.sizeof(info))
            self.handle = h
        except Exception:
            self.handle = None

    def assign(self, proc):
        if not self.handle:
            return
        try:
            self.k32.AssignProcessToJobObject(self.handle, int(proc._handle))
        except Exception:
            pass

    def close(self):
        if self.handle:
            try:
                self.k32.TerminateJobObject(self.handle, 1)
                self.k32.CloseHandle(self.handle)
            except Exception:
                pass


def kill_tree(proc):
    if proc.poll() is not None and os.name != "nt":
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, 9)
        except Exception:
            proc.kill()


def log_tail(log: Path, n=20) -> str:
    try:
        lines = log.read_text("utf-8", errors="replace").splitlines()[-200:]
    except Exception:
        return ""
    texts = []
    for l in lines:
        try:
            ev = json.loads(l)
        except Exception:
            texts.append(l)
            continue
        if ev.get("type") == "result":
            texts.append(f"result: {ev.get('subtype')} {str(ev.get('result', ''))[:400]}")
        elif ev.get("type") == "assistant":
            for c in (ev.get("message") or {}).get("content", []):
                if c.get("type") == "text":
                    texts.append(c["text"][:300])
    return "\n".join(texts[-n:])


def subtask_note(prog: dict | None) -> str:
    """' (3/5 subtasks done)' for the result line, or '' when the worker did not split its task."""
    if not prog:
        return ""
    return f" ({prog['done']}/{prog['total']} subtasks done)"


def worker_branch_name(prompt: str, title: str, role: str) -> str:
    """The worker's branch describes its part of the change, with the prompt branch's type:
    prompt `feat/login-form`, title 'login API' -> `feat/login-api`. A title that repeats the prompt branch gets
    the role's short worktree name appended (`feat/login-form-be`) so the two stay apart."""
    kind = prompt.split("/", 1)[0] if "/" in prompt and prompt.split("/", 1)[0] in T.BRANCH_TYPES else None
    name = T.branch_name(title, kind)
    if name.lower() == prompt.lower():
        name = f"{name}-{T.DEFAULT_WT_NAMES.get(role, role)}"
    return name


def prepare_branch(root, cfg, role, title, prompt, num, env_git) -> tuple[Path, str]:
    """Create the role's worktree if needed and put it on the role's branch for this title: an existing branch of
    the role with that name (or name-N) is reused, as is an unfinished branch the worktree is already on."""
    wt = T.worktree_path(root, cfg, role)
    if not (wt / ".git").exists():
        wt.parent.mkdir(parents=True, exist_ok=True)
        T.git(root, "worktree", "prune", check=False)
        T.git(root, "worktree", "add", "--detach", str(wt), prompt, env=env_git)
    if not T.is_clean(wt):
        print(f"[trio] {wt} has uncommitted changes from an earlier run; the worker must resolve them first. "
              "Re-dispatch with a brief that says so, or inspect the worktree.", file=sys.stderr)
    want = worker_branch_name(prompt, title, role)
    mine = T.work_branches(root, cfg, num, role)
    cur = T.current_branch(wt)
    same = [b for b in mine if b == want or re.fullmatch(re.escape(want) + r"-\d+", b)]
    if cur in same:
        return wt, cur
    if same:
        T.git(wt, "switch", same[0], env=env_git)
        return wt, same[0]
    if cur in mine:
        return wt, cur  # keep the unfinished branch the worker already has
    branch = T.unique_branch(root, want, cfg)
    T.switch_marked(wt, root, branch, prompt, num, role, env_git)
    return wt, branch


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("role", choices=T.WORKERS)
    ap.add_argument("--task", required=True, help="task brief (markdown)")
    ap.add_argument("--title", required=True, help="what this worker changes, a few words ('login API'); names its branch, e.g. feat/login-api")
    ap.add_argument("--attach", action="append", default=[], metavar="FILE",
                    help="a file the worker needs (spec, design note); copied next to the brief and listed in it")
    ap.add_argument("--timeout-minutes", type=int)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if os.environ.get("TRIO_ROLE") in T.WORKERS:
        print("[trio] workers may not dispatch other workers", file=sys.stderr)
        return 2
    root = T.find_project_root()
    if not root:
        print("[trio] not inside a Trio project", file=sys.stderr)
        return 1
    cfg = T.load_config(root)
    prompt = T.open_prompt(root, cfg)
    if not prompt:
        print("[trio] no prompt is open; open one with merge.py open-prompt first", file=sys.stderr)
        return 1
    num = T.prompt_number(root, prompt)
    role = a.role
    T.require_identity(root)  # workers commit as the human's own git identity; Trio never invents one
    env_git = T.git_config_env(cfg)

    # 1. worktree + branch
    wt, branch = prepare_branch(root, cfg, role, a.title, prompt, num, env_git)

    # 2. digest + task file
    rt = T.runtime_dir(root)
    run_id = time.strftime("%Y-%m-%dT%H-%M-%S") + f"-{role}-{secrets.token_hex(2)}"
    tasks = rt / "tasks"
    tasks.mkdir(parents=True, exist_ok=True)
    task_file = tasks / f"{run_id}.md"
    text = Path(a.task).read_text("utf-8")
    if a.attach:
        files_dir = tasks / f"{run_id}-files"
        listed = []
        for src in a.attach:
            sp = Path(src)
            if not sp.is_absolute():
                sp = Path.cwd() / sp
            if not sp.is_file():
                print(f"[trio] cannot attach {src}: no such file", file=sys.stderr)
                return 1
            files_dir.mkdir(parents=True, exist_ok=True)
            dst = files_dir / sp.name
            shutil.copyfile(sp, dst)
            listed.append(f"- {dst} (copy of {src})")
        text = text.rstrip("\n") + "\n\n## Attached files\nRead these before you start:\n" + "\n".join(listed) + "\n"
    T.write_text(task_file, text)
    build_digests.build_all(root, cfg, [role])
    exit_file = wt / ".agents" / "runtime" / "exit.json"
    exit_file.parent.mkdir(parents=True, exist_ok=True)
    for f in (exit_file, exit_file.parent / "stop_attempts"):
        if f.exists():
            f.unlink()

    # 3. launch
    claude = find_claude()
    runs = rt / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    log = runs / f"{run_id}.log"
    model = cfg["models"].get(role) or "sonnet"
    args = [claude or "claude", "-p", "--agent", f"trio:{role}", "--model", str(model),
            "--permission-mode", "bypassPermissions", "--output-format", "stream-json", "--verbose",
            "--disallowedTools", "Agent", "Task", "SendMessage", "--settings", WORKER_SETTINGS]
    if not plugin_installed():
        args += ["--plugin-dir", str(T.PLUGIN_ROOT)]
    env = worker_env(os.environ)
    env.update(env_git)
    env.update({
        "TRIO_ROLE": role, "TRIO_WORKTREE": str(wt), "TRIO_PROJECT_ROOT": str(root), "TRIO_RUN_ID": run_id,
        "TRIO_PROMPT_ID": num, "TRIO_BRANCH": branch, "TRIO_TASK_FILE": str(task_file),
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    })
    brief = (f"You are the Trio {role}. Your task brief is below and in {task_file}. Your digest, the protocol and "
             f"the brief were also injected at session start. Work in {wt} on branch {branch}. Finish by writing "
             f"{exit_file}.\n\n" + task_file.read_text("utf-8"))
    status = {"run_id": run_id, "role": role, "prompt_id": num, "branch": branch, "worktree": str(wt),
              "started": T.now_iso(), "state": "RUNNING", "log": str(log), "pid": None}
    T.write_json(runs / f"{run_id}.json", status)
    if a.dry_run:
        print(json.dumps({"args": args, "cwd": str(wt), "run_id": run_id}, indent=2))
        return 0
    problem = None if claude else "Claude Code CLI not found. Install it or set TRIO_CLAUDE_BIN to claude(.exe)."
    if claude and not auth_ok(claude, env):
        problem = (f"the Claude Code CLI is not signed in. The human runs once:  \"{claude}\" auth login  "
                   "(workers cannot use the desktop app's sign-in).")
    if problem:
        status.update(state="FAILED", summary=problem, ended=T.now_iso())
        T.write_json(runs / f"{run_id}.json", status)
        print(f"[trio] {run_id} FAILED: {problem}")
        return 1
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    timeout = 60 * (a.timeout_minutes or int(cfg["dispatch"].get("timeout_minutes", 60)))
    job = _Job()
    timed_out = False
    with open(log, "w", encoding="utf-8") as lf:
        proc = subprocess.Popen(args, cwd=str(wt), env=env, stdin=subprocess.PIPE, stdout=lf, stderr=subprocess.STDOUT,
                                creationflags=flags, start_new_session=(os.name != "nt"))
        job.assign(proc)
        status["pid"] = proc.pid
        T.write_json(runs / f"{run_id}.json", status)
        try:
            proc.stdin.write(brief.encode("utf-8"))
            proc.stdin.close()
        except Exception:
            pass
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_tree(proc)
            rc = proc.wait()
    job.close()

    # 4. result
    ex = T.read_json(exit_file)
    errs = T.validate(ex, T.load_schema("exit")) if ex is not None else ["missing exit.json"]
    if ex is None or errs:
        ex = {"role": role, "run_id": run_id, "state": "FAILED", "prompt_id": num, "branch": branch,
              "head_sha": T.git_out(wt, "rev-parse", "HEAD", check=False), "change_ids": [],
              "summary": ("timed out after %d min. " % (timeout // 60) if timed_out else "") +
                         f"process exit {rc}; exit.json problems: {'; '.join(errs)}. Last log lines:\n{log_tail(log)}",
              "questions": [], "next": "Architect: read the run log and re-dispatch with guidance or ask the human.",
              "synthetic": True}
    status.update(ex)
    status.update(ended=T.now_iso(), process_exit=rc, log=str(log), worktree=str(wt))
    prog = R.run_progress(R.subtasks_in(wt, role)[0], run_id, num)
    if prog:
        status["subtasks"] = prog
    T.write_json(runs / f"{run_id}.json", status)
    print(f"[trio] {run_id} {role} {ex['state']}{subtask_note(prog)}: {str(ex.get('summary', ''))[:300]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
