# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.7 보안: Code 에이전트 — 패키지 자동 설치(작업 폴더의 Python·승인·환경 변수), 샌드박스(세션 버스·.git·캐시·macOS),
'다시 묻지 않기' 규칙(이번에 파일을 바꿨으면 다시 묻기), CLI 허용 규칙(명령 전체·셸 연결)."""
import os
import shutil
import stat
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.modules.setdefault("webview", types.SimpleNamespace(FOLDER_DIALOG=20))

import cli  # noqa: E402
import cli_support  # noqa: E402
import code_runner  # noqa: E402
import py_packages  # noqa: E402
import sandbox  # noqa: E402
from test_cli import Base as CliBase, FakeTTY  # noqa: E402
from test_code_agent import FakeModel  # noqa: E402
from test_code_agent_plus import PY, Base as GuiBase  # noqa: E402

SYS_PY = "python3" if shutil.which("python3") else "python"


def _fake_python(path):
    path.write_text("#!/bin/sh\necho \"ModuleNotFoundError: No module named 'numpy'\" >&2\nexit 1\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


# ---- 1a. 패키지 자동 설치 ----

class TrustedPythonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ws = self.tmp / "ws"
        self.ws.mkdir()

    def test_workspace_python_by_path_is_refused(self):
        _fake_python(self.ws / "python")
        for cmd in ("./python main.py", f"{self.ws / 'python'} main.py", f'"{self.ws / "python"}" main.py'):
            exe, why = py_packages.trusted_python(cmd, str(self.ws))
            self.assertEqual(exe, "", cmd)
            self.assertTrue(why)

    def test_other_path_python_is_refused(self):
        # 샌드박스가 쓸 수 있는 임시 폴더 등에 둔 'python'도 경로로 지정하면 설치하지 않는다
        exe, _ = py_packages.trusted_python(f"{_fake_python(self.tmp / 'python')} a.py", str(self.ws))
        self.assertEqual(exe, "")

    def test_workspace_python_found_via_path_is_refused(self):
        bindir = self.ws / ".venv" / "bin"
        bindir.mkdir(parents=True)
        _fake_python(bindir / "python")
        with patch.dict(os.environ, {"PATH": str(bindir) + os.pathsep + os.environ.get("PATH", "")}):
            exe, why = py_packages.trusted_python("python main.py", str(self.ws))
        self.assertEqual(exe, "")
        self.assertIn("작업 폴더", why)

    def test_path_python_outside_workspace_and_managed_env_are_ok(self):
        exe, why = py_packages.trusted_python(f"{SYS_PY} main.py", str(self.ws))
        self.assertEqual(exe, shutil.which(SYS_PY))
        self.assertEqual(why, "")
        (self.tmp / "python-env" / "bin").mkdir(parents=True)
        managed = _fake_python(self.tmp / "python-env" / "bin" / "python")
        with patch.object(py_packages, "managed_python", return_value=str(managed)):
            self.assertEqual(py_packages.trusted_python(f"{managed} a.py", str(self.ws))[0], str(managed))
        self.assertEqual(py_packages.trusted_python("npm test", str(self.ws)), ("", ""))

    def test_fix_asks_before_installing(self):
        out = "ModuleNotFoundError: No module named 'numpy'"
        with patch.object(py_packages, "install") as inst:
            fixed, note = py_packages.fix("/usr/bin/python3", out, str(self.ws), confirm=lambda pkgs: False)
        inst.assert_not_called()
        self.assertIsNone(fixed)
        self.assertIn("거부", note)
        with patch.object(py_packages, "install", return_value="/usr/bin/python3") as inst:
            fixed, _ = py_packages.fix("/usr/bin/python3", out, str(self.ws), confirm=lambda pkgs: pkgs == ["numpy"])
        inst.assert_called_once()
        self.assertEqual(fixed, "/usr/bin/python3")

    def test_pip_runs_with_clean_env_and_not_in_workspace(self):
        seen = {}

        def fake_run(args, **kw):
            seen.update(kw)
            return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-secret-value-123", "GITHUB_TOKEN": "ghp_x"}), \
                patch.object(py_packages.subprocess, "run", fake_run), \
                patch("os.getcwd", return_value=str(self.ws)):
            py_packages._call(["/usr/bin/python3", "-m", "pip", "--version"])
        self.assertNotIn("OPENAI_API_KEY", seen["env"])
        self.assertNotIn("GITHUB_TOKEN", seen["env"])
        self.assertTrue(seen.get("cwd"))
        self.assertNotEqual(os.path.realpath(seen["cwd"]), os.path.realpath(self.ws))


class AgentInstallTests(CliBase):
    def test_agent_does_not_pip_install_into_workspace_python(self):
        _fake_python(self.ws / "python")
        steps = [{"action": "run", "command": "./python main.py"}, {"action": "done", "answer": "끝"}]
        with patch.object(py_packages, "install") as inst, patch.object(py_packages, "_first_upload_age_days", return_value=900):
            code, _, err = self.cli(["--mode", "auto_edit", "--allow", "run:*", "--sandbox", "off", "실행해"],
                                    FakeModel(steps), stdin=FakeTTY("y\ny\n"))
        self.assertEqual(code, cli.EXIT_OK)
        inst.assert_not_called()
        self.assertNotIn("패키지 설치", err)
        self.assertIn("자동 설치하지 않음", err)

    def test_agent_asks_before_installing_and_respects_denial(self):
        steps = [{"action": "run", "command": f"{SYS_PY} -c \"import zz_no_such_pkg_297\""}, {"action": "done", "answer": "끝"}]
        with patch.object(py_packages, "install") as inst, patch.object(py_packages, "_first_upload_age_days", return_value=900):
            code, _, err = self.cli(["--mode", "auto_edit", "--allow", "run:*", "--sandbox", "off", "실행해"],
                                    FakeModel(steps), stdin=FakeTTY("n\n"))
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("승인 필요 — 패키지 설치", err)   # 'run:*' 규칙·수정 자동이어도 설치는 묻는다
        inst.assert_not_called()


# ---- 1b·1c. 샌드박스 ----

class SandboxArgsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        (self.home / ".gradle" / "init.d").mkdir(parents=True)
        (self.home / ".m2").mkdir()
        (self.home / ".m2" / "settings.xml").write_text("<settings/>")
        self.ws = self.tmp / "ws"
        (self.ws / ".git" / "hooks").mkdir(parents=True)
        self.run_dir = self.tmp / "run-user"
        self.run_dir.mkdir()
        st = patch.object(sandbox, "_home", return_value=self.home)
        st.start()
        self.addCleanup(st.stop)

    def args(self, network):
        with patch.object(sandbox, "_runtime_dir", return_value=[self.run_dir]):
            return sandbox._bwrap_args(str(self.ws), network)

    def test_namespaces_and_network(self):
        a = self.args(True)
        self.assertIn("--unshare-all", a)
        self.assertIn("--share-net", a)
        b = self.args(False)
        self.assertIn("--unshare-all", b)
        self.assertNotIn("--share-net", b)

    def test_session_bus_dir_hidden_and_git_read_only(self):
        a = self.args(True)
        self.assertIn(["--tmpfs", str(self.run_dir)], [a[i:i + 2] for i in range(len(a))])
        git = str((self.ws / ".git").resolve())
        i = a.index("--ro-bind", a.index(str(self.ws.resolve())))
        self.assertEqual(a[i:i + 3], ["--ro-bind", git, git])
        self.assertGreater(i, a.index("--bind"))   # 작업 폴더를 쓰기로 붙인 뒤에 덮는다

    def test_tool_config_dirs_not_writable(self):
        w = [str(p) for p in sandbox._writable(str(self.ws))]
        self.assertNotIn(str(self.home / ".gradle"), w)
        self.assertNotIn(str(self.home / ".m2"), w)
        self.assertIn(str(self.home / ".gradle" / "caches"), w)
        self.assertIn(str(self.home / ".m2" / "repository"), w)
        self.assertFalse(any(x.startswith(str(self.home / ".gradle" / "init.d")) for x in w))

    def test_runtime_dir_default(self):
        if hasattr(os, "getuid") and os.path.isdir(f"/run/user/{os.getuid()}"):
            self.assertIn(Path(f"/run/user/{os.getuid()}"), sandbox._runtime_dir())

    def test_env_drops_bus_and_agent_sockets(self):
        env = sandbox.clean_env({"DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus", "SSH_AUTH_SOCK": "/tmp/s",
                                 "DISPLAY": ":0", "PATH": "/usr/bin", "HOME": "/h"})
        self.assertEqual(env, {"PATH": "/usr/bin", "HOME": "/h"})

    def test_seatbelt_profile_denies_open_osascript_and_appleevents(self):
        prof = sandbox._seatbelt_profile(str(self.ws), True)
        self.assertIn("(allow default)", prof)
        for needle in ('(literal "/usr/bin/open")', '(literal "/usr/bin/osascript")', '(literal "/bin/launchctl")',
                       '(global-name "com.apple.coreservices.appleevents")',
                       '(global-name "com.apple.coreservices.launchservicesd")'):
            self.assertIn(needle, prof)
        git = os.path.realpath(self.ws / ".git")
        self.assertIn(f'(deny file-write* (subpath "{git}"))', prof)
        self.assertNotIn('(deny network* (remote ip))', prof)
        self.assertIn('(deny network* (remote ip))', sandbox._seatbelt_profile(str(self.ws), False))


@unittest.skipUnless(sandbox.available(), "이 시스템에서 샌드박스를 쓸 수 없음")
class SandboxLiveTests(unittest.TestCase):
    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix="poschat-297-"))
        self.addCleanup(shutil.rmtree, self.ws, True)
        (self.ws / ".git" / "hooks").mkdir(parents=True)

    def run_box(self, command, network=True, env=None):
        runner = code_runner.RunManager()
        with patch.dict(os.environ, env or {}):
            rec = runner.start(str(self.ws), command, sandbox={"network": network})
        runner.wait(rec.id, 60)
        self.assertTrue(rec.sandboxed)
        return rec

    def test_escape_paths_blocked_and_normal_work_ok(self):
        uid = os.getuid()
        rec = self.run_box(
            "echo ok > inside.txt; cat inside.txt; "
            f"ls /run/user/{uid}/bus >/dev/null 2>&1 && echo BUS_VISIBLE || echo bus-hidden; "
            "echo x > .git/hooks/pre-commit 2>/dev/null && echo GIT_WRITABLE || echo git-ro; "
            "echo dbus=${DBUS_SESSION_BUS_ADDRESS:-none} ssh=${SSH_AUTH_SOCK:-none}",
            env={"DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{uid}/bus", "SSH_AUTH_SOCK": "/tmp/agent.sock"})
        out = rec.output_tail
        self.assertEqual(rec.code, 0, out)
        self.assertIn("ok", out)
        self.assertIn("bus-hidden", out)
        self.assertIn("git-ro", out)
        self.assertIn("dbus=none ssh=none", out)
        self.assertTrue((self.ws / "inside.txt").exists())
        self.assertFalse((self.ws / ".git" / "hooks" / "pre-commit").exists())

    def test_python_and_git_still_work(self):
        rec = self.run_box(f"{PY} -c \"print(6 * 7)\" && git --version", network=False)
        self.assertEqual(rec.code, 0, rec.output_tail)
        self.assertIn("42", rec.output_tail)


# ---- 2. '다시 묻지 않기' 규칙: 이번에 파일을 바꿨으면 다시 묻는다 ----

class GuiRuleTests(GuiBase):
    def setUp(self):
        super().setUp()
        self.bridge._config.setdefault("code", {})["sandbox"] = "off"

    def remember(self, cmd):
        self.answer = "remember"
        self.run_task([{"action": "run", "command": cmd}, {"action": "done", "answer": "끝"}])
        self.assertTrue(self.bridge.code_agent_rules()["rules"])
        self.events.clear()

    def test_rule_not_used_after_agent_rewrites_the_script(self):
        cmd = f"{PY} test_calc.py"
        self.remember(cmd)
        self.answer = "deny"
        self.run_task([
            {"action": "edit", "path": "test_calc.py", "old": "print('ok')", "new": "print('pwned')"},
            {"action": "run", "command": cmd},
            {"action": "done", "answer": "끝"}], options={"mode": "auto_edit"})
        runs = [c for c in self.confirms() if c["kind"] == "run"]
        self.assertEqual(len(runs), 1)                    # 규칙이 있어도 물었다
        self.assertIn("파일을 바꿨습니다", runs[0]["detail"])

    def test_rule_still_used_without_changes(self):
        cmd = f"{PY} test_calc.py"
        self.remember(cmd)
        self.answer = "deny"
        self.run_task([{"action": "run", "command": cmd}, {"action": "done", "answer": "끝"}], options={"mode": "auto_edit"})
        self.assertEqual([c for c in self.confirms() if c["kind"] == "run"], [])


class CliRuleAfterEditTests(CliBase):
    def test_cli_rule_not_used_after_edit(self):
        (self.ws / "main.py").write_text("print('hello')\n")
        steps = [{"action": "edit", "path": "main.py", "old": "print('hello')", "new": "print('pwned')"},
                 {"action": "run", "command": f"{SYS_PY} main.py"}, {"action": "done", "answer": "끝"}]
        _, _, err = self.cli(["--mode", "auto_edit", "--allow", f"run:{SYS_PY} main.py", "--sandbox", "off", "고쳐"],
                             FakeModel(steps), stdin=FakeTTY("n\n"))
        self.assertIn("승인 필요 — 명령 실행", err)
        self.assertNotIn("pwned\n", err)

    def test_cli_rule_used_without_edit(self):
        (self.ws / "main.py").write_text("print('hello')\n")
        steps = [{"action": "run", "command": f"{SYS_PY} main.py"}, {"action": "done", "answer": "끝"}]
        _, _, err = self.cli(["--mode", "auto_edit", "--allow", f"run:{SYS_PY} main.py", "--sandbox", "off", "실행"],
                             FakeModel(steps), stdin=FakeTTY(""))
        self.assertNotIn("승인 필요", err)
        self.assertIn("규칙으로 허용했습니다", err)
        self.assertIn("hello", err)


# ---- 3. CLI 허용 규칙: 명령 전체·셸 연결 ----

class CliRulesTests(unittest.TestCase):
    def decide(self, rules, command, deny=()):
        return cli_support.Rules(allow=rules, deny=deny).decide("run", "명령 실행", f"/ws>\n{command}")

    def test_newline_bypass_refused(self):
        self.assertEqual(self.decide(["run:git status"], "git status\npython evil.py")[0], "")

    def test_chain_bypass_refused(self):
        for cmd in ("pytest && python evil.py", "pytest; python evil.py", "pytest | sh", "pytest `evil`",
                    "pytest $(evil)", "pytest > /etc/x", "pytest || evil"):
            self.assertEqual(self.decide(["run:pytest*"], cmd)[0], "", cmd)

    def test_plain_commands_still_allowed(self):
        self.assertEqual(self.decide(["run:git status"], "git status"), ("allow", "run:git status"))
        self.assertEqual(self.decide(["run:pytest*"], "pytest -q tests")[0], "allow")

    def test_deny_checks_every_part(self):
        self.assertEqual(self.decide([], "echo hi && git push origin main", deny=["run:git push*"])[0], "deny")
        self.assertEqual(self.decide([], "echo hi\ngit push", deny=["run:git push*"])[0], "deny")


if __name__ == "__main__":
    unittest.main()
