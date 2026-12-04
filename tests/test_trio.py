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

import trio_lib as T  # noqa: E402
import trio_role  # noqa: E402
import enforce_ownership  # noqa: E402
import guard_shell  # noqa: E402
import guard_tools  # noqa: E402
import config as C  # noqa: E402
import merge as M  # noqa: E402
import records as R  # noqa: E402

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
    branch: work/0007/backend/orders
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
        r = run([PY, str(SCRIPTS / "init_project.py"), "--config-json", str(cfgj), "--switch-root"], cls.root)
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
        self.assertEqual(T.current_branch(arch), M.IDLE_RECORDS)

        # Architect writes the prompt record and opens the prompt
        num = self.m("next-number").stdout.strip()
        self.assertEqual(num, "0001")
        rec = arch / ".agents/architect/prompts/0001-orders.md"
        rec.write_text("# Prompt 0001: Orders\nStatus: open\nBranch: prompt/0001-orders\n\n## Summary\n")
        r = self.m("commit-records", "-m", "docs(architect): open prompt 0001")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.m("open-prompt", "0001", "orders")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(T.branch_exists(root, "prompt/0001-orders"))
        self.assertEqual(T.current_branch(arch), "work/0001/architect/records")
        self.assertIn("Status: open", T.show_file(root, "prompt/0001-orders", ".agents/architect/prompts/0001-orders.md"))
        # a second prompt cannot open
        self.assertNotEqual(self.m("open-prompt", "0002", "other").returncode, 0)

        # Backend works in its worktree (as dispatch.py would set it up)
        be = T.worktree_path(root, cfg, "backend")
        ident = T.trio_identity("backend")
        git(be, "switch", "-q", "-c", "work/0001/backend/orders-api", "prompt/0001-orders")
        (be / "server").mkdir()
        (be / "server/orders.py").write_text("def orders():\n    return []\n")
        git(be, "add", ".")
        git(be, "commit", "-q", "-m", "feat(orders): add orders", env=ident)
        wenv = {"TRIO_ROLE": "backend", "TRIO_WORKTREE": str(be), "TRIO_PROJECT_ROOT": str(root)}
        # no change entry -> refused
        r = self.m("land", env=wenv, cwd=be)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no change entry", r.stderr)
        # medium entry -> lands
        (be / ".agents/backend/changes.yaml").write_text(T.yaml_dump({"changes": [
            {"id": "be-0001", "class": "medium", "branch": "work/0001/backend/orders-api", "status": "merged",
             "summary": "orders list", "why_safe": "new module, no callers"}]}))
        git(be, "commit", "-q", "-am", "chore(backend): register be-0001", env=ident)
        r = self.m("land", env=wenv, cwd=be)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIsNotNone(T.show_file(root, "prompt/0001-orders", "server/orders.py"))
        self.assertFalse(T.branch_exists(root, "work/0001/backend/orders-api"))

        # a big change (dependency manifest) is auto-promoted, then gated on review
        git(be, "switch", "-q", "-c", "work/0001/backend/deps", "prompt/0001-orders")
        (be / "server/requirements.txt").write_text("flask\n")
        (be / ".agents/backend/changes.yaml").write_text(T.yaml_dump({"changes": [
            {"id": "be-0001", "class": "medium", "branch": "work/0001/backend/orders-api", "status": "merged",
             "summary": "orders list", "why_safe": "new module"},
            {"id": "be-0002", "class": "medium", "branch": "work/0001/backend/deps", "status": "active",
             "summary": "add flask", "why_safe": "x"}]}))
        git(be, "add", ".")
        git(be, "commit", "-q", "-m", "feat(server): add flask", env=ident)
        r = self.m("land", env=wenv, cwd=be)
        self.assertIn("AUTO-PROMOTED TO BIG", r.stderr)
        txt = (be / ".agents/backend/changes.yaml").read_text().replace("class: medium\n    branch: work/0001/backend/deps",
                                                                        "class: big\n    branch: work/0001/backend/deps")
        (be / ".agents/backend/changes.yaml").write_text(txt)
        git(be, "commit", "-q", "-am", "chore(backend): be-0002 is big", env=ident)
        r = self.m("land", env=wenv, cwd=be)
        self.assertIn("AWAITING_REVIEW", r.stderr)
        # ownership: backend touching web/ is refused
        git(be, "switch", "-q", "-c", "work/0001/backend/oops", "prompt/0001-orders")
        (be / "web").mkdir()
        (be / "web/x.js").write_text("x\n")
        git(be, "add", ".")
        git(be, "commit", "-q", "-m", "feat: oops", env=ident)
        r = self.m("land", env=wenv, cwd=be)
        self.assertIn("owned by frontend", r.stderr)
        git(be, "switch", "-q", "work/0001/backend/deps")
        git(root, "branch", "-D", "work/0001/backend/oops")

        # Architect reviews be-0002 (pinned patch id) and lands its records
        pid = M.P.compute(root, cfg, "prompt/0001-orders", "work/0001/backend/deps")
        (arch / ".agents/architect/reviews.yaml").write_text(T.yaml_dump({"approved_contract_sha": None, "reviews": {
            "be-0001": {"verdict": "reviewed-ok", "notes": "fine"},
            "be-0002": {"verdict": "reviewed-ok", "commit_sha": T.rev(root, "work/0001/backend/deps"), "patch_id": pid}}}))
        self.assertEqual(self.m("commit-records", "-m", "docs(architect): review be-0002").returncode, 0)
        r = self.m("land", "--role", "architect")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.m("land", env=wenv, cwd=be)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        # close: record must be done first
        r = self.m("close-prompt")
        self.assertIn("not 'done'", r.stderr)
        rec.write_text("# Prompt 0001: Orders\nStatus: done\nBranch: prompt/0001-orders\n\n## Summary\nOrders API.\n")
        self.m("commit-records", "-m", "docs(architect): prompt 0001 done")
        r = self.m("close-prompt")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(T.branch_exists(root, "prompt/0001-orders"))
        subj = git(root, "log", "-1", "--format=%s", "dev")
        self.assertEqual(subj, "Prompt 0001: Orders")
        self.assertEqual(len(git(root, "log", "-1", "--format=%P", "dev").split()), 2)  # a real merge commit
        self.assertTrue((root / "server/orders.py").exists())  # root on dev advanced cleanly
        self.assertEqual(T.current_branch(arch), M.IDLE_RECORDS)
        self.assertIn("Merge dev into main?", r.stdout)

        # release needs --yes; then main gets one --no-ff merge, root untouched
        self.assertNotEqual(self.m("release").returncode, 0)
        r = self.m("release", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(git(root, "log", "-1", "--format=%s", "main"), "Release: prompt 0001")
        self.assertEqual(T.current_branch(root), "dev")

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
            git(be, "switch", "-q", "-c", "work/0002/backend/x", "dev")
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
            ]
            for c in blocked:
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
                "git diff prompt/0001-orders...HEAD",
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
            git(root, "branch", "-D", "work/0002/backend/x")
        finally:
            for k in ("TRIO_ROLE", "TRIO_WORKTREE", "TRIO_PROJECT_ROOT"):
                os.environ.pop(k, None)
        a = trio_role.resolve({"session_id": "abc123", "cwd": str(root)})
        self.assertIsNone(guard_tools.check(a, "Agent", {"subagent_type": "Explore"}))
        self.assertIsNotNone(guard_tools.check(a, "Agent", {"subagent_type": "general-purpose"}))
        # Architect runs git directly on everything except main (root is on dev here)
        for c in ["git merge --no-ff prompt/0001-orders", "git commit -m 'chore: x'", "git rebase dev",
                  "git branch -D work/0002/backend/x", "git switch -c prompt/0009-x dev", "git push origin dev",
                  "git push -u origin prompt/0009-x", "git worktree add .agents/runtime/tmp/x dev",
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
        # identity rewrite for commit-making commands
        self.assertIn("GIT_AUTHOR_NAME=trio-architect", guard_shell.with_architect_identity("git commit -m x", "Bash"))
        self.assertIn("$env:GIT_COMMITTER_NAME='trio-architect'",
                      guard_shell.with_architect_identity("git merge dev", "PowerShell"))
        self.assertIsNone(guard_shell.with_architect_identity("git status", "Bash"))
        payload = json.dumps({"session_id": "abc123", "cwd": str(root), "tool_name": "Bash",
                              "permission_mode": "bypassPermissions", "tool_input": {"command": "git commit -m x"}})
        r = run([PY, str(SCRIPTS / "guard_shell.py")], root, inp=payload)
        out = json.loads(r.stdout)["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "allow")
        self.assertTrue(out["updatedInput"]["command"].startswith("export GIT_AUTHOR_NAME=trio-architect"))
        # conflict resolution: Architect may edit an unmerged file it does not own, only during the merge
        env = T.trio_identity("architect")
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


class SkillTextTests(unittest.TestCase):
    def test_worker_protocol_includes_record_formats(self):
        import session_context
        txt = session_context.protocol_text()
        self.assertIn("## 1. One writer per path", txt)
        self.assertIn("## Record formats", txt)
        for needle in ("id: be-0042", '"state": "DONE"', "Kind: request"):
            self.assertIn(needle, txt)


if __name__ == "__main__":
    unittest.main()
