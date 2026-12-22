# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9: 패키지 자동 설치, 명령 샌드박스, 훅, 하위 에이전트, CLI 평가 세트, 대화마다 작업 폴더, AI 커서."""
import contextlib
import io
import json
import shutil
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import cli  # noqa: E402
import code_runner  # noqa: E402
import desktop_agent  # noqa: E402
import hooks as hooks_mod  # noqa: E402
import py_packages  # noqa: E402
import sandbox  # noqa: E402
import storage  # noqa: E402
from test_cli import PY, Base, FakeTTY  # noqa: E402
from test_code_agent import FakeModel  # noqa: E402
from test_desktop_agent import FakeDesktop  # noqa: E402

EDIT = {"action": "edit", "path": "calc.py", "old": "return a - b", "new": "return a + b"}


def _py(code):
    return f'{PY} -c "{code}"'


class PackageTests(unittest.TestCase):
    def test_missing_modules_and_plan(self):
        out = ("Traceback\nModuleNotFoundError: No module named 'cv2'\n"
               "ModuleNotFoundError: No module named 'sklearn.linear_model'\nImportError: No module named yaml\n"
               "ModuleNotFoundError: No module named 'json'\nModuleNotFoundError: No module named 'mylocal'\n"
               "ModuleNotFoundError: No module named 'totally_new_pkg'")
        self.assertEqual(py_packages.missing_modules(out), ["cv2", "sklearn", "yaml", "json", "mylocal", "totally_new_pkg"])
        ws = Path(self.id().replace(".", "_"))
        with contextlib.ExitStack() as st:
            tmp = Path(st.enter_context(__import__("tempfile").TemporaryDirectory()))
            (tmp / "mylocal.py").write_text("")
            st.enter_context(patch.object(py_packages, "_first_upload_age_days", return_value=5))
            install, skipped = py_packages.plan(out, tmp)
        self.assertEqual(install, ["opencv-python", "scikit-learn", "PyYAML"])
        why = dict(skipped)
        self.assertIn("표준 라이브러리", why["json"])
        self.assertIn("작업 폴더", why["mylocal"])
        self.assertIn("5일", why["totally_new_pkg"])      # 갓 올라온 이름은 설치하지 않는다(지어낸 이름 노림)
        del ws

    def test_vet_unknown_names(self):
        with patch.object(py_packages, "_first_upload_age_days", return_value=None):
            self.assertFalse(py_packages.vet("no-such-pkg-xyz")[0])
        with patch.object(py_packages, "_first_upload_age_days", return_value=900):
            self.assertTrue(py_packages.vet("oldpkg")[0])
        self.assertFalse(py_packages.vet("bad name; rm")[0])
        self.assertTrue(py_packages.vet("numpy")[0])

    def test_python_of(self):
        self.assertEqual(py_packages.python_of(f'"{sys.executable}" train.py'), sys.executable)
        self.assertIsNone(py_packages.python_of("npm test"))
        self.assertIsNone(py_packages.python_of("pytest -q"))
        self.assertTrue(py_packages.python_of("python3 a.py") in (None, shutil.which("python3")))

    def test_install_moves_to_managed_env_when_externally_managed(self):
        calls = []

        def fake_call(args, timeout=0):
            calls.append(args)
            if args[1:3] == ["-m", "venv"]:
                return 0, ""
            if args[0] == "/sys/python":
                return 1, "error: externally-managed-environment"
            return 0, "Successfully installed"
        with patch.object(py_packages, "_call", fake_call), patch.object(py_packages, "managed_python",
                                                                          side_effect=["", "/managed/python", "/managed/python"]):
            target = py_packages.install("/sys/python", ["numpy"])
        self.assertEqual(target, "/managed/python")
        self.assertEqual(calls[-1][:4], ["/managed/python", "-m", "pip", "install"])


class CodeAgentInstallTests(Base):
    def test_missing_module_is_installed_and_rerun(self):
        def fake_fix(python, output, cwd=None, notify=None, confirm=None):
            if confirm is not None and not confirm(["zzpkgx"]):   # 2.9.7: 설치 전에 묻는다
                return None, "거부"
            (Path(cwd) / "zzpkgx.py").write_text("VALUE = 7\n")   # 설치한 셈
            return python, "패키지를 자동으로 설치했습니다: zzpkgx"
        # 2.9.7: PATH에서 찾은 python만 자동 설치 대상(경로로 지정한 Python은 안 됨)
        py = "python3" if shutil.which("python3") else "python"
        steps = [{"action": "run", "command": f'{py} -c "print(__import__(\'zzpkgx\').VALUE)"'},
                 {"action": "done", "answer": "끝"}]
        model = FakeModel(steps)
        with patch.object(py_packages, "fix", fake_fix):
            code, _, err = self.cli(["--mode", "auto_edit", "--allow", "run:*", "--sandbox", "off", "실행해"], model,
                                    stdin=FakeTTY("y\n"))
        self.assertIn("패키지 설치", err)
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("자동으로 설치했습니다", err)
        self.assertIn("다시 실행했습니다", model.prompts[-1])
        self.assertIn("\n7", model.prompts[-1])


@unittest.skipUnless(sandbox.available(), "이 시스템에서 샌드박스를 쓸 수 없음")
class SandboxTests(Base):
    def test_writes_only_inside_workspace(self):
        outside = Path.home() / f".poschat-sbx-test-{time.time_ns()}"
        self.addCleanup(lambda: outside.unlink(missing_ok=True))
        runner = code_runner.RunManager()
        rec = runner.start(str(self.ws), f"echo hi > inside.txt; echo no > '{outside}'; true", sandbox={"network": False})
        runner.wait(rec.id, 30)
        self.assertTrue(rec.sandboxed)
        self.assertTrue((self.ws / "inside.txt").exists())
        self.assertFalse(outside.exists())

    def test_secret_dirs_hidden(self):
        app = storage.APP_DIR
        (app / "secret.txt").write_text("TOPSECRET")
        session = storage.session_dir("t1")          # 대화 전용 폴더는 앱 데이터 폴더 안에 있다
        (session / "mine.txt").write_text("MINE")
        runner = code_runner.RunManager()
        rec = runner.start(str(session), f"cat '{app / 'secret.txt'}' || echo hidden; cat mine.txt; echo ok > new.txt",
                           sandbox={"network": True})
        runner.wait(rec.id, 30)
        self.assertNotIn("TOPSECRET", rec.output_tail)
        self.assertIn("MINE", rec.output_tail)
        self.assertTrue((session / "new.txt").exists())

    def test_auto_edit_runs_safe_commands_without_asking(self):
        (self.ws / "hello.py").write_text("print(40 + 2)\n")
        steps = [{"action": "run", "command": f"{PY} hello.py"}, {"action": "done", "answer": "끝"}]
        code, _, err = self.cli(["--mode", "auto_edit", "--sandbox", "auto", "실행해"], FakeModel(steps), stdin=FakeTTY(""))
        self.assertEqual(code, cli.EXIT_OK)
        self.assertNotIn("승인 필요", err)
        self.assertIn("샌드박스", err)
        self.assertIn("42", err)

    def test_sandbox_off_still_asks(self):
        steps = [{"action": "run", "command": _py("print(1)")}, {"action": "done", "answer": "끝"}]
        _, _, err = self.cli(["--mode", "auto_edit", "--sandbox", "off", "실행해"], FakeModel(steps), stdin=FakeTTY("n\n"))
        self.assertIn("승인 필요", err)


class HookTests(Base):
    def settings(self, hooks):
        (storage.APP_DIR / "cli_settings.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")

    def test_parse_errors(self):
        with self.assertRaises(ValueError):
            hooks_mod.parse({"Nope": []})
        with self.assertRaises(ValueError):
            hooks_mod.parse({"PreToolUse": [{"matcher": "("}]})
        self.assertEqual(hooks_mod.parse({"Stop": {"command": "x"}})["Stop"][0]["matcher"], "*")

    def test_pre_hook_blocks_edit(self):
        self.settings({"PreToolUse": [{"matcher": "edit|multi_edit",
                                       "command": _py("import sys,json; d=json.load(sys.stdin); sys.stderr.write('calc 금지 '+d['args']['path']); sys.exit(2)")}]})
        model = FakeModel([EDIT, {"action": "done", "answer": "끝"}])
        code, _, err = self.cli(["--mode", "auto_edit", "고쳐"], model)
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("return a - b", (self.ws / "calc.py").read_text())
        self.assertIn("calc 금지 calc.py", model.prompts[-1])
        self.assertIn("훅이 edit 단계를 막았습니다", err)

    def test_post_hook_feedback_and_prompt_context(self):
        self.settings({"PostToolUse": [{"matcher": "edit", "command": _py("import sys; sys.stderr.write('lint: 세미콜론'); sys.exit(2)")}],
                       "UserPromptSubmit": [{"command": _py("print('브랜치 main')")}]})
        model = FakeModel([EDIT, {"action": "done", "answer": "끝"}])
        self.cli(["--mode", "auto_edit", "고쳐"], model)
        self.assertIn("브랜치 main", model.prompts[0])
        self.assertIn("[사용자 훅 피드백", model.prompts[-1])
        self.assertIn("lint: 세미콜론", model.prompts[-1])

    def test_stop_hook_makes_agent_continue_once(self):
        flag = self.root / "stop_flag"
        self.settings({"Stop": [{"command": _py(
            f"import os,sys; p=r'{flag}'; f=os.path.exists(p); open(p,'w').close(); "
            "sys.stderr.write('' if f else '테스트가 실패합니다'); sys.exit(0 if f else 2)")}]})
        model = FakeModel([{"action": "done", "answer": "첫 답"}, EDIT, {"action": "done", "answer": "고친 답"}])
        code, out, err = self.cli(["--mode", "auto_edit", "고쳐"], model)
        self.assertIn("고친 답", out)
        self.assertIn("테스트가 실패합니다", model.prompts[1])
        self.assertIn("return a + b", (self.ws / "calc.py").read_text())

    def test_project_hooks_need_trust(self):
        (self.ws / ".poschat").mkdir()
        (self.ws / ".poschat" / "settings.json").write_text(json.dumps(
            {"hooks": {"UserPromptSubmit": [{"command": _py("print('프로젝트 훅')")}]}}), encoding="utf-8")
        model = FakeModel([{"action": "done", "answer": "끝"}])
        _, _, err = self.cli(["질문"], model, stdin=FakeTTY("n\n"))
        self.assertIn("hook UserPromptSubmit", err)
        self.assertNotIn("프로젝트 훅", model.prompts[0])
        model = FakeModel([{"action": "done", "answer": "끝"}])
        self.cli(["질문"], model, stdin=FakeTTY("y\n"))
        self.assertIn("프로젝트 훅", model.prompts[0])


class SubAgentTests(Base):
    def test_task_runs_read_only_sub_agent(self):
        steps = [{"action": "task", "prompts": ["calc.py의 add를 조사"]},
                 {"action": "read", "path": "calc.py"},
                 EDIT,                                              # 하위 에이전트는 고치지 못한다(계획 모드)
                 {"action": "done", "answer": "add가 빼기를 합니다 (calc.py:2)"},
                 {"action": "done", "answer": "조사 끝"}]
        model = FakeModel(steps)
        code, out, err = self.cli(["--mode", "auto_edit", "조사해"], model)
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("조사 끝", out)
        self.assertIn("return a - b", (self.ws / "calc.py").read_text())
        self.assertIn("🧭 task", err)
        self.assertIn("↳", err)
        self.assertIn("[하위 에이전트 1 결과]\nadd가 빼기를 합니다", model.prompts[-1])

    def test_parallel_sub_agents_with_engine_factory(self):
        import code_agent

        made = []
        agent = code_agent.CodeAgent(api_key="k", workspace=self.ws, agent_mode=True, max_steps=5, history_messages=10,
                                     on_status=lambda t: None, on_tool=lambda s, d: None, confirm=lambda *a: True,
                                     cancelled=lambda: False, mode="auto_edit", make_engine=lambda: made.append(1) or None)

        def fake_ask(key, prompt, **kw):
            return json.dumps({"action": "done", "answer": "결과 " + ("A" if "첫째" in prompt else "B")}, ensure_ascii=False)
        with patch.object(code_agent.Agent, "_ask", lambda self, prompt, **kw: fake_ask("k", prompt)):
            out = agent._tool_task(prompts=["첫째 조사", "둘째 조사"])
        self.assertEqual(len(made), 2)
        self.assertIn("[하위 에이전트 1 결과]\n결과 A", out)
        self.assertIn("[하위 에이전트 2 결과]\n결과 B", out)


class EvalSetTests(unittest.TestCase):
    def test_tasks_are_valid(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
        import cli_eval

        for t in cli_eval.TASKS:
            self.assertFalse(cli_eval.run_task(t, cli_eval.noop_runner)["pass"], t["id"])
            r = cli_eval.run_task(t, cli_eval.solution_runner)
            self.assertTrue(r["pass"], f"{t['id']}: {r['why']}")
        s = cli_eval.summarize([{"pass": True, "seconds": 3, "tools": 4}, {"pass": False, "seconds": 5, "tools": 2}])
        self.assertEqual((s["passed"], s["rate"], s["mean_tools"]), (1, 0.5, 3.0))


class ThreadFolderTests(Base):
    def test_each_thread_gets_own_folder(self):
        import main

        b = main.Bridge()
        a, c = storage.new_thread(), storage.new_thread()
        self.assertEqual(b._thread_workspace(a), "")             # 작업 폴더를 고른 적 없으면 예전처럼 일반 대화
        self.assertEqual(b.thread_workspace_info(a["id"])["mode"], "none")
        b._config["workspace"] = str(self.ws)
        pa, pc = b._thread_workspace(a), b._thread_workspace(c)
        self.assertNotEqual(pa, pc)
        self.assertTrue(storage.is_session_dir(pa))
        self.assertEqual(Path(pa).parent, storage.SESSIONS_DIR)
        info = b.thread_workspace_info(a["id"])
        self.assertEqual(info["mode"], "session")
        # 내 작업 폴더로 바꾸기
        info = b.set_thread_workspace(a["id"], "folder")
        self.assertEqual((info["mode"], info["path"]), ("folder", str(self.ws)))
        self.assertEqual(b.set_thread_workspace(a["id"], "session")["mode"], "session")
        # 2.9 전 대화(방식 없음)는 예전처럼 사이드바의 작업 폴더
        old = storage.new_thread()
        old.pop("workspace_mode")
        self.assertEqual(b._thread_workspace(old), str(self.ws))
        # 지우면 폴더도 지운다
        storage.session_dir(c["id"])
        (Path(pc) / "out.txt").write_text("x")
        storage.delete_thread(c["id"])
        self.assertFalse(Path(pc).exists())
        with self.assertRaises(ValueError):
            storage.session_dir("../evil")


class AiCursorTests(unittest.TestCase):
    def test_agent_uses_ai_cursor_and_borrows_system_cursor(self):
        class Desk(FakeDesktop):
            def show_ai_cursor(self):
                self.calls.append(("show_ai",))

            def hide_ai_cursor(self):
                self.calls.append(("hide_ai",))

            def hover(self, x, y):
                self.calls.append(("hover", x, y))

            def borrow(self):
                desk = self

                class B:
                    def __enter__(self):
                        desk.calls.append(("borrow",))

                    def __exit__(self, *a):
                        desk.calls.append(("return",))
                return B()

        d = Desk()
        ag = desktop_agent.DesktopAgent(d)
        with patch.object(desktop_agent, "SETTLE", 0), patch.object(ag, "_settle", lambda *a: None):
            ag.start(hide_app=False)
            ag.capture()
            ag.move(10, 10)
            ag.drag(1, 1, 5, 5)
            ag.finish()
        names = [c[0] for c in d.calls]
        self.assertIn("show_ai", names)
        self.assertIn("hover", names)
        self.assertNotIn("move", names[:names.index("borrow")])     # 옮기기는 사용자 커서를 쓰지 않는다
        self.assertLess(names.index("borrow"), names.index("button"))
        self.assertEqual(names[names.index("hide_ai") - 1], "stop_watch")
        self.assertEqual(names.count("borrow"), names.count("return"))


if __name__ == "__main__":
    unittest.main()
