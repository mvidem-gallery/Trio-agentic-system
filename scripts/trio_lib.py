"""Shared helpers for every Trio script.

Standard library only. Contains:
  * a small YAML subset reader/writer (enough for trio.yaml, changes.yaml,
    reviews.yaml and queue.yaml),
  * a small JSON Schema subset validator,
  * project / config discovery,
  * ownership matching,
  * git helpers.
"""
from __future__ import annotations

import datetime as _dt
import fnmatch
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

PLUGIN_ROOT = Path(os.environ.get("CLAUDE_PLUGIN_ROOT") or Path(__file__).resolve().parent.parent)
SCHEMA_VERSION = 1
ROLES = ("architect", "backend", "frontend", "architect-ops")
WORKERS = ("backend", "frontend", "architect-ops")
DEFAULT_WT_NAMES = {"architect": "arch", "backend": "be", "frontend": "fe", "architect-ops": "ops"}
ROLE_RECORD_DIR = {"architect": "architect", "backend": "backend", "frontend": "frontend", "architect-ops": "ops"}


def plugin_version() -> str:
    try:
        return json.loads((PLUGIN_ROOT / ".claude-plugin" / "plugin.json").read_text("utf-8"))["version"]
    except Exception:
        return "0.0.0"


# --------------------------------------------------------------------------
# YAML subset
# --------------------------------------------------------------------------
class YamlError(ValueError):
    pass


def _strip_comment(line: str) -> str:
    out, q = [], None
    for i, ch in enumerate(line):
        if q:
            out.append(ch)
            if ch == q:
                q = None
        elif ch in "'\"":
            q = ch
            out.append(ch)
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            break
        else:
            out.append(ch)
    return "".join(out).rstrip()


def _split_flow(s: str) -> list[str]:
    parts, depth, q, cur = [], 0, None, []
    for ch in s:
        if q:
            cur.append(ch)
            if ch == q:
                q = None
            continue
        if ch in "'\"":
            q = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
            continue
        cur.append(ch)
    if "".join(cur).strip():
        parts.append("".join(cur).strip())
    return parts


def _find_colon(s: str) -> int:
    q = None
    depth = 0
    for i, ch in enumerate(s):
        if q:
            if ch == q:
                q = None
            continue
        if ch in "'\"":
            q = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == ":" and depth == 0 and (i + 1 == len(s) or s[i + 1] in " \t"):
            return i
    return -1


def _scalar(s: str):
    s = s.strip()
    if s == "":
        return None
    if s.startswith("[") and s.endswith("]"):
        return [_scalar(p) for p in _split_flow(s[1:-1])]
    if s.startswith("{") and s.endswith("}"):
        d = {}
        for p in _split_flow(s[1:-1]):
            c = _find_colon(p + " ")
            if c < 0:
                raise YamlError(f"bad flow mapping entry: {p}")
            d[_key(p[:c])] = _scalar(p[c + 1:])
        return d
    if len(s) >= 2 and s[0] == s[-1] == '"':
        return json.loads(s)
    if len(s) >= 2 and s[0] == s[-1] == "'":
        return s[1:-1].replace("''", "'")
    low = s.lower()
    if low in ("null", "~"):
        return None
    if low == "true":
        return True
    if low == "false":
        return False
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if re.fullmatch(r"-?\d+\.\d+", s):
        return float(s)
    return s


def _key(s: str):
    s = s.strip()
    v = _scalar(s)
    return v if isinstance(v, str) else s


def yaml_load(text: str):
    lines = []
    raw = text.replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(raw):
        line = raw[i]
        if "\t" in line[: len(line) - len(line.lstrip())]:
            raise YamlError(f"tabs are not allowed for indentation (line {i + 1})")
        stripped = _strip_comment(line)
        if stripped.strip() in ("---", "..."):
            i += 1
            continue
        if stripped.strip():
            ind = len(stripped) - len(stripped.lstrip(" "))
            content = stripped.strip()
            # block scalars | and >
            m = re.match(r"^(.*?)(:\s+|-\s+|^)([|>])([-+]?)$", content)
            if m and content.endswith(("|", ">", "|-", ">-", "|+", ">+")) and (m.group(2) or content in ("|", ">")):
                style = m.group(3)
                block, j = [], i + 1
                child_ind = None
                while j < len(raw):
                    nl = raw[j]
                    if nl.strip() == "":
                        block.append("")
                        j += 1
                        continue
                    nind = len(nl) - len(nl.lstrip(" "))
                    if nind <= ind:
                        break
                    if child_ind is None:
                        child_ind = nind
                    block.append(nl[child_ind:])
                    j += 1
                while block and block[-1] == "":
                    block.pop()
                val = "\n".join(block) + "\n" if style == "|" else " ".join(b for b in block if b) + "\n"
                if m.group(4) == "-":
                    val = val.rstrip("\n")
                prefix = content[: -len(m.group(3) + m.group(4))].rstrip()
                lines.append((ind, prefix + " " + json.dumps(val) if prefix else json.dumps(val), i + 1))
                i = j
                continue
            lines.append((ind, content, i + 1))
        i += 1
    if not lines:
        return None
    val, pos = _parse_block(lines, 0, lines[0][0])
    if pos != len(lines):
        raise YamlError(f"unexpected content at line {lines[pos][2]}")
    return val


def _parse_block(lines, pos, ind):
    if lines[pos][1].startswith("- ") or lines[pos][1] == "-":
        return _parse_seq(lines, pos, ind)
    return _parse_map(lines, pos, ind)


def _parse_seq(lines, pos, ind):
    out = []
    while pos < len(lines) and lines[pos][0] == ind and (lines[pos][1].startswith("- ") or lines[pos][1] == "-"):
        rest = lines[pos][1][1:].strip()
        lineno = lines[pos][2]
        pos += 1
        if rest == "":
            if pos < len(lines) and lines[pos][0] > ind:
                v, pos = _parse_block(lines, pos, lines[pos][0])
            else:
                v = None
            out.append(v)
        elif _find_colon(rest + " ") >= 0 and not rest.startswith(("[", "{", '"', "'")):
            # mapping item starting on the dash line
            child_ind = ind + 2
            sub = [(child_ind, rest, lineno)]
            while pos < len(lines) and lines[pos][0] > ind:
                sub.append(lines[pos])
                pos += 1
            v, p2 = _parse_map(sub, 0, child_ind)
            if p2 != len(sub):
                raise YamlError(f"bad indentation near line {sub[p2][2]}")
            out.append(v)
        else:
            out.append(_scalar(rest))
    if pos < len(lines) and lines[pos][0] > ind:
        raise YamlError(f"bad indentation at line {lines[pos][2]}")
    return out, pos


def _parse_map(lines, pos, ind):
    out = {}
    while pos < len(lines) and lines[pos][0] == ind:
        content, lineno = lines[pos][1], lines[pos][2]
        if content.startswith("- "):
            break
        c = _find_colon(content + " ")
        if c < 0:
            raise YamlError(f"expected 'key: value' at line {lineno}: {content}")
        key = _key(content[:c])
        rest = content[c + 1:].strip()
        pos += 1
        if rest == "":
            if pos < len(lines) and (lines[pos][0] > ind or (lines[pos][0] == ind and lines[pos][1].startswith("- "))):
                v, pos = _parse_block(lines, pos, lines[pos][0])
            else:
                v = None
        else:
            v = _scalar(rest)
        out[key] = v
    if pos < len(lines) and lines[pos][0] > ind:
        raise YamlError(f"bad indentation at line {lines[pos][2]}")
    return out, pos


_PLAIN_OK = re.compile(r"^[A-Za-z0-9_./@][A-Za-z0-9_./@ \-+()]*$")


def _dump_scalar(v) -> str:
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v)
    if (_PLAIN_OK.match(s) and not s.endswith(" ") and s.lower() not in ("null", "true", "false", "~")
            and not re.fullmatch(r"-?\d+(\.\d+)?", s) and ": " not in s and " #" not in s):
        return s
    return json.dumps(s, ensure_ascii=False)


def yaml_dump(data, indent: int = 0) -> str:
    pad = " " * indent
    out = []
    if isinstance(data, dict):
        if not data:
            return pad + "{}\n"
        for k, v in data.items():
            if isinstance(v, (dict, list)) and v:
                out.append(f"{pad}{_dump_scalar(k)}:\n{yaml_dump(v, indent + 2)}")
            elif isinstance(v, dict):
                out.append(f"{pad}{_dump_scalar(k)}: {{}}\n")
            elif isinstance(v, list):
                out.append(f"{pad}{_dump_scalar(k)}: []\n")
            else:
                out.append(f"{pad}{_dump_scalar(k)}: {_dump_scalar(v)}\n")
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and item:
                body = yaml_dump(item, indent + 2)
                out.append(pad + "- " + body[indent + 2:])
            elif isinstance(item, list) and item:
                out.append(f"{pad}-\n{yaml_dump(item, indent + 2)}")
            else:
                out.append(f"{pad}- {_dump_scalar(item if not isinstance(item, (dict, list)) else None)}\n")
    else:
        out.append(pad + _dump_scalar(data) + "\n")
    return "".join(out)


# --------------------------------------------------------------------------
# JSON Schema subset validator
# --------------------------------------------------------------------------
_TYPES = {
    "object": dict, "array": list, "string": str, "boolean": bool,
    "integer": int, "number": (int, float), "null": type(None),
}


def validate(instance, schema: dict, path: str = "$") -> list[str]:
    errs: list[str] = []
    t = schema.get("type")
    if t:
        types = t if isinstance(t, list) else [t]
        ok = False
        for tt in types:
            py = _TYPES[tt]
            if isinstance(instance, py) and not (tt in ("integer", "number") and isinstance(instance, bool)):
                ok = True
        if not ok:
            return [f"{path}: expected {t}, got {type(instance).__name__}"]
    if "enum" in schema and instance not in schema["enum"]:
        errs.append(f"{path}: {instance!r} is not one of {schema['enum']}")
    if "const" in schema and instance != schema["const"]:
        errs.append(f"{path}: must be {schema['const']!r}")
    if isinstance(instance, str):
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            errs.append(f"{path}: {instance!r} does not match {schema['pattern']}")
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errs.append(f"{path}: shorter than {schema['minLength']}")
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errs.append(f"{path}: below minimum {schema['minimum']}")
    if isinstance(instance, dict):
        for r in schema.get("required", []):
            if r not in instance:
                errs.append(f"{path}: missing required '{r}'")
        props = schema.get("properties", {})
        for k, v in instance.items():
            if k in props:
                errs += validate(v, props[k], f"{path}.{k}")
            elif isinstance(schema.get("additionalProperties"), dict):
                errs += validate(v, schema["additionalProperties"], f"{path}.{k}")
            elif schema.get("additionalProperties") is False:
                errs.append(f"{path}: unexpected property '{k}'")
    if isinstance(instance, list):
        if "items" in schema:
            for i, v in enumerate(instance):
                errs += validate(v, schema["items"], f"{path}[{i}]")
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errs.append(f"{path}: needs at least {schema['minItems']} items")
    for sub in schema.get("allOf", []):
        errs += validate(instance, sub, path)
    if "if" in schema:
        if not validate(instance, schema["if"], path):
            errs += validate(instance, schema.get("then", {}), path)
    return errs


def load_schema(name: str) -> dict:
    return json.loads((PLUGIN_ROOT / "schemas" / f"{name}.schema.json").read_text("utf-8"))


# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------
def to_native(p: str) -> str:
    """Convert Git Bash style /c/x paths to C:/x on Windows."""
    if os.name == "nt":
        m = re.match(r"^/([a-zA-Z])(/|$)(.*)", p)
        if m:
            return f"{m.group(1).upper()}:/{m.group(3)}"
        if p.startswith("~"):
            return os.path.expanduser(p)
    return p


def norm(p) -> str:
    """Canonical comparable form of a path: realpath, forward slashes, case-folded on Windows."""
    s = os.path.realpath(to_native(str(p)))
    s = s.replace("\\", "/")
    if os.name == "nt":
        s = s.lower()
    return s.rstrip("/") if len(s) > 3 else s


def is_within(child, parent) -> bool:
    c, p = norm(child), norm(parent)
    return c == p or c.startswith(p.rstrip("/") + "/")


def rel_posix(child, parent) -> str:
    c, p = norm(child), norm(parent)
    if c == p:
        return ""
    return c[len(p.rstrip("/")) + 1:]


def find_project_root(start=None) -> Path | None:
    env = os.environ.get("TRIO_PROJECT_ROOT")
    if env and Path(env).is_dir():
        return Path(env)
    d = Path(to_native(str(start or os.getcwd()))).resolve()
    for cand in [d, *d.parents]:
        ag = cand / ".agents"
        if (ag / "trio.yaml").is_file() or ((ag / "wt").is_dir() and (ag / "runtime").is_dir()):
            # inside a role worktree: <root>/.agents/wt/<name>
            if cand.parent.name == "wt" and cand.parent.parent.name == ".agents":
                return cand.parent.parent.parent
            return cand
    return None


def agents_dir(root) -> Path:
    return Path(root) / ".agents"


def runtime_dir(root) -> Path:
    p = agents_dir(root) / "runtime"
    p.mkdir(parents=True, exist_ok=True)
    return p


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------
def load_config(root) -> dict:
    """The committed config on dev is authoritative. The root file is used when the root
    checkout is on dev (so the human's uncommitted edits apply) or when dev has none yet."""
    f = agents_dir(root) / "trio.yaml"
    text = None
    dev = "dev"
    if f.is_file():
        try:
            dev = ((yaml_load(f.read_text("utf-8")) or {}).get("git") or {}).get("dev_branch") or "dev"
        except YamlError:
            pass
    if f.is_file() and current_branch(root) == dev:
        text = f.read_text("utf-8")
    else:
        r = git(root, "show", f"{dev}:.agents/trio.yaml", check=False)
        if r.returncode == 0:
            text = r.stdout
        elif f.is_file():
            text = f.read_text("utf-8")
    if text is None:
        raise FileNotFoundError("no .agents/trio.yaml found")
    cfg = yaml_load(text) or {}
    return with_defaults(cfg)


def with_defaults(cfg: dict) -> dict:
    cfg.setdefault("schema_version", SCHEMA_VERSION)
    g = cfg.setdefault("git", {}) or {}
    cfg["git"] = g
    g.setdefault("main_branch", "main")
    g.setdefault("dev_branch", "dev")
    g.setdefault("prompt_merge", "no-ff")
    g.setdefault("remote", "none")
    g.setdefault("autocrlf", "false")
    m = cfg.setdefault("models", {}) or {}
    cfg["models"] = m
    for r, d in (("architect", "opus"), ("backend", "sonnet"), ("frontend", "sonnet"), ("architect-ops", "sonnet")):
        m.setdefault(r, d)
    wt = cfg.setdefault("worktrees", {}) or {}
    cfg["worktrees"] = wt
    wt.setdefault("root", ".agents/wt")
    names = wt.setdefault("names", {}) or {}
    wt["names"] = names
    for r, n in DEFAULT_WT_NAMES.items():
        names.setdefault(r, n)
    cfg.setdefault("ownership", {})
    for r in ["human", *ROLES]:
        if cfg["ownership"].get(r) is None:
            cfg["ownership"][r] = []
    cfg["paths"] = cfg.get("paths") or {}
    cfg["paths"].setdefault("contract", ".agents/contracts/openapi.yaml")
    cfg["commands"] = cfg.get("commands") or {}
    lim = cfg.setdefault("limits", {}) or {}
    cfg["limits"] = lim
    lim.setdefault("unreviewed_cap", 3)
    lim.setdefault("big_lines", 250)
    lim.setdefault("big_files", 8)
    cfg.setdefault("dispatch", {})
    cfg["dispatch"] = cfg["dispatch"] or {}
    cfg["dispatch"].setdefault("timeout_minutes", 60)
    return cfg


def remote_of(cfg) -> str | None:
    r = (cfg.get("git") or {}).get("remote")
    return None if r in (None, "", "none", False) else str(r)


def worktree_path(root, cfg, role) -> Path:
    return Path(root) / cfg["worktrees"]["root"] / cfg["worktrees"]["names"][role]


def role_test_command(cfg, role) -> str | None:
    key = {"backend": "backend_test", "frontend": "frontend_test", "architect-ops": "ops_test", "architect": None}[role]
    return cfg["commands"].get(key) if key else None


# --------------------------------------------------------------------------
# Ownership
# --------------------------------------------------------------------------
def glob_match(path: str, pattern: str) -> bool:
    """Case-insensitive glob where ** spans folders and * stays inside one."""
    path = path.replace("\\", "/").lower()
    if path.startswith("./"):
        path = path[2:]
    pattern = pattern.replace("\\", "/").lower()
    if pattern.startswith("./"):
        pattern = pattern[2:]
    rx = ""
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            rx += "(?:.*/)?"
            i += 3
        elif pattern.startswith("**", i):
            rx += ".*"
            i += 2
        elif pattern[i] == "*":
            rx += "[^/]*"
            i += 1
        elif pattern[i] == "?":
            rx += "[^/]"
            i += 1
        else:
            rx += re.escape(pattern[i])
            i += 1
    return re.fullmatch(rx, path) is not None


def owner_of(cfg, relpath: str) -> str | None:
    """First match wins, in the order of the ownership map."""
    relpath = relpath.replace("\\", "/")
    for role, globs in (cfg.get("ownership") or {}).items():
        for g in globs or []:
            if glob_match(relpath, g):
                return role
    return None


# --------------------------------------------------------------------------
# git
# --------------------------------------------------------------------------
BASE_GIT_CONFIG = {"core.longpaths": "true", "core.autocrlf": "false"}


def git(cwd, *args, check=True, env=None, input=None) -> subprocess.CompletedProcess:
    """Run git. Inside Trio's own checkouts (anything under .agents/: role worktrees and temporary merge
    worktrees) it adds Trio's per-process settings (spec §4.6: the same core.autocrlf for every role,
    long paths on). In the human's checkout the human's own git settings apply unchanged."""
    e = dict(os.environ)
    trio_tree = "/.agents/" in (str(Path(str(cwd)).resolve()).replace("\\", "/") + "/")
    if trio_tree and "GIT_CONFIG_COUNT" not in e and not (env and "GIT_CONFIG_COUNT" in env):
        e["GIT_CONFIG_COUNT"] = str(len(BASE_GIT_CONFIG))
        for i, (k, v) in enumerate(BASE_GIT_CONFIG.items()):
            e[f"GIT_CONFIG_KEY_{i}"] = k
            e[f"GIT_CONFIG_VALUE_{i}"] = v
    for k in IDENTITY_ENV:  # the human's git config decides who commits, never an inherited override
        e.pop(k, None)
    if env:
        e.update({k: v for k, v in env.items() if k not in IDENTITY_ENV})
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=e, input=input)
    if check and r.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed ({r.returncode}): {r.stderr.strip() or r.stdout.strip()}")
    return r


class GitError(RuntimeError):
    pass


def git_out(cwd, *args, check=True, env=None) -> str:
    return git(cwd, *args, check=check, env=env).stdout.strip()


def branch_exists(root, name) -> bool:
    return git(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}", check=False).returncode == 0


def rev(root, ref) -> str | None:
    r = git(root, "rev-parse", "--verify", "--quiet", ref, check=False)
    return r.stdout.strip() or None if r.returncode == 0 else None


def current_branch(cwd) -> str | None:
    r = git(cwd, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
    return r.stdout.strip() if r.returncode == 0 else None


def is_clean(cwd) -> bool:
    return git_out(cwd, "status", "--porcelain") == ""


def show_file(root, ref, path) -> str | None:
    r = git(root, "show", f"{ref}:{path}", check=False)
    return r.stdout if r.returncode == 0 else None


def list_branches(root, pattern) -> list[str]:
    out = git_out(root, "for-each-ref", "--format=%(refname:short)", f"refs/heads/{pattern}", check=False)
    return [l for l in out.splitlines() if l]


def worktrees(root) -> list[dict]:
    out = git_out(root, "worktree", "list", "--porcelain", check=False)
    res, cur = [], {}
    for line in out.splitlines() + [""]:
        if not line:
            if cur:
                res.append(cur)
            cur = {}
            continue
        k, _, v = line.partition(" ")
        cur[k] = v or True
    return res


def checked_out_at(root, branch) -> str | None:
    for w in worktrees(root):
        if w.get("branch") == f"refs/heads/{branch}":
            return w.get("worktree")
    return None


# --------------------------------------------------------------------------
# Identity
#
# Every commit, merge, revert and tag Trio makes carries the human's own git identity: user.name and
# user.email from their git config, exactly as a commit they made by hand. Trio never sets an author or
# committer, never writes user.* settings and never adds trailers (Co-Authored-By, Signed-off-by, ...).
# Trio tells its own commits apart from the human's by where they are (see note_trio_commit), not by name.
# --------------------------------------------------------------------------
IDENTITY_ENV = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL")  # identity-guard


def git_identity(root) -> tuple[str, str]:
    """(user.name, user.email) as git config resolves them for this repository."""
    def get(key):
        r = git(root, "config", "--get", key, check=False)
        return r.stdout.strip() if r.returncode == 0 else ""
    return get("user.name"), get("user.email")


def identity_problem(root) -> str | None:
    """None when the human's git identity is set; otherwise what to tell them. Trio never sets it itself."""
    name, mail = git_identity(root)
    missing = []
    if not name:
        missing.append("user.name is not set")
    if not mail:
        missing.append("user.email is not set")
    elif "@" not in mail:
        missing.append(f"user.email '{mail}' is not an email address")
    if not missing:
        return None
    return ("STOP: Trio commits with your own git identity and never invents one, but " + "; ".join(missing) + ".\n"
            "Set it once in PowerShell (use the name and email of your GitHub account), then run the command again:\n"
            '  git config --global user.name "Your Name"\n'
            '  git config --global user.email "you@example.com"')


def require_identity(root):
    """Stop (exit code 5) before Trio makes a commit if the human's git identity is missing."""
    problem = identity_problem(root)
    if problem:
        print(problem, file=sys.stderr)
        raise SystemExit(5)


def trio_commit_log(root) -> Path:
    return runtime_dir(root) / "trio-commits.txt"


def note_trio_commit(root, sha: str):
    """Remember a commit Trio made directly on the dev or release branch (a merge or a revert), so the
    digest does not list it as a human commit. Local only: nothing is written into the commit itself."""
    if sha:
        with open(trio_commit_log(root), "a", encoding="utf-8") as f:
            f.write(sha + "\n")


def trio_commits(root) -> set[str]:
    p = trio_commit_log(root)
    return set(p.read_text("utf-8").split()) if p.is_file() else set()


TRAILER_WORDS = re.compile(r"(?im)^\s*(co-authored-by|signed-off-by|claude-session|generated-by)\s*:"  # identity-guard
                           r"|generated with \[?claude|noreply@anthropic\.com")  # identity-guard


def message_problem(root, message: str) -> str | None:
    """Commit messages carry no trailers and no attribution lines."""
    if TRAILER_WORDS.search(message or ""):
        return "it carries an attribution line (a co-author, sign-off or 'generated with' line)"
    r = git(root, "interpret-trailers", "--parse", check=False, input=message or "")
    if r.returncode == 0 and r.stdout.strip():
        return f"it ends in commit trailers ({r.stdout.strip().splitlines()[0]})"
    return None


def git_config_env(cfg, extra: dict | None = None) -> dict:
    pairs = {"core.longpaths": "true", "core.autocrlf": str(cfg["git"].get("autocrlf", "false")).lower()}
    if extra:
        pairs.update(extra)
    env = {"GIT_CONFIG_COUNT": str(len(pairs))}
    for i, (k, v) in enumerate(pairs.items()):
        env[f"GIT_CONFIG_KEY_{i}"] = k
        env[f"GIT_CONFIG_VALUE_{i}"] = v
    return env


# --------------------------------------------------------------------------
# Branches
#
# Branch names describe the change, like any developer's branch: `feat/login-form`, `fix/login-redirect`.
# Trio keeps its own bookkeeping (which prompt a branch belongs to, which role owns it) in the repository's
# git config, next to the branch (`branch.<name>.trio-task`, `branch.<name>.trio-role`), so names carry no
# prompt numbers or role words. `git branch -D` and `git branch -m` drop or move that config with the branch.
#   prompt branch: trio-task=NNNN, no trio-role
#   role branch:   trio-task=NNNN, trio-role=<role>   (Architect's records branch has trio-role=architect)
#   idle records:  trio-task=0000, trio-role=architect (Architect's records between prompts)
# --------------------------------------------------------------------------
TASK_KEY, ROLE_KEY = "trio-task", "trio-role"
IDLE_TASK = "0000"
IDLE_RECORDS = "docs/planning-notes"  # preferred name of the idle records branch (unique_branch may add -2)
BRANCH_TYPES = ("feat", "fix", "refactor", "perf", "docs", "test", "chore", "build", "ci", "style")
_VERB_TYPE = {"fix": "fix", "fixes": "fix", "repair": "fix", "resolve": "fix", "correct": "fix", "patch": "fix",
              "refactor": "refactor", "restructure": "refactor", "simplify": "refactor", "rename": "refactor",
              "reorganize": "refactor", "extract": "refactor", "move": "refactor", "clean": "refactor",
              "document": "docs", "docs": "docs", "test": "test", "tests": "test", "cover": "test",
              "optimize": "perf", "optimise": "perf", "speed": "perf",
              "bump": "chore", "upgrade": "chore", "remove": "chore", "delete": "chore"}
_LEAD_VERBS = set(_VERB_TYPE) | {"add", "adds", "implement", "create", "introduce", "support", "build", "make",
                                 "enable", "allow", "show", "let", "update", "improve", "handle", "write"}
_STOP = {"a", "an", "the"}
_LEGACY_PROMPT = re.compile(r"^prompt/(\d{4})-")             # names used up to 4.3
_LEGACY_WORK = re.compile(r"^work/(\d{4})/([a-z-]+)/")


def slugify(text: str, limit: int = 40) -> str:
    words = [w for w in re.split(r"[^a-z0-9]+", str(text).lower()) if w]
    out = ""
    for w in words:
        nxt = f"{out}-{w}" if out else w
        if len(nxt) > limit:
            break
        out = nxt
    return out or (words[0][:limit] if words else "")


def branch_type(title: str) -> str:
    first = (re.findall(r"[a-z]+", str(title).lower()) or [""])[0]
    return _VERB_TYPE.get(first, "feat")


def branch_name(title: str, kind: str | None = None) -> str:
    """`Add login form validation` -> `feat/login-form-validation`; `Fix login redirect` -> `fix/login-redirect`."""
    kind = kind if kind in BRANCH_TYPES else branch_type(title)
    words = [w for w in re.split(r"[^a-z0-9]+", str(title).lower()) if w and w not in _STOP]
    if len(words) > 1 and words[0] in _LEAD_VERBS:
        words = words[1:]
    return f"{kind}/{slugify(' '.join(words)) or 'change'}"


def valid_branch_name(root, name: str) -> bool:
    return bool(name) and git(root, "check-ref-format", "--branch", name, check=False).returncode == 0


def all_heads(root) -> list[str]:
    out = git_out(root, "for-each-ref", "--format=%(refname:short)", "refs/heads/", check=False)
    return [l for l in out.splitlines() if l]


def unique_branch(root, name: str, cfg=None) -> str:
    """`name`, or `name-2`, `name-3`, ... : the first that clashes with no local branch, no branch on the configured
    remote and no folder/file conflict (`feat/x` blocks `feat/x/y` and the reverse). Case-insensitive, as on Windows."""
    taken = {h.lower() for h in all_heads(root)}
    remote = remote_of(cfg) if cfg else None
    if remote:
        out = git_out(root, "for-each-ref", "--format=%(refname:short)", f"refs/remotes/{remote}/", check=False)
        taken |= {l.split("/", 1)[1].lower() for l in out.splitlines() if "/" in l}

    def free(n: str) -> bool:
        n = n.lower()
        parts = n.split("/")
        return (n not in taken and not any("/".join(parts[:i]) in taken for i in range(1, len(parts)))
                and not any(t.startswith(n + "/") for t in taken))

    if free(name):
        return name
    parts = name.split("/")
    if any("/".join(parts[:i]).lower() in taken for i in range(1, len(parts))):
        name = "-".join(parts)  # a branch named like one of its folders (`fix` vs `fix/x`): no suffix can help
        if free(name):
            return name
    i = 2
    while not free(f"{name}-{i}"):
        i += 1
    return f"{name}-{i}"


def mark_branch(root, branch: str, task: str, role: str | None = None):
    git(root, "config", f"branch.{branch}.{TASK_KEY}", str(task))
    if role:
        git(root, "config", f"branch.{branch}.{ROLE_KEY}", role)
    else:
        git(root, "config", "--unset", f"branch.{branch}.{ROLE_KEY}", check=False)


def branch_meta(root) -> dict[str, dict]:
    """{branch: {"task": NNNN, "role": role-or-None}} for every existing branch Trio made.
    Branches named the pre-4.4 way (prompt/NNNN-*, work/NNNN/<role>/*) are adopted on first sight."""
    heads = all_heads(root)
    out = git_out(root, "config", "--get-regexp", r"^branch\..*\.trio-(task|role)$", check=False)
    meta: dict[str, dict] = {}
    for line in out.splitlines():
        key, _, val = line.partition(" ")
        name, _, var = key[len("branch."):].rpartition(".")
        meta.setdefault(name, {})["task" if var == TASK_KEY else "role"] = val.strip()
    for h in heads:
        if h in meta:
            continue
        m, w = _LEGACY_PROMPT.match(h), _LEGACY_WORK.match(h)
        if m:
            mark_branch(root, h, m.group(1))
            meta[h] = {"task": m.group(1)}
        elif w and w.group(2) in ROLES:
            mark_branch(root, h, w.group(1), w.group(2))
            meta[h] = {"task": w.group(1), "role": w.group(2)}
    hs = set(heads)
    return {b: {"task": m.get("task"), "role": m.get("role")} for b, m in meta.items() if b in hs and m.get("task")}


def open_prompt_branches(root, cfg=None) -> list[str]:
    return sorted(b for b, m in branch_meta(root).items() if not m["role"] and m["task"] != IDLE_TASK)


def open_prompt(root, cfg=None) -> str | None:
    b = open_prompt_branches(root, cfg)
    return b[0] if b else None


def prompt_number(root, branch: str) -> str:
    return (branch_meta(root).get(branch) or {}).get("task") or ""


def work_branches(root, cfg=None, number=None, role=None) -> list[str]:
    """Role branches (Architect's records branches included), optionally of one prompt and/or one role."""
    return sorted(b for b, m in branch_meta(root).items()
                  if m["role"] and (number is None or m["task"] == str(number)) and (role is None or m["role"] == role))


def branch_role(root, branch: str | None) -> str | None:
    return (branch_meta(root).get(branch or "") or {}).get("role")


def idle_records(root) -> str | None:
    b = work_branches(root, None, IDLE_TASK, "architect")
    return b[0] if b else None


def switch_marked(wt, root, name: str, start: str, task: str, role: str, env=None) -> str:
    """Point `name` at `start` in worktree `wt` (create or reset) and record whose branch it is."""
    git(wt, "switch", "-C", name, start, env=env)
    mark_branch(root, name, task, role)
    return name


def switch_idle_records(wt, root, start: str, env=None) -> str:
    """Put Architect's worktree on its idle records branch, reset to `start`."""
    name = idle_records(root) or unique_branch(root, IDLE_RECORDS)
    return switch_marked(wt, root, name, start, IDLE_TASK, "architect", env)


# --------------------------------------------------------------------------
# misc
# --------------------------------------------------------------------------
def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text("utf-8"))
    except Exception:
        return default


def write_text(path, text: str):
    """Write UTF-8 with LF line endings on every platform (stable diffs and patch-ids)."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def write_json(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), "utf-8")
    os.replace(tmp, path)


def read_hook_input() -> dict:
    try:
        data = sys.stdin.buffer.read().decode("utf-8", "replace")
        return json.loads(data) if data.strip() else {}
    except Exception:
        return {}


def block(reason: str):
    """Exit code 2: Claude Code blocks the tool call / stop and shows stderr to the model."""
    sys.stderr.write("Trio guard: " + reason.strip() + "\n")
    sys.exit(2)


class FileLock:
    def __init__(self, path, timeout=600):
        self.path = Path(path)
        self.timeout = timeout

    def __enter__(self):
        start = time.time()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        while True:
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, f"{os.getpid()} {now_iso()}".encode())
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > 3600:
                        self.path.unlink()
                        continue
                except FileNotFoundError:
                    continue
                if time.time() - start > self.timeout:
                    raise TimeoutError(f"lock {self.path} is held: {self.path.read_text(errors='replace')}")
                time.sleep(1)

    def __exit__(self, *a):
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


def retry(fn, attempts=5, delay=0.5):
    """Retry an operation that may fail on Windows file locks."""
    last = None
    for i in range(attempts):
        try:
            return fn()
        except (PermissionError, OSError, GitError) as e:  # noqa: PERF203
            last = e
            time.sleep(delay * (2 ** i))
    raise last
