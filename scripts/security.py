"""Project visibility and the public-project secret gate.

Every Trio project is either
  private: personal use only. No extra rules.
  public:  published on public GitHub. Nothing secret or personal may be committed: private keys, tokens,
           passwords, .env files, credential files, personal email addresses or home-folder paths.
The choice is `security.visibility` in .agents/trio.yaml (human-owned). /trio:init asks for it, and
/trio:start asks once in projects set up before Trio 4.8.0.

In a public project Trio scans before it commits or merges: the shell guard checks every `git commit` by a
role, and merge.py checks land, commit-records, close-prompt, release and open-pr. A finding blocks the step.
Only the human can allow a finding, in .agents/security/allowlist.txt (committed on dev):

    # <path glob> [<rule id>]    skip findings in matching files (all rules, or only that rule)
    docs/examples/**  generic-secret
    match: AKIAIOSFODNN7EXAMPLE   skip one exact matched value

Commands
    python security.py status                     visibility and the allowlist in use
    python security.py scan [--staged | --worktree | --range A..B | --tree]   exit 1 on findings
    python security.py gitignore [--write]        recommended .gitignore lines; --write commits the missing
                                                  ones on dev as the human (only after the human said yes)
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402

VISIBILITIES = ("private", "public")
ALLOWLIST = ".agents/security/allowlist.txt"

DESCRIBE = {
    "private": "private (personal use, no extra rules)",
    "public": "public (published on GitHub: no secrets or personal data in commits)",
}

# ------------------------------------------------------------------ rules
# (rule id, what it is, pattern). Patterns run on added lines only.
CONTENT_RULES = [
    ("private-key", "private key block",
     re.compile(r"-----BEGIN (?:RSA |DSA |EC |OPENSSH |PGP |ENCRYPTED |SSH2 )?PRIVATE KEY(?: BLOCK)?-----")),
    ("aws-key", "AWS access key id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", "GitHub token",
     re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{50,}")),
    ("gitlab-token", "GitLab token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}")),
    ("slack-token", "Slack token", re.compile(r"\bxox[abprse]-[A-Za-z0-9-]{10,}")),
    ("stripe-key", "Stripe live key", re.compile(r"\b[sr]k_live_[A-Za-z0-9]{20,}")),
    ("google-api-key", "Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("ai-api-key", "AI provider API key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{32,}")),
    ("npm-token", "npm token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b")),
    ("jwt", "JSON Web Token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("url-password", "password inside a URL",
     re.compile(r"\b[a-z][a-z0-9+.-]{1,20}://[^/\s:@'\"<>]{1,64}:([^/\s:@'\"<>]{3,128})@[^\s'\"<>]")),
    ("generic-secret", "hard-coded password, secret or token",
     re.compile(r"(?i)\b[\w.-]*(?:password|passwd|pwd|secret|api[_-]?key|apikey|access[_-]?key|auth[_-]?token|"
                r"access[_-]?token|token|client[_-]?secret|private[_-]?key|(?:secret|signing|encryption)[_-]?key)[\"']?\s*(?::=|=>|[:=])\s*"
                r"[\"']([^\"'\s]{8,})[\"']")),
    ("personal-email", "personal email address",
     re.compile(r"(?<![\w.+:/%-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("home-path", "path in a personal home folder",
     re.compile(r"(?i)(?:\b[a-z]:[\\/]+users[\\/]+|(?<![\w.])/users/|(?<![\w.])/home/)([^\\/\s\"'<>$%{}()]+)")),
]

# values that are clearly placeholders, never real secrets
PLACEHOLDER = re.compile(r"(?i)^(?:x+|\*+|\.+|<[^>]*>|\$\{?[\w.:-]+\}?|%[\w]+%|\{\{.*\}\}|changeme|change[_-]?me|"
                         r"password|secret|your[_-]?\w*|example\w*|dummy\w*|placeholder\w*|test\w*|sample\w*|"
                         r"fake\w*|redacted|null|none|undefined|todo|tbd)$")
CODE_REF = re.compile(r"(?i)process\.env|os\.environ|getenv|env\(|settings\.|config\.|import\.meta\.env|\$env:")
SAFE_MAIL_DOMAINS = re.compile(r"(?i)(^|\.)(example\.(com|org|net)|example|test|invalid|localhost|local|"
                               r"users\.noreply\.github\.com)$")
SAFE_MAIL_USERS = re.compile(r"(?i)^(noreply|no-reply|donotreply|do-not-reply|user|you|your[._-]?\w*|name|"
                             r"someone|email|me|test|admin|info|support|security|hello|contact|git)$")
SAFE_HOME_USERS = re.compile(r"(?i)^(user|username|users|you|yourname|your[_-]?\w*|me|name|someone|runner|"
                             r"public|default|all users|shared|example|<.*>|\*|\.\.\.|node|app|ubuntu|vscode|"
                             r"codespace|circleci|travis|jenkins|appveyor|vsts|build|ci)$")

# files that must never be committed (by name)
SECRET_FILES = [
    ("env-file", "environment file with real values",
     re.compile(r"(?i)(^|/)\.env(\.[^/]+)?$"), re.compile(r"(?i)\.(example|sample|template|dist|defaults?)$")),
    ("ssh-key", "SSH private key", re.compile(r"(^|/)id_(rsa|dsa|ecdsa|ed25519)(_[^/.]+)?$"), None),
    ("key-file", "key or certificate store",
     re.compile(r"(?i)\.(pem|key|p12|pfx|jks|keystore|kdbx|ppk|gpg|asc)$"), re.compile(r"(?i)(public|\.pub\.)")),
    ("credential-file", "credentials file",
     re.compile(r"(?i)(^|/)(credentials(\.json)?|client_secret[^/]*\.json|service[-_]?account[^/]*\.json|\.netrc|"
                r"_netrc|\.pypirc|\.htpasswd|\.git-credentials|\.npmrc|\.dockercfg|secrets?\.(json|ya?ml|toml))$"),
     None),
    ("terraform-state", "Terraform state (holds secrets)", re.compile(r"(?i)\.tfstate(\.backup)?$"), None),
]

# recommended root .gitignore lines for a public repository, each with a path it must ignore
GITIGNORE = [
    (".env", ".env"),
    (".env.*", ".env.local"),
    ("!.env.example", None),
    ("*.pem", "x.pem"),
    ("*.key", "x.key"),
    ("*.p12", "x.p12"),
    ("*.pfx", "x.pfx"),
    ("id_rsa*", "id_rsa"),
    ("id_ed25519*", "id_ed25519"),
    ("id_ecdsa*", "id_ecdsa"),
    ("credentials.json", "credentials.json"),
    ("*.tfstate*", "x.tfstate"),
    (".netrc", ".netrc"),
]


# ------------------------------------------------------------------ settings
def visibility(cfg) -> str | None:
    v = ((cfg or {}).get("security") or {}).get("visibility")
    return v if v in VISIBILITIES else None


def is_public(cfg) -> bool:
    return visibility(cfg) == "public"


def set_visibility_text(cfg_text: str, value: str) -> str:
    """Set security.visibility in trio.yaml text, keeping the rest of the file (and its comments) as it is."""
    if value not in VISIBILITIES:
        raise ValueError(f"visibility must be one of {', '.join(VISIBILITIES)}")
    lines = cfg_text.splitlines()
    for i, line in enumerate(lines):
        if re.match(r"^security:\s*(#.*)?$", line):
            for j in range(i + 1, len(lines)):
                if lines[j] and not lines[j].startswith((" ", "\t", "#")):
                    break
                m = re.match(r"^(\s+visibility:\s*)\S+(.*)$", lines[j])
                if m:
                    lines[j] = f"{m.group(1)}{value}"
                    return "\n".join(lines) + "\n"
            lines.insert(i + 1, f"  visibility: {value}")
            return "\n".join(lines) + "\n"
    block = (COMMENT + f"security:\n  visibility: {value}\n")
    return cfg_text.rstrip("\n") + "\n\n" + block


COMMENT = ("# private: personal use, no extra rules. public: published on public GitHub; Trio refuses commits and\n"
           "# merges that add secrets or personal data. Allow a finding in .agents/security/allowlist.txt.\n")


# ------------------------------------------------------------------ allowlist
class Allow:
    def __init__(self, text: str = ""):
        self.globs: list[tuple[str, str | None]] = []
        self.matches: set[str] = set()
        for raw in (text or "").splitlines():
            line = raw.split(" #", 1)[0].strip()
            if not line or line.startswith("#"):
                continue
            if line.lower().startswith("match:"):
                self.matches.add(line[6:].strip())
                continue
            parts = line.split()
            self.globs.append((parts[0], parts[1] if len(parts) > 1 else None))

    def allows(self, path: str, rule: str, value: str) -> bool:
        if value and value in self.matches:
            return True
        return any(T.glob_match(path, g) and (r is None or r == rule) for g, r in self.globs)


def load_allow(root, cfg=None) -> Allow:
    """The human's allowlist as committed on dev (roles cannot change it); the root file when dev has none."""
    dev = ((cfg or {}).get("git") or {}).get("dev_branch") or "dev"
    text = T.show_file(root, dev, ALLOWLIST)
    if text is None:
        f = Path(root) / ALLOWLIST
        text = f.read_text("utf-8", errors="replace") if f.is_file() else ""
    return Allow(text)


# ------------------------------------------------------------------ scanning
def _redact(v: str) -> str:
    v = v.strip()
    return v if len(v) <= 8 else v[:4] + "..." + f"({len(v)} chars)"


def _skip_value(rule: str, m: re.Match, line: str) -> bool:
    val = m.group(m.lastindex or 0) if m.lastindex else m.group(0)
    if rule in ("generic-secret", "url-password"):
        if PLACEHOLDER.match(val) or CODE_REF.search(val) or val.startswith(("$", "%", "{", "<")):
            return True
        if rule == "generic-secret" and re.fullmatch(r"[a-z]+(\.[a-z]+)+", val):  # a dotted name, not a value
            return True
    if rule == "personal-email":
        user, _, domain = m.group(0).rpartition("@")
        if SAFE_MAIL_DOMAINS.search(domain) or SAFE_MAIL_USERS.match(user):
            return True
        if re.search(r"(?i)\.(png|jpe?g|gif|svg|webp|css|js)$", domain):  # retina names like logo@2x.png
            return True
    if rule == "home-path" and SAFE_HOME_USERS.match(val):
        return True
    return False


def scan_line(path: str, lineno: int, line: str, allow: Allow) -> list[dict]:
    out = []
    if len(line) > 4000:
        line = line[:4000]
    for rule, what, rx in CONTENT_RULES:
        for m in rx.finditer(line):
            if _skip_value(rule, m, line):
                continue
            val = m.group(m.lastindex) if m.lastindex else m.group(0)
            if allow.allows(path, rule, val) or allow.allows(path, rule, m.group(0)):
                continue
            out.append({"path": path, "line": lineno, "rule": rule, "what": what, "value": _redact(m.group(0))})
            break
    return out


def scan_name(path: str, allow: Allow) -> list[dict]:
    p = path.replace("\\", "/")
    for rule, what, rx, unless in SECRET_FILES:
        if rx.search(p) and not (unless and unless.search(p)):
            if p.endswith(".pub") or allow.allows(p, rule, ""):
                return []
            return [{"path": p, "line": 0, "rule": rule, "what": what, "value": ""}]
    return []


def _parse_patch(text: str, allow: Allow, commit: str | None = None) -> list[dict]:
    """Findings in a unified diff (`git diff -U0` / `git log -p -U0` output): new file names and added lines."""
    out, path, lineno, sha = [], None, 0, commit
    for line in text.splitlines():
        if line.startswith("\x00commit "):
            sha = line.split()[1]
            continue
        if line.startswith("diff --git "):
            path = None
            continue
        if line.startswith("+++ "):
            tgt = line[4:].strip()
            if tgt.startswith('"') and tgt.endswith('"'):
                tgt = tgt[1:-1]
            path = None if tgt == "/dev/null" else tgt[2:] if tgt.startswith("b/") else tgt
            if path:
                out += [dict(f, commit=sha) for f in scan_name(path, allow)]
            continue
        if line.startswith("Binary files ") and " and b/" in line:
            path = line.rsplit(" and b/", 1)[1].rsplit(" differ", 1)[0]
            out += [dict(f, commit=sha) for f in scan_name(path, allow)]
            continue
        if line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            lineno = int(m.group(1)) if m else 0
            continue
        if path and line.startswith("+"):
            out += [dict(f, commit=sha) for f in scan_line(path, lineno, line[1:], allow)]
            lineno += 1
    return _dedupe(out)


def _dedupe(findings: list[dict]) -> list[dict]:
    seen, res = set(), []
    for f in findings:
        k = (f["path"], f["line"], f["rule"], f.get("commit"))
        if k not in seen:
            seen.add(k)
            res.append(f)
    return res


DIFF_OPTS = ("--no-color", "--no-ext-diff", "--no-textconv", "-U0", "--no-renames")


def scan_range(cwd, base: str, head: str = "HEAD", allow: Allow | None = None) -> list[dict]:
    """Every commit in base..head, one by one: a secret added and removed again is still in the history."""
    allow = allow or Allow()
    r = T.git(cwd, "-c", "core.quotepath=off", "log", "--no-merges", "-p", *DIFF_OPTS, "--format=%x00commit %H", f"{base}..{head}", check=False)
    return _parse_patch(r.stdout, allow) if r.returncode == 0 else []


def scan_staged(cwd, allow: Allow | None = None) -> list[dict]:
    r = T.git(cwd, "-c", "core.quotepath=off", "diff", "--cached", *DIFF_OPTS, check=False)
    return _parse_patch(r.stdout, allow or Allow())


def scan_worktree(cwd, allow: Allow | None = None) -> list[dict]:
    """What a commit from this checkout could include: staged and unstaged changes to tracked files, and
    untracked files that are not ignored."""
    allow = allow or Allow()
    has_head = T.git(cwd, "rev-parse", "--verify", "-q", "HEAD", check=False).returncode == 0
    r = T.git(cwd, "-c", "core.quotepath=off", "diff", "HEAD" if has_head else "--cached", *DIFF_OPTS, check=False)
    out = _parse_patch(r.stdout, allow)
    untracked = T.git_out(cwd, "ls-files", "--others", "--exclude-standard", "-z", check=False)
    for rel in [p for p in untracked.split("\0") if p]:
        out += scan_file(Path(cwd), rel, allow)
    return _dedupe(out)


def scan_file(base: Path, rel: str, allow: Allow) -> list[dict]:
    rel = rel.replace("\\", "/")
    if rel.startswith(".agents/runtime/") or rel.startswith(".agents/wt/"):
        return []
    out = scan_name(rel, allow)
    f = base / rel
    try:
        if not f.is_file() or f.stat().st_size > 2_000_000:
            return out
        data = f.read_bytes()
    except OSError:
        return out
    if b"\0" in data[:8000]:
        return out
    for n, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
        out += scan_line(rel, n, line, allow)
    return out


def scan_tree(cwd, allow: Allow | None = None) -> list[dict]:
    """Every tracked file as it is now (used once, when a project becomes public)."""
    allow = allow or Allow()
    files = T.git_out(cwd, "ls-files", "-z", check=False)
    out = []
    for rel in [p for p in files.split("\0") if p]:
        out += scan_file(Path(cwd), rel, allow)
    return _dedupe(out)


def report(findings: list[dict], limit: int = 25) -> str:
    lines = []
    for f in findings[:limit]:
        where = f["path"] + (f":{f['line']}" if f.get("line") else "")
        if f.get("commit"):
            where += f" (commit {f['commit'][:8]})"
        lines.append(f"  - {where}: {f['what']} [{f['rule']}]" + (f" {f['value']}" if f.get("value") else ""))
    if len(findings) > limit:
        lines.append(f"  - ... and {len(findings) - limit} more")
    return "\n".join(lines)


def refusal(findings: list[dict], step: str) -> str:
    return (f"PUBLIC PROJECT: {step} is refused because it would publish secrets or personal data:\n"
            + report(findings) + "\n"
            "Remove them (move real values to an ignored .env file and commit a .env.example with placeholders), "
            "then rewrite your own branch so no commit keeps them. If a finding is a false positive, ask the human: "
            f"only they can allow it, in {ALLOWLIST} on dev. A real secret that was already pushed must be rotated.")


def gate_range(root, cfg, cwd, base, head, step):
    """Raise ValueError with the refusal text when a public project's commits base..head add secrets."""
    if not is_public(cfg):
        return
    found = scan_range(cwd, base, head, load_allow(root, cfg))
    if found:
        raise ValueError(refusal(found, step))


# ------------------------------------------------------------------ .gitignore
def missing_gitignore(root) -> list[str]:
    """Recommended lines whose sample path the repository does not ignore yet (at the root checkout)."""
    missing = []
    for line, probe in GITIGNORE:
        if probe is None:
            continue
        r = T.git(root, "check-ignore", "-q", "--no-index", probe, check=False)
        if r.returncode != 0:
            missing.append(line)
    if ".env.*" in missing or ".env" in missing:
        missing.append("!.env.example")
    return missing


def write_gitignore(root, cfg) -> list[str]:
    """Append the missing lines to the root .gitignore and commit it on dev as the human."""
    T.require_identity(root)
    dev = cfg["git"]["dev_branch"]
    loc = T.checked_out_at(root, dev)
    import merge as M
    tmp = None
    if loc:
        work = Path(loc)
        if T.git_out(work, "status", "--porcelain", "--", ".gitignore"):
            raise ValueError(".gitignore has uncommitted changes. Commit or discard them, then run this again.")
    else:
        tmp = work = M.temp_worktree(root, dev)
    try:
        missing = missing_gitignore(work)
        if not missing:
            return []
        f = work / ".gitignore"
        old = f.read_text("utf-8") if f.is_file() else ""
        add = ("\n" if old and not old.endswith("\n") else "") + ("\n" if old.strip() else "") + \
            "# Secrets and credentials (public repository)\n" + "\n".join(missing) + "\n"
        T.write_text(f, old + add)
        T.git(work, "add", ".gitignore")
        T.git(work, "commit", "-m", "Ignore secret and credential files", "--", ".gitignore")
        if tmp:
            new = T.git_out(tmp, "rev-parse", "HEAD")
            T.git(root, "update-ref", f"refs/heads/{dev}", new, T.rev(root, dev))
        return missing
    finally:
        if tmp:
            M.drop_worktree(root, tmp)


# ------------------------------------------------------------------ CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("status")
    p = sp.add_parser("scan")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--staged", action="store_true")
    g.add_argument("--worktree", action="store_true")
    g.add_argument("--range")
    g.add_argument("--tree", action="store_true")
    p.add_argument("--cwd", default=".")
    p = sp.add_parser("gitignore")
    p.add_argument("--write", action="store_true")
    a = ap.parse_args(argv)
    root = T.find_project_root()
    if not root:
        print("not inside a Trio project (no .agents/trio.yaml found)", file=sys.stderr)
        return 1
    cfg = T.load_config(root)
    vis = visibility(cfg)
    if a.cmd == "status":
        print(f"visibility: {DESCRIBE.get(vis, 'NOT SET (run /trio:start to choose private or public)')}")
        if vis == "public":
            allow = load_allow(root, cfg)
            print(f"allowlist: {len(allow.globs)} path rule(s), {len(allow.matches)} exact value(s) in {ALLOWLIST}")
            miss = missing_gitignore(root)
            print("gitignore: " + ("all recommended lines present" if not miss else "missing " + ", ".join(miss)))
        return 0
    if a.cmd == "gitignore":
        miss = missing_gitignore(root)
        if not a.write:
            print("\n".join(miss) if miss else "nothing missing")
            return 0
        try:
            added = write_gitignore(root, cfg)
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 1
        print(("added to .gitignore on " + cfg["git"]["dev_branch"] + ": " + ", ".join(added)) if added
              else "nothing missing")
        return 0
    allow = load_allow(root, cfg)
    cwd = Path(a.cwd)
    if a.range:
        base, _, head = a.range.partition("..")
        found = scan_range(cwd, base, head or "HEAD", allow)
    elif a.tree:
        found = scan_tree(cwd, allow)
    elif a.worktree:
        found = scan_worktree(cwd, allow)
    else:
        found = scan_staged(cwd, allow)
    if not found:
        print("no secrets or personal data found")
        return 0
    print(f"{len(found)} finding(s):\n" + report(found, limit=100))
    return 1


if __name__ == "__main__":
    sys.exit(main())
