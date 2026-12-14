"""Tests for the Trio plugin scripts. Run: python -m unittest discover -s tests -v"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
os.environ["CLAUDE_PLUGIN_ROOT"] = str(ROOT)
# the tests never see the machine's global git config: each test repository sets its own identity
_GLOBAL_GITCONFIG = Path(tempfile.mkdtemp(prefix="trio-gitcfg-")) / "gitconfig"
_GLOBAL_GITCONFIG.write_text("")
os.environ["GIT_CONFIG_GLOBAL"] = str(_GLOBAL_GITCONFIG)

import trio_lib as T  # noqa: E402
import trio_role  # noqa: E402
import enforce_ownership  # noqa: E402
import guard_shell  # noqa: E402
import guard_tools  # noqa: E402
import config as C  # noqa: E402
import merge as M  # noqa: E402
import records as R  # noqa: E402
import dispatch  # noqa: E402
import build_digests as D  # noqa: E402
import security as S  # noqa: E402

SCRIPTS = ROOT / "scripts"
PY = sys.executable


def run(args, cwd, env=None, inp=None):
    e = dict(os.environ)
    e.pop("TRIO_ROLE", None)
    if env:
        e.update(env)
    return subprocess.run(args, cwd=str(cwd), env=e, capture_output=True, text=True, input=inp,
                          encoding="utf-8", errors="replace")


def git(cwd, *a, env=None):
    # inside Trio checkouts: the per-process settings the dispatcher gives every role;
    # in the human's checkout: the human's own settings (the test repo uses core.autocrlf=true)
    base = {}
    if "/.agents/" in str(cwd).replace("\\", "/") + "/":
        base = {"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "core.autocrlf", "GIT_CONFIG_VALUE_0": "false",
                "GIT_CONFIG_KEY_1": "core.longpaths", "GIT_CONFIG_VALUE_1": "true"}
    r = run(["git", *a], cwd, {**base, **(env or {})})
    if r.returncode != 0:
        raise AssertionError(f"git {a}: {r.stderr}")
    return r.stdout.strip()


IDENTITY_OVERRIDES = [
    'git commit --author="Bot <bot@example.com>" -m x',
    "GIT_AUTHOR_NAME=bot git commit -m x",
    "$env:GIT_COMMITTER_EMAIL='bot@example.com'; git commit -m x",
    "git -c user.name=bot commit -m x",
    "git -c user.email=bot@example.com merge dev",
    "git commit -s -m x",
    "git commit --signoff -m x",
    "git commit --trailer 'Reviewed-by: x' -m x",
    'git commit -m "Add x" -m "Co-Authored-By: Claude <noreply@example.com>"',
    'git commit -m "Add x" -m "Generated with [Claude Code](https://claude.com/claude-code)"',
    "git config user.email bot@example.com",
]


class IdentityTests(unittest.TestCase):
    """Trio commits only as the human's own git identity and never writes one."""

    # Forms that would put an identity other than the human's on a commit, or add a trailer to it. They match a use
    # (an option with its value, a variable being set, a trailer with its value), not the docs that forbid them.
    FORBIDDEN = [
        r"--author(=|\s+[\"'\w<])|[\"']--author[\"']\s*,",                       # git commit --author=...
        r"\bGIT_(AUTHOR|COMMITTER)_(NAME|EMAIL)\b[\"']?\]?\s*[=:]",               # env var set, or a dict key
        r"(?<![\w-])-c\s*[\"']?(user|author|committer)\.(name|email)\s*=|[\"']user\.(name|email)=",
        r"[\"']config[\"'],\s*(?:[\"']--(?:global|local)[\"'],\s*)?[\"']user\.(name|email)[\"'],\s*[\"'][^\"']",
        r"(?i)\bgit\s+config\s+(--(global|local|system)\s+)?user\.(name|email)\s+[^\s\"'][^\n]*$",
        r"trio-(architect|backend|frontend|architect-ops)\b", r"@trio\.local", r"(?i)noreply@", r"\[bot\]",
        r"(?i)(co-authored-by|signed-off-by|claude-session)\s*:\s*\S", r"(?i)generated with \[?claude",
        r"--signoff\b", r"--trailer\b", r"includeCoAuthoredBy\"?\s*:\s*true",
    ]
    SCANNED = ["scripts", "hooks", "agents", "skills", "templates", "schemas", "README.md", ".claude-plugin"]

    def test_plugin_has_no_identity_overrides_or_trailers(self):
        import re
        pats = [re.compile(p, re.M) for p in self.FORBIDDEN]
        hits = []
        for entry in self.SCANNED:
            base = ROOT / entry
            files = [base] if base.is_file() else [f for f in base.rglob("*") if f.is_file()]
            for f in files:
                if f.suffix in (".pyc",) or "__pycache__" in f.parts:
                    continue
                for n, line in enumerate(f.read_text("utf-8", errors="replace").splitlines(), 1):
                    if "identity-guard" in line:  # the detectors themselves
                        continue
                    for p in pats:
                        if p.search(line):
                            hits.append(f"{f.relative_to(ROOT)}:{n}: {line.strip()[:100]}")
        self.assertEqual(hits, [], "identity overrides or trailers in the plugin:\n" + "\n".join(hits))

    def test_worker_launch_turns_attribution_off(self):
        cfg = json.loads(dispatch.WORKER_SETTINGS)
        self.assertIs(cfg["includeCoAuthoredBy"], False)
        self.assertEqual(cfg["attribution"], {"commit": "", "pr": ""})
        env = dispatch.worker_env({"PATH": "x", "GIT_AUTHOR_NAME": "bot", "GIT_COMMITTER_EMAIL": "b@x", "EMAIL": "b@x"})
        self.assertEqual(env, {"PATH": "x"})

    def test_git_ignores_inherited_identity(self):
        d = Path(tempfile.mkdtemp())
        try:
            git(d, "init", "-q", "-b", "main")
            git(d, "config", "user.name", "Human")
            git(d, "config", "user.email", "human@example.com")
            old = {k: os.environ.get(k) for k in T.IDENTITY_ENV}
            os.environ.update({"GIT_AUTHOR_NAME": "bot", "GIT_COMMITTER_NAME": "bot", "EMAIL": "bot@example.com"})
            try:
                T.git(d, "commit", "--allow-empty", "-m", "x", env={"GIT_AUTHOR_EMAIL": "bot@example.com"})
            finally:
                for k, v in old.items():
                    os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
            self.assertEqual(git(d, "log", "-1", "--format=%an <%ae>|%cn <%ce>"),
                             "Human <human@example.com>|Human <human@example.com>")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_preflight_blocks_without_identity_and_passes_with_it(self):
        d = Path(tempfile.mkdtemp(prefix="trio-ident-"))
        try:
            git(d, "init", "-q", "-b", "main")
            git(d, "commit", "-q", "--allow-empty", "-m", "init", env={
                "GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "user.name", "GIT_CONFIG_VALUE_0": "Human",
                "GIT_CONFIG_KEY_1": "user.email", "GIT_CONFIG_VALUE_1": "human@example.com"})
            # nothing set: init stops before touching anything, with the PowerShell commands to run
            self.assertIn("user.name is not set", T.identity_problem(d))
            r = run([PY, str(SCRIPTS / "init_project.py"), "--remote", "none"], d)
            self.assertEqual(r.returncode, 5, r.stdout + r.stderr)
            self.assertIn('git config --global user.name "Your Name"', r.stderr)
            self.assertIn('git config --global user.email "you@example.com"', r.stderr)
            self.assertFalse(T.branch_exists(d, "dev"))
            self.assertFalse((d / ".agents").exists())
            self.assertNotEqual(run(["git", "config", "--local", "--get-regexp", "^user[.]"], d).returncode, 0)
            # a placeholder that is not an email address is refused too
            git(d, "config", "user.name", "Human")
            git(d, "config", "user.email", "your noreply")
            self.assertIn("is not an email address", T.identity_problem(d))
            with self.assertRaises(SystemExit) as cm, redirect_stderr(io.StringIO()):
                T.require_identity(d)
            self.assertEqual(cm.exception.code, 5)
            # set: init goes ahead, and Trio's commits carry exactly that identity
            git(d, "config", "user.email", "human@example.com")
            self.assertIsNone(T.identity_problem(d))
            T.require_identity(d)
            r = run([PY, str(SCRIPTS / "init_project.py"), "--remote", "none", "--visibility", "private"], d)
            self.assertNotEqual(r.returncode, 5, r.stdout + r.stderr)
            self.assertTrue(T.branch_exists(d, "dev"), r.stdout + r.stderr)
            self.assertEqual(git(d, "log", "-1", "--format=%an <%ae>|%cn <%ce>", "dev"),
                             "Human <human@example.com>|Human <human@example.com>")
            # start.py refuses too once the identity goes away (and Trio never writes it back)
            git(d, "config", "--unset", "user.email")
            r = run([PY, str(SCRIPTS / "start.py"), "--session-id", "s1"], d)
            self.assertEqual(r.returncode, 5, r.stdout + r.stderr)
            self.assertIn("user.email is not set", r.stdout)
            self.assertNotEqual(run(["git", "config", "user.email"], d).returncode, 0)
        finally:
            def onerr(f, p, e):
                os.chmod(p, 0o700)
                f(p)
            run(["git", "worktree", "prune"], d)
            shutil.rmtree(d, onerror=onerr)


class YamlTests(unittest.TestCase):
    def test_trio_yaml_roundtrip(self):
        cfg = C.default_config()
        text = C.render(cfg)
        back = T.yaml_load(text)
        self.assertEqual(back["git"]["dev_branch"], "dev")
        self.assertEqual(back["ownership"]["human"][0], ".agents/trio.yaml")
        self.assertIsNone(back["paths"]["api_client"])
        self.assertEqual(back["worktrees"]["names"]["architect-ops"], "ops")

    def test_spec_example(self):
        text = """
schema_version: 1              # comment
git:
  main_branch: main
  remote: none
worktrees:
  names: { architect: arch, backend: be }
ownership:
  human:          [".agents/trio.yaml", ".agents/security/**"]
  backend:        [".agents/backend/**", "server/**"]
commands:
  backend_test:  "npm --prefix server test"
"""
        d = T.yaml_load(text)
        self.assertEqual(d["worktrees"]["names"]["backend"], "be")
        self.assertEqual(d["ownership"]["backend"][1], "server/**")
        self.assertEqual(d["commands"]["backend_test"], "npm --prefix server test")

    def test_changes_list(self):
        text = """changes:
  - id: be-0042
    class: big
    branch: feat/orders
    status: active
    summary: "Add: orders"
  - id: be-0043
    class: medium
    status: merged
    summary: refactor
"""
        d = T.yaml_load(text)
        self.assertEqual(len(d["changes"]), 2)
        self.assertEqual(d["changes"][0]["summary"], "Add: orders")
        again = T.yaml_load(T.yaml_dump(d))
        self.assertEqual(again, d)

    def test_block_scalar(self):
        d = T.yaml_load("a: |\n  line1\n  line2\nb: 2\n")
        self.assertEqual(d["a"], "line1\nline2\n")
        self.assertEqual(d["b"], 2)


class OwnershipTests(unittest.TestCase):
    cfg = T.with_defaults(C.deep_merge(C.default_config(), {"ownership": {
        "backend": [".agents/backend/**", ".agents/contracts/**", "server/**"],
        "frontend": [".agents/frontend/**", "web/**"]}}))

    def test_first_match(self):
        self.assertEqual(T.owner_of(self.cfg, ".agents/trio.yaml"), "human")
        self.assertEqual(T.owner_of(self.cfg, ".agents/contracts/openapi.yaml"), "backend")
        self.assertEqual(T.owner_of(self.cfg, "Server/App.ts"), "backend")  # case-insensitive
        self.assertEqual(T.owner_of(self.cfg, "web/src/x.tsx"), "frontend")
        self.assertIsNone(T.owner_of(self.cfg, "README.md"))

    def test_config_check_rejects_human_steal(self):
        bad = C.deep_merge(C.default_config(), {"ownership": {"backend": [".agents/security/**"]}})
        self.assertTrue(C.check(T.with_defaults(bad)))


class FlowTests(unittest.TestCase):
    """End to end on a throwaway repository: init, prompt, worker landing, gates, close, release."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="trio-test-"))
        cls.root = cls.tmp / "proj"
        cls.root.mkdir()
        git(cls.root, "init", "-q", "-b", "main")
        git(cls.root, "config", "user.name", "Human")
        git(cls.root, "config", "user.email", "human@example.com")
        git(cls.root, "config", "core.autocrlf", "true")  # a typical Windows user
        (cls.root / "README.md").write_text("hello\n")
        git(cls.root, "add", ".")
        git(cls.root, "commit", "-q", "-m", "init")
        cfgj = cls.tmp / "cfg.json"
        cfgj.write_text(json.dumps({"ownership": {
            "backend": [".agents/backend/**", ".agents/contracts/**", "server/**"],
            "frontend": [".agents/frontend/**", "web/**"]},
            "commands": {"backend_test": PY + " -c \"print('ok')\""}}))
        r = run([PY, str(SCRIPTS / "init_project.py"), "--config-json", str(cfgj), "--switch-root",
                 "--visibility", "private"], cls.root)
        if r.returncode != 0:
            raise AssertionError(r.stdout + r.stderr)
        cls.cfg = T.load_config(cls.root)

    @classmethod
    def tearDownClass(cls):
        def onerr(f, p, e):
            os.chmod(p, 0o700)
            f(p)
        shutil.rmtree(cls.tmp, onerror=onerr)

    def m(self, *args, env=None, cwd=None):
        return run([PY, str(SCRIPTS / "merge.py"), *args], cwd or self.root, env)

    def test_flow(self):
        root, cfg = self.root, self.cfg
        # init results
        self.assertEqual(T.current_branch(root), "dev")
        self.assertIsNotNone(T.show_file(root, "dev", ".agents/trio.yaml"))
        self.assertIsNone(T.show_file(root, "main", ".agents/trio.yaml"))
        for r in T.ROLES:
            self.assertTrue((T.worktree_path(root, cfg, r) / ".git").exists(), r)
        self.assertEqual(git(root, "status", "--porcelain"), "")
        arch = T.worktree_path(root, cfg, "architect")
        self.assertEqual(T.current_branch(arch), T.IDLE_RECORDS)
        self.assertEqual(T.idle_records(root), T.IDLE_RECORDS)

        # Architect writes the prompt record and opens the prompt
        num = self.m("next-number").stdout.strip()
        self.assertEqual(num, "0001")
        rec = arch / ".agents/architect/prompts/0001-orders.md"
        rec.write_text("# Prompt 0001: Add orders API\nStatus: open\nBranch: feat/orders-api\n\n## Summary\n")
        r = self.m("commit-records", "-m", "Plan the orders API\n\nCo-Authored-By: Claude <x@y>")
        self.assertIn("message is refused", r.stderr)
        r = self.m("commit-records", "-m", "Plan the orders API")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.m("open-prompt", "0001", "Add orders API")
        self.assertEqual(r.returncode, 0, r.stderr)
        prompt = "feat/orders-api"
        self.assertTrue(T.branch_exists(root, prompt))
        self.assertEqual(T.open_prompt(root, cfg), prompt)
        self.assertEqual(T.prompt_number(root, prompt), "0001")
        self.assertEqual(T.current_branch(arch), "feat/orders-api-notes")
        self.assertEqual(T.branch_role(root, "feat/orders-api-notes"), "architect")
        self.assertIsNone(T.idle_records(root))
        self.assertFalse(T.branch_exists(root, T.IDLE_RECORDS))
        self.assertIn("Status: open", T.show_file(root, prompt, ".agents/architect/prompts/0001-orders.md"))
        # a second prompt cannot open
        self.assertNotEqual(self.m("open-prompt", "0002", "Add other thing").returncode, 0)

        # Backend works in its worktree on the branch dispatch.py sets up
        be = T.worktree_path(root, cfg, "backend")
        genv = T.git_config_env(cfg)
        wt, b1 = dispatch.prepare_branch(root, cfg, "backend", "orders list", prompt, "0001", genv)
        self.assertEqual((b1, T.current_branch(be)), ("feat/orders-list", "feat/orders-list"))
        self.assertEqual(T.work_branches(root, cfg, "0001", "backend"), ["feat/orders-list"])
        # dispatching the same title again reuses the branch
        self.assertEqual(dispatch.prepare_branch(root, cfg, "backend", "Orders list", prompt, "0001", genv)[1], b1)
        (be / "server").mkdir()
        (be / "server/orders.py").write_text("def orders():\n    return []\n")
        git(be, "add", ".")
        git(be, "commit", "-q", "-m", "Add orders list endpoint")
        wenv = {"TRIO_ROLE": "backend", "TRIO_WORKTREE": str(be), "TRIO_PROJECT_ROOT": str(root)}
        # no change entry -> refused
        r = self.m("land", env=wenv, cwd=be)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no change entry", r.stderr)
        # medium entry -> lands
        (be / ".agents/backend/changes.yaml").write_text(T.yaml_dump({"changes": [
            {"id": "be-0001", "class": "medium", "branch": b1, "status": "merged",
             "summary": "orders list", "why_safe": "new module, no callers"}]}))
        git(be, "commit", "-q", "-am", "Record the orders list change")
        r = self.m("land", env=wenv, cwd=be)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIsNotNone(T.show_file(root, prompt, "server/orders.py"))
        self.assertFalse(T.branch_exists(root, b1))
        self.assertEqual(T.git_out(root, "config", "--get-regexp", r"^branch\.feat/orders-list\.", check=False), "")

        # a big change (dependency manifest) is auto-promoted, then gated on review
        wt, b2 = dispatch.prepare_branch(root, cfg, "backend", "Flask dependency", prompt, "0001", genv)
        self.assertEqual(b2, "feat/flask-dependency")
        (be / "server/requirements.txt").write_text("flask\n")
        (be / ".agents/backend/changes.yaml").write_text(T.yaml_dump({"changes": [
            {"id": "be-0001", "class": "medium", "branch": b1, "status": "merged",
             "summary": "orders list", "why_safe": "new module"},
            {"id": "be-0002", "class": "medium", "branch": b2, "status": "active",
             "summary": "add flask", "why_safe": "x"}]}))
        git(be, "add", ".")
        git(be, "commit", "-q", "-m", "Add Flask to the server dependencies")
        r = self.m("land", env=wenv, cwd=be)
        self.assertIn("AUTO-PROMOTED TO BIG", r.stderr)
        txt = (be / ".agents/backend/changes.yaml").read_text().replace(f"class: medium\n    branch: {b2}",
                                                                        f"class: big\n    branch: {b2}")
        (be / ".agents/backend/changes.yaml").write_text(txt)
        git(be, "commit", "-q", "-am", "Mark the Flask change as big")
        r = self.m("land", env=wenv, cwd=be)
        self.assertIn("AWAITING_REVIEW", r.stderr)
        # ownership: backend touching web/ is refused (on a branch the worker made itself, which land adopts)
        git(be, "switch", "-q", "-c", "fix/oops", prompt)
        (be / "web").mkdir()
        (be / "web/x.js").write_text("x\n")
        git(be, "add", ".")
        git(be, "commit", "-q", "-m", "Touch the web app")
        r = self.m("land", env=wenv, cwd=be)
        self.assertIn("owned by frontend", r.stderr)
        self.assertEqual(T.branch_role(root, "fix/oops"), "backend")
        git(be, "switch", "-q", b2)
        git(root, "branch", "-D", "fix/oops")
        # identity: a commit under any other author or committer, or with trailers, never lands
        git(be, "switch", "-q", "-c", "fix/bot-commit", prompt)
        (be / "server/bot.py").write_text("x = 1\n")
        git(be, "add", ".")
        git(be, "commit", "-q", "-m", "Add bot module", env={"GIT_AUTHOR_NAME": "some-bot",
                                                            "GIT_AUTHOR_EMAIL": "bot@example.com"})
        r = self.m("land", env=wenv, cwd=be)
        self.assertIn("not your git identity 'Human <human@example.com>'", r.stderr)
        git(be, "commit", "-q", "--amend", "--reset-author", "-m", "Add bot module\n\nCo-Authored-By: Bot <b@x>")
        r = self.m("land", env=wenv, cwd=be)
        self.assertIn("message is refused", r.stderr)
        git(be, "commit", "-q", "--amend", "-m", "Add bot module\n\nSigned-off-by: Human <human@example.com>")
        self.assertIn("message is refused", self.m("land", env=wenv, cwd=be).stderr)
        git(be, "switch", "-q", b2)
        git(root, "branch", "-D", "fix/bot-commit")

        # Architect reviews be-0002 (pinned patch id) and lands its records
        pid = M.P.compute(root, cfg, prompt, b2)
        (arch / ".agents/architect/reviews.yaml").write_text(T.yaml_dump({"approved_contract_sha": None, "reviews": {
            "be-0001": {"verdict": "reviewed-ok", "notes": "fine"},
            "be-0002": {"verdict": "reviewed-ok", "commit_sha": T.rev(root, b2), "patch_id": pid}}}))
        self.assertEqual(self.m("commit-records", "-m", "Review the Flask dependency").returncode, 0)
        r = self.m("land", "--role", "architect")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(T.current_branch(arch), "feat/orders-api-notes")
        r = self.m("land", env=wenv, cwd=be)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        # close: record must be done first
        r = self.m("close-prompt")
        self.assertIn("not 'done'", r.stderr)
        rec.write_text("# Prompt 0001: Add orders API\nStatus: done\nBranch: feat/orders-api\n\n## Summary\nOrders API.\n")
        self.m("commit-records", "-m", "Close the orders API plan")
        r = self.m("close-prompt")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(T.branch_exists(root, prompt))
        self.assertEqual(T.work_branches(root, cfg, "0001"), [])
        subj = git(root, "log", "-1", "--format=%s", "dev")
        self.assertEqual(subj, "Add orders API")
        self.assertEqual(len(git(root, "log", "-1", "--format=%P", "dev").split()), 2)  # a real merge commit
        # the prompt's many steps reach dev as a few grouped commits: the plan, then the server side
        self.assertIn("grouped", r.stdout)
        grouped = git(root, "log", "--reverse", "--format=%s", "dev^1..dev^2").splitlines()
        self.assertEqual(grouped, ["Plan the change to add orders API", "Add orders API: server side"])
        body = git(root, "log", "-1", "--format=%b", "dev^2")
        self.assertIn("- Add orders list endpoint", body)
        self.assertIn("- Add Flask to the server dependencies", body)
        self.assertTrue((root / "server/orders.py").exists())  # root on dev advanced cleanly
        self.assertEqual(T.current_branch(arch), T.IDLE_RECORDS)
        self.assertIn("Merge dev into main?", r.stdout)
        # no Trio jargon in any branch or commit subject
        for b in T.all_heads(root):
            self.assertNotRegex(b, r"prompt|work/|\d{4}", b)
        for line in git(root, "log", "--format=%s", "dev").splitlines():
            self.assertNotRegex(line, r"(?i)prompt|\b\d{4}\b|be-\d|architect", line)

        # release needs --yes; then main gets one --no-ff merge, root untouched
        self.assertNotEqual(self.m("release").returncode, 0)
        r = self.m("release", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(git(root, "log", "-1", "--format=%s", "main"), "Release: Add orders API")
        self.assertIn("## Add orders API", git(root, "log", "-1", "--format=%b", "main"))
        self.assertEqual(T.current_branch(root), "dev")
        idents = set(git(root, "log", "--all", "--format=%an <%ae>|%cn <%ce>").splitlines())
        self.assertEqual(idents, {"Human <human@example.com>|Human <human@example.com>"})
        self.assertEqual(git(root, "log", "--all", "--format=%(trailers)").strip(), "")
        # Trio's own merges are not reported as human commits
        hc = "\n".join(D.human_commits(root, cfg, None))
        self.assertNotIn("Add orders API", hc)
        self.assertNotIn("Release: Add orders API", hc)

        # a human hotfix on main is synced into dev
        tmp = M.temp_worktree(root, "main")
        (tmp / "HOTFIX.md").write_text("fix\n")
        git(tmp, "add", ".")
        git(tmp, "commit", "-q", "-m", "fix: hotfix")
        git(root, "update-ref", "refs/heads/main", git(tmp, "rev-parse", "HEAD"))
        M.drop_worktree(root, tmp)
        r = self.m("sync-main")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(run(["git", "merge-base", "--is-ancestor", "main", "dev"], root).returncode, 0)

        # status and start run
        r = run([PY, str(SCRIPTS / "status.py")], root)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = run([PY, str(SCRIPTS / "start.py"), "--session-id", "abc123"], root)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("now Architect", r.stdout)
        self.assertIn("fix: hotfix", r.stdout)  # human commit surfaced for reconciliation

        # hooks: role resolution and ownership guard
        who = trio_role.resolve({"session_id": "abc123", "cwd": str(root)})
        self.assertEqual(who.role, "architect")
        self.assertIsNotNone(enforce_ownership.check(who, cfg, str(root / "server/orders.py")))
        self.assertIsNone(enforce_ownership.check(who, cfg, str(arch / ".agents/architect/notes/plan.md")))
        self.assertIsNone(enforce_ownership.check(who, cfg, str(root / ".agents/queue.yaml")))
        self.assertIsNotNone(enforce_ownership.check(who, cfg, str(arch / ".agents/trio.yaml")))
        none = trio_role.resolve({"session_id": "zzz", "cwd": str(root)})
        self.assertEqual(none.role, "none")
        outside = trio_role.resolve({"session_id": "zzz", "cwd": str(self.tmp)})
        self.assertEqual(outside.role, "outside")
        self.guards(root, cfg, arch, be)

    def guards(self, root, cfg, arch, be):
        os.environ.update({"TRIO_ROLE": "backend", "TRIO_WORKTREE": str(be), "TRIO_PROJECT_ROOT": str(root)})
        try:
            w = trio_role.resolve({"cwd": str(be)})
            self.assertTrue(w.is_worker)
            git(be, "switch", "-q", "-c", "feat/backend-x", "dev")
            T.mark_branch(root, "feat/backend-x", "0002", "backend")
            blocked = [
                "git push origin HEAD",
                "git push --force",
                "git checkout dev",
                "git switch main",
                "git config user.name evil",
                "git worktree remove ../fe",
                "cd ../fe && ls",
                "cat ../../wt/fe/web/x.js",
                "echo hi > web/x.js",
                "echo x >> .agents/trio.yaml",
                "rm -rf C:/Windows/Temp/x",
                "cat ~/.ssh/id_rsa",
                "type %USERPROFILE%\\secrets.txt",
                "npm install -g typescript",
                "pip install requests",
                "curl https://example.com",
                "gh pr merge 5",
                "gh pr create --base main",
                "powershell -Command \"Set-Content -Path web/a.js -Value 1\"",
                "cp server/orders.py web/orders.py",
                "sed -i s/a/b/ .agents/frontend/README.md",
                "python dispatch.py frontend --task t",
                "git update-ref refs/heads/dev HEAD",
                f"git branch -D {T.IDLE_RECORDS}",  # Architect's branch
            ]
            for c in blocked + IDENTITY_OVERRIDES:
                self.assertIsNotNone(guard_shell.check(w, cfg, c, str(be)), c)
            allowed = [
                "git status",
                "git add -A && git commit -m 'feat: x'",
                "echo hi > server/new.py",
                "ls server",
                "python -m venv .venv && .venv/Scripts/python -m pip install flask",
                "curl http://localhost:3000/health",
                f'python "{SCRIPTS / "merge.py"}" land',
                "git log --oneline -5",
                "cat .agents/trio.yaml",
                "git diff dev...HEAD",
                "echo done 2>&1",
                "npm install",
            ]
            for c in allowed:
                self.assertIsNone(guard_shell.check(w, cfg, c, str(be)), c)
            # tools
            self.assertIsNotNone(guard_tools.check(w, "Agent", {"subagent_type": "Explore"}))
            self.assertIsNotNone(guard_tools.check(w, "SendMessage", {}))
            self.assertIsNotNone(enforce_ownership.check(w, cfg, str(be / "web/x.js")))
            self.assertIsNotNone(enforce_ownership.check(w, cfg, str(root / "server/x.py")))  # root, not worktree
            self.assertIsNone(enforce_ownership.check(w, cfg, str(be / "server/x.py")))
            self.assertIsNone(enforce_ownership.check(w, cfg, str(be / ".agents/runtime/exit.json")))
            git(be, "switch", "-q", "--detach", "dev")
            git(root, "branch", "-D", "feat/backend-x")
        finally:
            for k in ("TRIO_ROLE", "TRIO_WORKTREE", "TRIO_PROJECT_ROOT"):
                os.environ.pop(k, None)
        a = trio_role.resolve({"session_id": "abc123", "cwd": str(root)})
        self.assertIsNone(guard_tools.check(a, "Agent", {"subagent_type": "Explore"}))
        self.assertIsNotNone(guard_tools.check(a, "Agent", {"subagent_type": "general-purpose"}))
        # Architect runs git directly on everything except main (root is on dev here)
        for c in ["git merge --no-ff feat/orders-api", "git commit -m 'Add x'", "git rebase dev",
                  "git branch -D feat/backend-x", "git switch -c feat/x dev", "git push origin dev",
                  "git push -u origin feat/x", "git worktree add .agents/runtime/tmp/x dev",
                  "git update-ref refs/heads/dev HEAD", "git reset --hard HEAD~1", "git -C .agents/wt/arch commit -m x",
                  "git log --oneline", "git -C .agents/wt/be log -3"]:
            self.assertIsNone(guard_shell.check(a, cfg, c, str(root)), c)
        for c in ["git switch main", "git checkout main", "git push origin main", "git push origin dev:main",
                  "git push --force origin dev", "git push origin +dev", "git push --all", "git branch -f main dev",
                  "git update-ref refs/heads/main HEAD", "git config user.name x", "gh pr merge 3",
                  "git -C .agents/wt/be commit -m x", "git -C .agents/wt/fe reset --hard"]:
            self.assertIsNotNone(guard_shell.check(a, cfg, c, str(root)), c)
        tmpm = T.runtime_dir(root) / "tmp" / "on-main"
        git(root, "worktree", "add", "-q", str(tmpm), "main")  # main checked out somewhere
        try:
            self.assertIsNotNone(guard_shell.check(a, cfg, "git commit -m x", str(tmpm)))
            self.assertIsNotNone(guard_shell.check(a, cfg, "git merge dev", str(tmpm)))
        finally:
            M.drop_worktree(root, tmpm)
        # identity: Architect's commands run unchanged, as the human; overrides and trailers are refused
        payload = json.dumps({"session_id": "abc123", "cwd": str(root), "tool_name": "Bash",
                              "permission_mode": "bypassPermissions", "tool_input": {"command": "git commit -m x"}})
        r = run([PY, str(SCRIPTS / "guard_shell.py")], root, inp=payload)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, ""))
        for c in IDENTITY_OVERRIDES:
            self.assertIsNotNone(guard_shell.check(a, cfg, c, str(root)), c)
        for c in ("git log --author=Human", "git commit -S -m 'Add x'", "git commit -am 'Add the s flag'"):
            self.assertIsNone(guard_shell.check(a, cfg, c, str(root)), c)
        # conflict resolution: Architect may edit an unmerged file it does not own, only during the merge
        env = None
        tmp = M.temp_worktree(root, "dev")
        try:
            git(tmp, "switch", "-q", "-c", "conf-a")
            (tmp / "server/orders.py").write_text("A\n")
            git(tmp, "commit", "-q", "-am", "a", env=env)
            git(tmp, "switch", "-q", "-c", "conf-b", "dev")
            (tmp / "server/orders.py").write_text("B\n")
            git(tmp, "commit", "-q", "-am", "b", env=env)
            self.assertNotEqual(run(["git", "merge", "conf-a"], tmp).returncode, 0)
            self.assertTrue(enforce_ownership.resolving_conflict(tmp, "server/orders.py", cfg))
            self.assertFalse(enforce_ownership.resolving_conflict(tmp, "web/x.js", cfg))
            git(tmp, "merge", "--abort")
            self.assertFalse(enforce_ownership.resolving_conflict(tmp, "server/orders.py", cfg))
        finally:
            M.drop_worktree(root, tmp)
            for b in ("conf-a", "conf-b"):
                run(["git", "branch", "-D", b], root)
        self.assertIsNotNone(guard_shell.check(a, cfg, f'python "{SCRIPTS / "config.py"}" apply', str(root)))
        self.assertIsNone(guard_shell.check(a, cfg, f'python "{SCRIPTS / "merge.py"}" close-prompt', str(root)))
        self.assertIsNone(guard_shell.check(a, cfg, "git -C .agents/wt/arch log -3", str(root)))


class GroupedCommitTests(unittest.TestCase):
    """close-prompt rewrites a prompt branch as one commit per part of the project, with the same final tree."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="trio-group-"))
        self.root = self.tmp / "proj"
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "dev")
        git(self.root, "config", "user.name", "Human")
        git(self.root, "config", "user.email", "human@example.com")
        (self.root / "README.md").write_text("hello\n")
        (self.root / "old.txt").write_text("old\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "init")
        (self.root / ".agents/runtime").mkdir(parents=True)
        self.cfg = {"git": {"dev_branch": "dev"}, "ownership": {
            "architect": [".agents/architect/**"], "backend": [".agents/backend/**", "server/**"],
            "frontend": [".agents/frontend/**", "web/**"], "architect-ops": [".agents/ops/**", "deploy/**"]}}
        git(self.root, "switch", "-q", "-c", "feat/shop")
        steps = [("server/a.py", "Add the cart model"), (".agents/architect/plan.md", "Plan the shop"),
                 ("web/cart.js", "Add the cart page"), ("server/b.py", "Add the checkout endpoint"),
                 ("web/cart.css", "Style the cart page"), ("deploy/app.yml", "Deploy the shop"),
                 (".agents/backend/changes.yaml", "Record the checkout change")]
        for path, msg in steps:
            f = self.root / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(msg + "\n")
            git(self.root, "add", ".")
            git(self.root, "commit", "-q", "-m", msg)
        git(self.root, "rm", "-q", "old.txt")
        git(self.root, "commit", "-q", "-m", "Remove the old notes")
        self.tip_tree = git(self.root, "rev-parse", "feat/shop^{tree}")
        git(self.root, "switch", "-q", "--detach")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_groups_by_part_of_project(self):
        n = M.group_commits(self.root, self.cfg, "feat/shop", "dev", "Add a shop")
        self.assertEqual(n, 5)
        self.assertEqual(git(self.root, "rev-parse", "feat/shop^{tree}"), self.tip_tree)
        subj = git(self.root, "log", "--reverse", "--format=%s", "dev..feat/shop").splitlines()
        self.assertEqual(subj, ["Plan the change to add a shop", "Add a shop: server side",
                                "Add a shop: user interface", "Deploy the shop", "Remove the old notes"])
        self.assertTrue(3 <= len(subj) + 1 <= 6)  # with the merge commit
        self.assertIn("- Add the checkout endpoint", git(self.root, "log", "-1", "--format=%b", "dev..feat/shop^^^"))
        idents = set(git(self.root, "log", "--format=%an <%ae>|%cn <%ce>", "dev..feat/shop").splitlines())
        self.assertEqual(idents, {"Human <human@example.com>|Human <human@example.com>"})
        self.assertEqual(git(self.root, "log", "--format=%(trailers)", "dev..feat/shop").strip(), "")
        # grouping again changes nothing
        self.assertEqual(M.group_commits(self.root, self.cfg, "feat/shop", "dev", "Add a shop"), 0)

    def test_checked_out_branch_is_left_alone(self):
        git(self.root, "switch", "-q", "feat/shop")
        tip = git(self.root, "rev-parse", "feat/shop")
        self.assertEqual(M.group_commits(self.root, self.cfg, "feat/shop", "dev", "Add a shop"), 0)
        self.assertEqual(git(self.root, "rev-parse", "feat/shop"), tip)

    def test_commit_mode(self):
        self.assertEqual(M.commit_mode({"git": {}}), "grouped")
        self.assertEqual(M.commit_mode({"git": {"prompt_commits": "all"}}), "all")
        self.assertEqual(M.commit_mode({"git": {"prompt_commits": "bogus"}}), "grouped")

    def test_group_message(self):
        self.assertEqual(M.group_message("backend", "Add login", ["Add the login endpoint"]),
                         "Add the login endpoint")
        self.assertEqual(M.group_message("architect", "API keys page", []), "Plan the change to API keys page")
        many = M.group_message("frontend", "Add login", [f"Step {i}" for i in range(30)])
        self.assertEqual(many.splitlines()[0], "Add login: user interface")
        self.assertIn("and 11 more steps", many)


class BranchNameTests(unittest.TestCase):
    def test_names_describe_the_change(self):
        self.assertEqual(T.branch_name("Add login form validation"), "feat/login-form-validation")
        self.assertEqual(T.branch_name("Fix the login redirect loop"), "fix/login-redirect-loop")
        self.assertEqual(T.branch_name("Refactor order totals"), "refactor/order-totals")
        self.assertEqual(T.branch_name("Document the API"), "docs/api")
        self.assertEqual(T.branch_name("Dark mode"), "feat/dark-mode")
        self.assertEqual(T.branch_name("Add"), "feat/add")
        self.assertEqual(T.branch_name("Ünïcode ✓ stuff!!"), "feat/n-code-stuff")
        long = T.branch_name("Add a very long description of the change that goes on and on and on")
        self.assertLessEqual(len(long.split("/", 1)[1]), 40)
        self.assertFalse(long.endswith("-"))
        self.assertEqual(T.branch_name("login form", "fix"), "fix/login-form")
        self.assertEqual(dispatch.worker_branch_name("fix/login-redirect", "redirect handler", "backend"),
                         "fix/redirect-handler")
        self.assertEqual(dispatch.worker_branch_name("feat/login-form", "Add login form", "frontend"),
                         "feat/login-form-fe")
        self.assertEqual(M.change_title("Prompt 0007: add login form"), "Add login form")
        self.assertEqual(M.branch_title("feat/login-form"), "Login form")

    def test_unique_and_legacy(self):
        d = Path(tempfile.mkdtemp())
        try:
            git(d, "init", "-q", "-b", "main")
            git(d, "config", "user.name", "t")
            git(d, "config", "user.email", "t@t")
            git(d, "commit", "-q", "--allow-empty", "-m", "init")
            self.assertEqual(T.unique_branch(d, "feat/login"), "feat/login")
            for b in ("feat/login", "feat/login-2", "fix", "prompt/0003-old-name", "work/0003/backend/old-api",
                      "work/0000/architect/records"):
                git(d, "branch", b)
            self.assertEqual(T.unique_branch(d, "feat/login"), "feat/login-3")
            self.assertEqual(T.unique_branch(d, "FEAT/Login"), "FEAT/Login-3")  # case-insensitive, as on Windows
            self.assertEqual(T.unique_branch(d, "fix/x"), "fix-x")           # 'fix' exists: fix/x cannot
            self.assertEqual(T.unique_branch(d, "feat"), "feat-2")           # feat/ is a folder of branches
            self.assertTrue(T.valid_branch_name(d, "feat/login"))
            self.assertFalse(T.valid_branch_name(d, "feat/..bad"))
            # branches named the pre-4.4 way are adopted
            self.assertEqual(T.open_prompt(d), "prompt/0003-old-name")
            self.assertEqual(T.prompt_number(d, "prompt/0003-old-name"), "0003")
            self.assertEqual(T.work_branches(d, None, "0003", "backend"), ["work/0003/backend/old-api"])
            self.assertEqual(T.idle_records(d), "work/0000/architect/records")
            # a user's own branch is never Trio's
            self.assertIsNone(T.branch_role(d, "feat/login"))
            # deleting a branch drops its bookkeeping
            git(d, "branch", "-D", "prompt/0003-old-name")
            self.assertIsNone(T.open_prompt(d))
            self.assertNotIn("prompt/0003-old-name", T.git_out(d, "config", "--list"))
        finally:
            shutil.rmtree(d, ignore_errors=True)


class HookProcessTests(unittest.TestCase):
    def test_hooks_exit_zero_outside_trio(self):
        d = tempfile.mkdtemp()
        try:
            for s in ("enforce_ownership.py", "guard_shell.py", "guard_tools.py", "validate_exit.py", "session_context.py"):
                payload = json.dumps({"session_id": "x", "cwd": d, "tool_name": "Bash",
                                      "tool_input": {"command": "git push --force", "file_path": d + "/a"}})
                r = run([PY, str(SCRIPTS / s)], d, inp=payload)
                self.assertEqual(r.returncode, 0, s + r.stderr)
                self.assertEqual(r.stdout.strip(), "", s)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    @unittest.skipUnless(shutil.which("sh"), "needs sh (Git Bash on Windows)")
    def test_hook_commands_run_through_launcher(self):
        """Every hooks.json command runs via scripts/py.sh, and exit codes (2 = block) pass through it."""
        hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text("utf-8"))["hooks"]
        cmds = [h["command"] for ev in hooks.values() for m in ev for h in m["hooks"]]
        self.assertEqual(len(cmds), 5)
        d = tempfile.mkdtemp()
        try:
            for c in cmds:
                self.assertIn("scripts/py.sh", c)
                payload = json.dumps({"session_id": "x", "cwd": d, "tool_name": "Bash",
                                      "tool_input": {"command": "git status", "file_path": d + "/a"}})
                r = run(["sh", "-c", c], d, env={"CLAUDE_PLUGIN_ROOT": str(ROOT)}, inp=payload)
                self.assertEqual(r.returncode, 0, c + r.stderr)
            r = run(["sh", str(SCRIPTS / "py.sh"), "-c", "import sys; sys.exit(2)"], d)
            self.assertEqual(r.returncode, 2)
        finally:
            shutil.rmtree(d, ignore_errors=True)


class VersionTests(unittest.TestCase):
    """scripts/version.py reports one Compatibility token per state and always exits 0."""

    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.env = {"TRIO_PROJECT_ROOT": ""}

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def version(self, trio_yaml=None):
        if trio_yaml is not None:
            run(["git", "init", "-q", "-b", "main"], self.d)
            (self.d / ".agents").mkdir()
            (self.d / ".agents" / "trio.yaml").write_text(trio_yaml, "utf-8")
        r = run([PY, str(SCRIPTS / "version.py")], self.d, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"Plugin: {T.plugin_version()}", r.stdout)
        self.assertIn(f"Changelog {T.plugin_version()}", r.stdout)
        return r.stdout

    def test_not_a_project(self):
        self.assertIn("Compatibility: NOT_A_PROJECT", self.version())

    def test_ok(self):
        out = self.version(f"schema_version: {T.SCHEMA_VERSION}\nplugin_min_version: 0.1.0\n")
        self.assertIn("Compatibility: OK", out)
        self.assertIn("Project needs plugin >= 0.1.0", out)

    def test_plugin_too_old(self):
        out = self.version(f"schema_version: {T.SCHEMA_VERSION}\nplugin_min_version: 999.0.0\n")
        self.assertIn("Compatibility: PLUGIN_TOO_OLD", out)

    def test_schema_newer_than_plugin(self):
        out = self.version(f"schema_version: {T.SCHEMA_VERSION + 1}\n")
        self.assertIn("Compatibility: PLUGIN_TOO_OLD", out)


# test data is assembled from parts so the plugin's own files never hold a whole fake secret
FAKE_AWS = "AKIA" + "Q3EXAMPLEKEY7ZZ9"
FAKE_GH = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
FAKE_KEY = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"


class SecretScanTests(unittest.TestCase):
    def rules(self, line, path="src/app.py", allow=None):
        return [f["rule"] for f in S.scan_line(path, 1, line, allow or S.Allow())]

    def test_finds_secrets_and_personal_data(self):
        self.assertEqual(self.rules(FAKE_KEY), ["private-key"])
        self.assertEqual(self.rules(f'key = "{FAKE_AWS}"'), ["aws-key"])
        self.assertEqual(self.rules(f"token: {FAKE_GH}"), ["github-token"])
        self.assertEqual(self.rules('DB_PASSWORD = "hunter2hunter2"'), ["generic-secret"])
        self.assertEqual(self.rules('const apiKey = "9f8e7d6c5b4a3210"'), ["generic-secret"])
        self.assertEqual(self.rules("postgres://app:s3cretpass@db.internal:5432/app"), ["url-password"])
        self.assertEqual(self.rules("contact: jane.doe@gmail.com"), ["personal-email"])
        self.assertEqual(self.rules(r"path = C:\Users\jane\code\app"), ["home-path"])
        self.assertEqual(self.rules("cd /home/jane/app"), ["home-path"])

    def test_ignores_placeholders_and_code(self):
        for line in ('password = "changeme"', 'API_KEY = "<your-api-key>"', 'token = "${GITHUB_TOKEN}"',
                     'secret = os.environ["SECRET"]', 'password: "xxxxxxxxxx"', "user@example.com",
                     "git@github.com:org/repo.git", "12345+octo@users.noreply.github.com",
                     r"C:\Users\<you>\code", "/home/runner/work", "logo@2x.png",
                     'tokenizer = "bert-base-uncased"', "postgres://user:${DB_PASS}@db/app"):
            self.assertEqual(self.rules(line), [], line)

    def test_secret_file_names(self):
        for name in (".env", "config/.env.production", "id_rsa", "keys/id_ed25519", "server.pem", "cert.p12",
                     "credentials.json", "infra/terraform.tfstate", ".npmrc"):
            self.assertTrue(S.scan_name(name, S.Allow()), name)
        for name in (".env.example", ".env.sample", "id_rsa.pub", "src/env.ts", "docs/keys.md"):
            self.assertEqual(S.scan_name(name, S.Allow()), [], name)

    def test_allowlist(self):
        allow = S.Allow("# comment\ndocs/**  generic-secret\nfixtures/**\nmatch: jane.doe@gmail.com\n")
        self.assertEqual(self.rules('password = "hunter2hunter2"', "docs/setup.md", allow), [])
        self.assertEqual(self.rules(f'k = "{FAKE_AWS}"', "docs/setup.md", allow), ["aws-key"])
        self.assertEqual(self.rules(f'k = "{FAKE_AWS}"', "fixtures/a.txt", allow), [])
        self.assertEqual(self.rules("by jane.doe@gmail.com", "src/a.py", allow), [])
        self.assertEqual(S.scan_name("fixtures/.env", allow), [])

    def test_visibility_text_keeps_the_file(self):
        base = C.render(C.default_config())
        self.assertIsNone(S.visibility(T.yaml_load(base)))
        pub = S.set_visibility_text(base, "public")
        self.assertEqual(S.visibility(T.yaml_load(pub)), "public")
        self.assertTrue(pub.startswith(base.rstrip("\n")))
        priv = S.set_visibility_text(pub, "private")
        self.assertEqual(S.visibility(T.yaml_load(priv)), "private")
        self.assertEqual(priv.count("visibility:"), 1)
        rendered = C.render(C.default_config(visibility="public"))
        self.assertEqual(S.visibility(T.yaml_load(rendered)), "public")
        self.assertEqual(C.check(T.with_defaults(T.yaml_load(rendered))), [])
        bad = T.with_defaults(T.yaml_load(S.set_visibility_text(base, "public").replace("public", "open")))
        self.assertTrue(C.check(bad))


class PublicProjectTests(unittest.TestCase):
    """init asks for the visibility; a public project refuses commits and merges that add secrets."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="trio-pub-"))
        self.root = self.tmp / "proj"
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "config", "user.name", "Human")
        git(self.root, "config", "user.email", "human@example.com")
        (self.root / "README.md").write_text("hello\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "init")

    def tearDown(self):
        def onerr(f, p, e):
            os.chmod(p, 0o700)
            f(p)
        run(["git", "worktree", "prune"], self.root)
        shutil.rmtree(self.tmp, onerror=onerr)

    def init(self, *extra):
        return run([PY, str(SCRIPTS / "init_project.py"), "--switch-root", *extra], self.root)

    def commit_file(self, rel, text, branch):
        tmp = M.temp_worktree(self.root, branch)
        try:
            (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
            (tmp / rel).write_text(text)
            git(tmp, "add", "-A")
            git(tmp, "commit", "-q", "-m", f"Add {rel}")
            git(self.root, "update-ref", f"refs/heads/{branch}", git(tmp, "rev-parse", "HEAD"))
        finally:
            M.drop_worktree(self.root, tmp)

    def test_init_asks_and_public_project_is_gated(self):
        root = self.root
        r = self.init()
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
        self.assertIn("NEEDS_CONFIRMATION visibility", r.stdout)
        self.assertFalse(T.branch_exists(root, "dev"))
        self.assertFalse((root / ".agents").exists())

        r = self.init("--visibility", "public")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cfg = T.load_config(root)
        self.assertEqual(S.visibility(cfg), "public")
        self.assertIn("GITIGNORE_PROPOSAL", r.stdout)
        self.assertIn("Secret scan of the committed files: nothing found", r.stdout)

        # the human said yes to the .gitignore lines: committed on dev, as the human
        r = run([PY, str(SCRIPTS / "security.py"), "gitignore", "--write"], root)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        gi = T.show_file(root, "dev", ".gitignore")
        for line in (".env", ".env.*", "!.env.example", "*.pem", "id_rsa*"):
            self.assertIn(line + "\n", gi)
        self.assertEqual(S.missing_gitignore(root), [])
        self.assertEqual(git(root, "log", "-1", "--format=%an <%ae>", "dev"), "Human <human@example.com>")

        # Architect's commit with a secret in the checkout is refused by the shell guard
        sess = {"session_id": "s-pub", "started": T.now_iso()}
        T.write_json(T.runtime_dir(root) / "session.json", sess)
        a = trio_role.resolve({"session_id": "s-pub", "cwd": str(root)})
        self.assertEqual(a.role, "architect")
        self.assertIsNone(guard_shell.check(a, cfg, "git commit -m 'Add x'", str(root)))
        (root / "settings.py").write_text(f'AWS = "{FAKE_AWS}"\n')
        reason = guard_shell.check(a, cfg, "git add settings.py && git commit -m 'Add settings'", str(root))
        self.assertIn("PUBLIC PROJECT", reason or "")
        self.assertIn("aws-key", reason)
        self.assertNotIn(FAKE_AWS, reason)  # findings are redacted
        (root / "settings.py").unlink()
        self.assertIsNone(guard_shell.check(a, cfg, "git commit -m 'Add x'", str(root)))
        # only the human changes the visibility
        self.assertIsNotNone(guard_shell.check(a, cfg, f'python "{SCRIPTS / "config.py"}" visibility private', str(root)))

        # a secret added and removed again is still in the history: the merge gate sees every commit
        git(root, "branch", "feat/x", "dev")
        self.commit_file("app/config.js", f'const t = "{FAKE_GH}";\n', "feat/x")
        self.commit_file("app/config.js", "const t = process.env.TOKEN;\n", "feat/x")
        with self.assertRaises(M.Refused) as cm:
            M.secret_gate(root, cfg, root, "dev", "feat/x", "merging feat/x into dev")
        self.assertIn("github-token", str(cm.exception))
        # the human allows a false positive on dev; then it passes
        git(root, "branch", "-D", "feat/x")
        self.commit_file("docs/setup.md", "Example: password = \"hunter2hunter2\"\n", "dev")
        r = run([PY, str(SCRIPTS / "merge.py"), "release", "--yes", "--skip-tests"], root)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("generic-secret", r.stderr)
        self.assertIsNone(T.show_file(root, "main", ".agents/trio.yaml"))
        self.commit_file(".agents/security/allowlist.txt", "docs/**  generic-secret\n", "dev")
        r = run([PY, str(SCRIPTS / "merge.py"), "release", "--yes", "--skip-tests"], root)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIsNotNone(T.show_file(root, "main", ".agents/trio.yaml"))

    def test_private_project_has_no_rules(self):
        r = self.init("--visibility", "private")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cfg = T.load_config(self.root)
        self.assertEqual(S.visibility(cfg), "private")
        self.assertNotIn("GITIGNORE_PROPOSAL", r.stdout)
        self.commit_file(".env", "TOKEN=" + FAKE_GH + "\n", "dev")
        M.secret_gate(self.root, cfg, self.root, "main", "dev", "release")  # no refusal

    def test_start_asks_in_projects_without_a_choice(self):
        r = self.init("--visibility", "private")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        # a project set up before 4.8.0: no security section
        text = T.show_file(self.root, "dev", ".agents/trio.yaml")
        legacy = "\n".join(l for l in text.splitlines() if "visibility" not in l and not l.startswith("security:"))
        C.commit_config_on_dev(self.root, legacy + "\n", "Drop visibility")
        self.assertIsNone(S.visibility(T.load_config(self.root)))
        start = [PY, str(SCRIPTS / "start.py"), "--session-id", "s-legacy"]
        r = run(start, self.root)
        self.assertEqual(r.returncode, 6, r.stdout + r.stderr)
        self.assertIn("VISIBILITY_NOT_SET", r.stdout)
        r = run(start + ["--set-visibility", "public"], self.root)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Visibility: public", r.stdout)
        self.assertIn("GITIGNORE_PROPOSAL", r.stdout)
        self.assertEqual(S.visibility(T.load_config(self.root)), "public")
        # once set, start does not change it; the human does, in their own shell
        r = run(start + ["--set-visibility", "private"], self.root)
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
        r = run([PY, str(SCRIPTS / "config.py"), "visibility", "private"], self.root)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(S.visibility(T.load_config(self.root)), "private")
        r = run([PY, str(SCRIPTS / "config.py"), "visibility", "public"], self.root, env={"TRIO_ROLE": "architect"})
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)


class SettingsTests(unittest.TestCase):
    """4.11.0: Architect keeps its own trio.yaml settings up to date; the human's stay the human's."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="trio-set-"))
        self.root = self.tmp / "proj"
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "config", "user.name", "Human")
        git(self.root, "config", "user.email", "human@example.com")
        (self.root / "README.md").write_text("hello\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "init")
        r = run([PY, str(SCRIPTS / "init_project.py"), "--switch-root", "--visibility", "private"], self.root)
        if r.returncode != 0:
            raise AssertionError(r.stdout + r.stderr)

    def tearDown(self):
        def onerr(f, p, e):
            os.chmod(p, 0o700)
            f(p)
        run(["git", "worktree", "prune"], self.root)
        shutil.rmtree(self.tmp, onerror=onerr)

    def update(self, change: dict, env=None, *extra):
        f = T.runtime_dir(self.root) / "settings.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(change))
        return run([PY, str(SCRIPTS / "config.py"), "update", "--json", str(f), *extra], self.root, env), f

    def test_architect_updates_its_settings_on_dev(self):
        root = self.root
        before = git(root, "rev-parse", "dev")
        r, f = self.update({"ownership": {"backend": [".agents/backend/**", ".agents/contracts/**", "server/**"]},
                            "paths": {"api_client": "packages/api-client"},
                            "commands": {"backend_test": "npm --prefix server test"}},
                           None, "--message", "Give the server folder to Backend")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("+    - \"server/**\"", r.stdout)
        self.assertFalse(f.exists())  # scratch file removed
        cfg = T.load_config(root)
        self.assertEqual(T.owner_of(cfg, "server/app.py"), "backend")
        self.assertEqual(cfg["commands"]["backend_test"], "npm --prefix server test")
        self.assertEqual(cfg["paths"]["api_client"], "packages/api-client")
        self.assertEqual(git(root, "rev-parse", "dev~1"), before)
        self.assertEqual(git(root, "log", "-1", "--format=%s|%an <%ae>|%b", "dev"),
                         "Give the server folder to Backend|Human <human@example.com>|")
        self.assertEqual(git(root, "status", "--porcelain"), "")
        # the same change again commits nothing
        r, _ = self.update({"paths": {"api_client": "packages/api-client"}})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("nothing to change", r.stdout)
        self.assertEqual(git(root, "rev-parse", "dev~1"), before)

    def test_human_settings_are_refused(self):
        root = self.root
        before = git(root, "rev-parse", "dev")
        for change in ({"security": {"visibility": "public"}}, {"git": {"remote": "origin"}},
                       {"git": {"release": "auto"}}, {"git": {"main_branch": "trunk"}},
                       {"ownership": {"human": [".agents/trio.yaml"]}}, {"schema_version": 9},
                       {"worktrees": {"root": "wt"}}):
            r, _ = self.update(change)
            self.assertEqual(r.returncode, 3, f"{change}: {r.stdout + r.stderr}")
            self.assertIn("only the human changes", r.stderr)
        # a role may not take a human path even through update
        r, _ = self.update({"ownership": {"backend": [".agents/backend/**", ".agents/trio.yaml"]}})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(git(root, "rev-parse", "dev"), before)
        # git.prompt_commits is Architect's
        r, _ = self.update({"git": {"prompt_commits": "all"}})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(T.load_config(root)["git"]["prompt_commits"], "all")

    def test_workers_cannot_update_and_human_edits_are_kept(self):
        root = self.root
        r, _ = self.update({"limits": {"big_lines": 400}}, {"TRIO_ROLE": "backend"})
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        cfg = T.load_config(root)
        be = T.worktree_path(root, cfg, "backend")
        os.environ.update({"TRIO_ROLE": "backend", "TRIO_WORKTREE": str(be), "TRIO_PROJECT_ROOT": str(root)})
        try:
            w = trio_role.resolve({"cwd": str(be)})
            self.assertIsNotNone(guard_shell.check(w, cfg, f'python "{SCRIPTS / "config.py"}" update --json x.json', str(be)))
        finally:
            for k in ("TRIO_ROLE", "TRIO_WORKTREE", "TRIO_PROJECT_ROOT"):
                os.environ.pop(k, None)
        T.write_json(T.runtime_dir(root) / "session.json", {"session_id": "s-set", "started": T.now_iso()})
        a = trio_role.resolve({"session_id": "s-set", "cwd": str(root)})
        self.assertEqual(a.role, "architect")
        self.assertIsNone(guard_shell.check(a, cfg, f'python "{SCRIPTS / "config.py"}" update --json x.json', str(root)))
        self.assertIsNotNone(guard_shell.check(a, cfg, f'python "{SCRIPTS / "config.py"}" apply', str(root)))
        # the human's uncommitted edits in trio.yaml are never overwritten
        f = root / ".agents" / "trio.yaml"
        f.write_text(f.read_text("utf-8") + "# my note\n", encoding="utf-8")
        r, _ = self.update({"limits": {"big_lines": 400}})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("uncommitted edits", r.stderr)
        self.assertTrue(f.read_text("utf-8").endswith("# my note\n"))

    def test_release_auto_merges_dev_into_main_after_each_prompt(self):
        root = self.root
        # only the human turns it on (propose, then apply in their own shell)
        f = T.runtime_dir(root) / "release.json"
        f.write_text(json.dumps({"git": {"release": "auto"}}))
        r = run([PY, str(SCRIPTS / "config.py"), "propose", "--json", str(f)], root)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = run([PY, str(SCRIPTS / "config.py"), "apply", "--message", "Release dev to main after each prompt"], root)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cfg = T.load_config(root)
        self.assertEqual(M.release_mode(cfg), "auto")
        self.assertIn("release: ask = Trio asks", C.render(C.default_config()))
        self.assertEqual(C.default_config()["git"]["release"], "ask")
        body = T.runtime_dir(root) / "prompt.md"
        body.write_text("## Original prompt\nx\n\n## Plan\ny\n", "utf-8")
        mm = lambda *a: run([PY, str(SCRIPTS / "merge.py"), *a], root)  # noqa: E731
        self.assertEqual(mm("open-prompt", "Add orders API", "--record", str(body)).returncode, 0)
        arch = T.worktree_path(root, cfg, "architect")
        rec = arch / ".agents/architect/prompts/0001-add-orders-api.md"
        rec.write_text(rec.read_text("utf-8").replace("Status: open", "Status: done"), "utf-8")
        self.assertEqual(mm("commit-records", "-m", "Finish the orders API plan").returncode, 0)
        r = mm("close-prompt")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("automatic release", r.stdout)
        self.assertNotIn("Merge dev into main?", r.stdout)
        self.assertEqual(git(root, "log", "-1", "--format=%s|%an", "main"), "Release: Add orders API|Human")
        self.assertEqual(git(root, "rev-list", "--count", "main..dev"), "0")
        self.assertEqual(T.current_branch(root), "dev")

    def test_start_applies_migrations_itself(self):
        import migrate
        root = self.root
        old_v, old_m = T.SCHEMA_VERSION, dict(migrate.MIGRATIONS)
        T.SCHEMA_VERSION = old_v + 1
        migrate.MIGRATIONS[old_v] = ("add a test setting",
                                     lambda r, t: t.replace(f"schema_version: {old_v}", f"schema_version: {old_v + 1}"))
        try:
            self.assertEqual(migrate.status(root)[0], 3)
            self.assertEqual(migrate.apply(root), 0)
            self.assertEqual(migrate.status(root)[0], 0)
            self.assertEqual(T.load_config(root)["schema_version"], old_v + 1)
            self.assertEqual(git(root, "log", "-1", "--format=%s|%an", "dev"),
                             f"Upgrade the Trio settings to schema {old_v + 1}|Human")
            self.assertEqual(git(root, "status", "--porcelain"), "")
        finally:
            T.SCHEMA_VERSION = old_v
            migrate.MIGRATIONS.clear()
            migrate.MIGRATIONS.update(old_m)
        start = (ROOT / "scripts" / "start.py").read_text("utf-8")
        self.assertIn("SETTINGS_UPGRADED", start)
        self.assertNotIn("MIGRATION_NEEDED", start)


class QuietSessionTests(unittest.TestCase):
    """4.9.0: bookkeeping takes one call per step, and /trio:start points to focus view."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="trio-quiet-"))
        self.root = self.tmp / "proj"
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "config", "user.name", "Human")
        git(self.root, "config", "user.email", "human@example.com")
        (self.root / "README.md").write_text("hello\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "init")
        r = run([PY, str(SCRIPTS / "init_project.py"), "--switch-root", "--visibility", "private"], self.root)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.cfg = T.load_config(self.root)

    def tearDown(self):
        def onerr(f, p, e):
            os.chmod(p, 0o700)
            f(p)
        shutil.rmtree(self.tmp, onerror=onerr)

    def m(self, *args):
        return run([PY, str(SCRIPTS / "merge.py"), *args], self.root)

    def test_open_prompt_in_one_call(self):
        root, cfg = self.root, self.cfg
        self.assertIn("--record", self.m("open-prompt", "Add orders API").stderr)
        body = T.runtime_dir(root) / "prompt.md"
        body.write_text("## Original prompt\nadd an orders API\n\n## Plan\n1. Backend: GET /orders\n", "utf-8")
        r = self.m("open-prompt", "Add orders API", "--record", str(body))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("opened prompt 0001 on feat/orders-api", r.stdout)
        self.assertFalse(body.exists())
        self.assertEqual(T.open_prompt(root, cfg), "feat/orders-api")
        arch = T.worktree_path(root, cfg, "architect")
        self.assertEqual(git(arch, "status", "--porcelain"), "")
        rec = (arch / ".agents/architect/prompts/0001-add-orders-api.md").read_text("utf-8")
        for line in ("# Prompt 0001: Add orders API", "Status: open", "Branch: feat/orders-api", "Opened: ",
                     "## Original prompt", "add an orders API", "## Plan", "## Summary"):
            self.assertIn(line, rec)
        self.assertEqual(git(arch, "log", "-1", "--format=%s"), "Plan the change to add orders API")
        self.assertEqual(git(arch, "log", "-1", "--format=%an <%ae>%n%(trailers)").strip(), "Human <human@example.com>")
        # the next prompt gets the next number
        self.assertEqual(self.m("next-number").stdout.strip(), "0002")

    def test_dispatch_attaches_files(self):
        body = T.runtime_dir(self.root) / "prompt.md"
        body.write_text("## Original prompt\nx\n\n## Plan\ny\n", "utf-8")
        self.assertEqual(self.m("open-prompt", "Add orders API", "--record", str(body)).returncode, 0)
        spec = self.root / "01-spec.md"
        spec.write_text("# Spec\n", "utf-8")
        brief = T.runtime_dir(self.root) / "tasks" / "orders.md"
        brief.parent.mkdir(parents=True, exist_ok=True)
        brief.write_text("Build the orders list.\n", "utf-8")
        r = run([PY, str(SCRIPTS / "dispatch.py"), "backend", "--task", str(brief), "--title", "orders list",
                 "--attach", "01-spec.md", "--dry-run"], self.root)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        run_id = json.loads(r.stdout)["run_id"]
        tasks = T.runtime_dir(self.root) / "tasks"
        text = (tasks / f"{run_id}.md").read_text("utf-8")
        self.assertIn("## Attached files", text)
        self.assertIn(str(tasks / f"{run_id}-files" / "01-spec.md"), text)
        self.assertEqual((tasks / f"{run_id}-files" / "01-spec.md").read_text("utf-8"), "# Spec\n")
        r = run([PY, str(SCRIPTS / "dispatch.py"), "backend", "--task", str(brief), "--title", "orders list",
                 "--attach", "missing.md", "--dry-run"], self.root)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("cannot attach", r.stderr)

    def test_start_mentions_focus_view_until_it_is_on(self):
        conf = self.tmp / "claude-config"
        conf.mkdir()
        start = [PY, str(SCRIPTS / "start.py"), "--session-id", "s-view"]
        r = run(start, self.root, env={"CLAUDE_CONFIG_DIR": str(conf)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("VIEW_TIP", r.stdout)
        (conf / "settings.json").write_text(json.dumps({"viewMode": "focus"}), "utf-8")
        r = run(start, self.root, env={"CLAUDE_CONFIG_DIR": str(conf)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("VIEW_TIP", r.stdout)
        self.assertEqual(json.loads((conf / "settings.json").read_text("utf-8")), {"viewMode": "focus"})


class SkillTextTests(unittest.TestCase):
    def test_worker_protocol_includes_record_formats(self):
        import session_context
        txt = session_context.protocol_text()
        self.assertIn("## 1. One writer per path", txt)
        self.assertIn("## Record formats", txt)
        for needle in ("id: be-0042", '"state": "DONE"', "Kind: request"):
            self.assertIn(needle, txt)


PLAN = {"tasks": [{"run": "run-1", "prompt": "0001", "branch": "feat/orders-list", "title": "orders list",
                   "subtasks": [
                       {"id": 1, "title": "Add the orders table", "done_when": "migration applies", "status": "done",
                        "change": "be-0001", "note": None},
                       {"id": 2, "title": "Add GET /orders", "done_when": "contract tests pass", "status": "doing"},
                       {"id": 3, "title": "Add paging", "done_when": "paging tests pass", "status": "todo"}]}]}


class SubtaskTests(unittest.TestCase):
    """4.12.0: workers split a task into subtasks in their own subtasks.yaml and work through them one at a time."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="trio-subtasks-"))
        self.root = self.tmp / "proj"
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "config", "user.name", "Human")
        git(self.root, "config", "user.email", "human@example.com")
        (self.root / "README.md").write_text("hello\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "init")
        cfgj = self.tmp / "cfg.json"
        cfgj.write_text(json.dumps({"ownership": {
            "backend": [".agents/backend/**", ".agents/contracts/**", "server/**"],
            "frontend": [".agents/frontend/**", "web/**"]}}))
        r = run([PY, str(SCRIPTS / "init_project.py"), "--config-json", str(cfgj), "--switch-root",
                 "--visibility", "private"], self.root)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.cfg = T.load_config(self.root)

    def tearDown(self):
        def onerr(f, p, e):
            os.chmod(p, 0o700)
            f(p)
        shutil.rmtree(self.tmp, onerror=onerr)

    def plan(self, **changes):
        d = json.loads(json.dumps(PLAN))
        for sid, fields in changes.items():
            d["tasks"][0]["subtasks"][int(sid[1:]) - 1].update(fields)
        return d

    def test_templates_and_schema(self):
        for role in T.WORKERS:
            f = T.PLUGIN_ROOT / "templates" / "agents" / T.ROLE_RECORD_DIR[role] / "subtasks.yaml"
            self.assertEqual(R.parse_subtasks(f.read_text("utf-8")), ([], []), role)
            self.assertTrue((self.root / ".agents" / T.ROLE_RECORD_DIR[role] / "subtasks.yaml").is_file(), role)
            self.assertEqual(T.owner_of(self.cfg, f".agents/{T.ROLE_RECORD_DIR[role]}/subtasks.yaml"), role)
        tasks, errs = R.parse_subtasks(T.yaml_dump(PLAN))
        self.assertEqual(errs, [])
        self.assertEqual(R.task_progress(tasks[0])["done"], 1)
        self.assertEqual(R.parse_subtasks(None), ([], []))

    def test_rules(self):
        def errs(d):
            return " | ".join(R.parse_subtasks(T.yaml_dump(d))[1])
        self.assertIn("is not one of", errs(self.plan(s3={"status": "later"})))
        self.assertIn("missing required 'done_when'", errs({"tasks": [{"run": "r", "prompt": "1", "title": "t",
                                                                       "subtasks": [{"id": 1, "title": "x", "status": "todo"}]}]}))
        self.assertIn("needs a one-line note", errs(self.plan(s3={"status": "skipped"})))
        self.assertIn("needs a one-line note", errs(self.plan(s3={"status": "blocked", "note": " "})))
        self.assertEqual(errs(self.plan(s3={"status": "skipped", "note": "paging moved to the next prompt"})), "")
        self.assertIn("only one subtask may be 'doing'", errs(self.plan(s3={"status": "doing"})))
        self.assertIn("unique", errs(self.plan(s3={"id": 2})))
        big = self.plan()
        big["tasks"][0]["subtasks"] = [{"id": i, "title": f"s{i}", "done_when": "x", "status": "todo"} for i in range(1, 10)]
        self.assertIn("8 or fewer", errs(big))
        empty = self.plan()
        empty["tasks"][0]["subtasks"] = []
        self.assertIn("at least 1", errs(empty))
        self.assertIn("not valid YAML", R.parse_subtasks("tasks:\n    - x\n  y: 1\n")[1][0])

    def test_progress_for_a_run(self):
        tasks = R.parse_subtasks(T.yaml_dump(PLAN))[0]
        p = R.run_progress(tasks, "run-1")
        self.assertEqual((p["done"], p["total"]), (1, 3))
        self.assertEqual(p["open"], ["2. Add GET /orders [doing]", "3. Add paging [todo]"])
        # a re-dispatched run that continues the prompt's plan reports it too
        self.assertEqual(R.run_progress(tasks, "run-2", "0001")["total"], 3)
        self.assertIsNone(R.run_progress(tasks, "run-2", "0002"))
        self.assertIsNone(R.run_progress([], "run-1", "0001"))
        self.assertEqual(dispatch.subtask_note(p), " (1/3 subtasks done)")
        self.assertEqual(dispatch.subtask_note(None), "")
        self.assertEqual([t["title"] for t in R.open_tasks(tasks, "0001")], ["orders list"])
        self.assertEqual(R.open_tasks(tasks, "0002"), [])
        self.assertEqual(D._progress({"subtasks": p}), " (1/3 subtasks)")
        self.assertEqual(D._progress({}), "")

    def _worker_on_branch(self):
        root, cfg = self.root, self.cfg
        body = T.runtime_dir(root) / "prompt.md"
        body.write_text("## Original prompt\nx\n\n## Plan\ny\n", "utf-8")
        r = run([PY, str(SCRIPTS / "merge.py"), "open-prompt", "Add orders list", "--record", str(body)], root)
        self.assertEqual(r.returncode, 0, r.stderr)
        prompt = T.open_prompt(root, cfg)
        wt, branch = dispatch.prepare_branch(root, cfg, "backend", "orders list", prompt, "0001", T.git_config_env(cfg))
        return wt, branch

    def test_stop_hook_requires_finished_subtasks_for_done(self):
        import validate_exit
        wt, branch = self._worker_on_branch()
        rec = wt / ".agents/backend/subtasks.yaml"
        exit_file = wt / ".agents/runtime/exit.json"
        exit_file.parent.mkdir(parents=True, exist_ok=True)

        def stop(state, plan):
            rec.write_text(T.yaml_dump(plan), "utf-8")
            git(wt, "add", ".")
            git(wt, "commit", "-q", "--allow-empty", "-m", "Plan the orders list work")
            T.write_json(exit_file, {"role": "backend", "run_id": "run-1", "state": state, "prompt_id": "0001",
                                     "branch": branch, "summary": "x"})
            return " | ".join(validate_exit.problems(wt, "backend"))

        self.assertIn("still has open subtasks", stop("DONE", self.plan()))
        self.assertIn("2. Add GET /orders [doing]", stop("DONE", self.plan()))
        self.assertEqual(stop("AWAITING_REVIEW", self.plan()), "")
        self.assertIn("needs a one-line note", stop("AWAITING_REVIEW", self.plan(s3={"status": "skipped"})))
        self.assertEqual(stop("DONE", self.plan(s2={"status": "done"}, s3={"status": "skipped", "note": "not needed"})), "")
        # open subtasks of another prompt do not hold back this prompt's DONE
        other = self.plan()
        other["tasks"][0]["prompt"] = "0000"
        self.assertEqual(stop("DONE", other), "")
        # no plan at all (a single focused change) is fine
        self.assertEqual(stop("DONE", {"tasks": []}), "")

    def test_digests_and_status_show_unfinished_subtasks(self):
        wt, branch = self._worker_on_branch()
        (wt / ".agents/backend/subtasks.yaml").write_text(T.yaml_dump(self.plan()), "utf-8")
        git(wt, "add", ".")
        git(wt, "commit", "-q", "-m", "Plan the orders list work")
        runs = T.runtime_dir(self.root) / "runs"
        runs.mkdir(parents=True, exist_ok=True)
        T.write_json(runs / "run-1.json", {"run_id": "run-1", "role": "backend", "state": "AWAITING_REVIEW",
                                            "next": "Add GET /orders", "subtasks": {"done": 1, "total": 3, "open": []}})
        be = D.build(self.root, self.cfg, "backend")
        self.assertIn("## Your unfinished subtasks", be)
        self.assertIn("- orders list (1/3 done, planned in run run-1)", be)
        self.assertIn("  - 3. Add paging [todo]", be)
        self.assertIn("AWAITING_REVIEW (1/3 subtasks)", be)
        fe = D.build(self.root, self.cfg, "frontend")
        self.assertIn("## Your unfinished subtasks (continue these first, or mark them skipped with a note)\n- none", fe)
        arch = D.build(self.root, self.cfg, "architect")
        self.assertIn("## Unfinished subtasks per role", arch)
        self.assertIn("- backend: orders list (1/3 done); open: 2. Add GET /orders [doing]; 3. Add paging [todo]", arch)
        r = run([PY, str(SCRIPTS / "status.py")], self.root)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("backend: AWAITING_REVIEW (1/3 subtasks)", r.stdout)
        self.assertIn("- backend: orders list (1/3 done)", r.stdout)

    def test_role_prompts_and_protocol_describe_subtasks(self):
        import session_context
        txt = session_context.protocol_text()
        self.assertIn("## 12. Subtasks (workers)", txt)
        self.assertIn("## subtasks.yaml", txt)
        self.assertIn("done_when:", txt)
        for name, folder in (("backend", "backend"), ("frontend", "frontend"), ("architect-ops", "ops")):
            body = (T.PLUGIN_ROOT / "agents" / f"{name}.md").read_text("utf-8")
            self.assertIn("protocol §12", body, name)
            self.assertIn(f".agents/{folder}/subtasks.yaml", body, name)
            self.assertNotIn("<type>(<scope>)", body, name)
        self.assertIn("subtasks", (T.PLUGIN_ROOT / "agents" / "architect.md").read_text("utf-8"))


if __name__ == "__main__":
    unittest.main()
