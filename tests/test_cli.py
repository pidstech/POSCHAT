# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""POSCHAT CLI(2.4): 한 번 실행·파이프 입력·채팅 스트리밍·승인(y/a/n, 터미널 없음)·권한 모드·슬래시 명령·키 없음."""
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent  # noqa: E402
import cli  # noqa: E402
import storage  # noqa: E402
from support import isolated_app_dir, preserved_hooks  # noqa: E402
from test_code_agent import FakeModel  # noqa: E402

PY = f'"{sys.executable}"'


class FakeTTY(io.StringIO):
    """터미널처럼 보이는 입력(승인 답을 미리 넣어 둔다)."""

    def isatty(self):
        return True


class ChatModel:
    """채팅 답을 조금씩 스트리밍한다."""

    def __init__(self, reply):
        self.reply = reply
        self.prompts = []

    def __call__(self, api_key, prompt, on_delta=None, **kwargs):
        self.prompts.append(prompt)
        if on_delta:
            for i in range(1, len(self.reply) + 1, 3):
                on_delta(self.reply[:i])
        return self.reply


class Base(unittest.TestCase):
    def setUp(self):
        self.hooks = preserved_hooks()
        self.hooks.__enter__()
        self.addCleanup(self.hooks.__exit__, None, None, None)
        self.iso = isolated_app_dir()
        self.root = self.iso.__enter__()
        self.addCleanup(self.iso.__exit__, None, None, None)
        storage.ensure_dirs()
        cfg = storage.load_config()
        cfg["api_key"] = "test-key"
        storage.save_config(cfg)
        self.ws = self.root / "ws"
        self.ws.mkdir()
        (self.ws / "calc.py").write_text("def add(a, b):\n    return a - b\n")
        self.env = patch.dict("os.environ", {"POSTECH_GENAI_API_KEY": "", "NO_COLOR": "1"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def cli(self, argv, model, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(agent, "ask", model):
            code = cli.main(["-C", str(self.ws), "--no-color", *argv], stdin=stdin or FakeTTY(""), stdout=out, stderr=err)
        return code, out.getvalue(), err.getvalue()


class OneShotTests(Base):
    def test_agent_answer_goes_to_stdout_and_steps_to_stderr(self):
        code, out, err = self.cli(["calc.py 봐줘"], FakeModel([
            {"action": "read", "path": "calc.py"},
            {"action": "done", "answer": "add가 빼기를 합니다."}]))
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(out, "add가 빼기를 합니다.\n")
        self.assertIn("calc.py", err)
        self.assertNotIn("add가 빼기를", err)

    def test_chat_streams_without_server_comments(self):
        model = ChatModel("안녕하세요. 반갑습니다.<!-- tools: none -->")
        code, out, _ = self.cli(["--chat", "안녕"], model)
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(out, "안녕하세요. 반갑습니다.\n")

    def test_piped_input_is_attached_to_the_question(self):
        model = ChatModel("fix: 덧셈 고침")
        code, out, _ = self.cli(["--chat", "커밋 메시지 써줘"], model, stdin=io.StringIO("-return a - b\n+return a + b\n"))
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("커밋 메시지 써줘\n\n[입력]\n-return a - b\n+return a + b", model.prompts[0])
        self.assertEqual(out, "fix: 덧셈 고침\n")

    def test_missing_key_is_a_usage_error_with_guidance(self):
        cfg = storage.load_config()
        cfg["api_key"] = ""
        storage.save_config(cfg)
        code, out, err = self.cli(["안녕"], ChatModel("x"))
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(out, "")
        self.assertIn("POSTECH_GENAI_API_KEY", err)

    def test_unknown_model_is_rejected(self):
        code, _, err = self.cli(["-m", "no-such-model", "안녕"], ChatModel("x"))
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("no-such-model", err)

    def test_missing_workspace(self):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(["-C", str(self.root / "nope"), "안녕"], stdin=FakeTTY(""), stdout=out, stderr=err)
        self.assertEqual(code, cli.EXIT_USAGE)

    def test_no_question_and_no_terminal(self):
        code, _, err = self.cli([], ChatModel("x"), stdin=io.StringIO(""))
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("질문이 없습니다", err)


class ApprovalTests(Base):
    EDIT = {"action": "edit", "path": "calc.py", "old": "return a - b", "new": "return a + b"}

    def steps(self):
        return [{"action": "read", "path": "calc.py"}, dict(self.EDIT), {"action": "done", "answer": "고쳤습니다"}]

    def test_yes_applies_the_edit_and_shows_the_diff(self):
        code, _, err = self.cli(["고쳐줘"], FakeModel(self.steps()), stdin=FakeTTY("y\n"))
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("return a + b", (self.ws / "calc.py").read_text())
        self.assertIn("승인 필요", err)
        self.assertEqual(err.count("+    return a + b"), 1)   # 승인 때 보인 diff를 적용 단계에서 다시 보이지 않는다

    def test_no_keeps_the_file(self):
        self.cli(["고쳐줘"], FakeModel(self.steps()), stdin=FakeTTY("n\n"))
        self.assertIn("return a - b", (self.ws / "calc.py").read_text())

    def test_plan_mode_never_edits_or_asks(self):
        code, _, err = self.cli(["--mode", "plan", "고쳐줘"], FakeModel(self.steps()), stdin=FakeTTY(""))
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("return a - b", (self.ws / "calc.py").read_text())
        self.assertNotIn("승인 필요", err)

    def test_auto_edit_applies_edits_but_asks_for_commands(self):
        steps = self.steps()[:2] + [{"action": "run", "command": f"{PY} -c \"print('hi')\""},
                                    {"action": "done", "answer": "끝"}]
        code, _, err = self.cli(["--mode", "auto_edit", "고쳐줘"], FakeModel(steps), stdin=FakeTTY("n\n"))
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("return a + b", (self.ws / "calc.py").read_text())
        self.assertEqual(err.count("승인 필요"), 1)
        self.assertIn("명령 실행", err)

    def test_command_output_streams_once(self):
        # 명령 글에는 'hello' + '-cli'로 나눠 써서, 출력(hello-cli)만 센다
        steps = [{"action": "run", "command": f"{PY} -c \"print('hello' + '-cli')\""}, {"action": "done", "answer": "끝"}]
        code, _, err = self.cli(["실행해줘"], FakeModel(steps), stdin=FakeTTY("y\n"))
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(err.count("hello-cli"), 1)

    def test_session_allow_skips_later_questions(self):
        session = cli.Session(storage.load_config(), self.ws, printer=cli.Printer(io.StringIO(), io.StringIO(), color=False),
                              asker=None)
        self.addCleanup(session.close)
        session.asker = cli.Asker(FakeTTY("a\n"), session.printer)
        steps = [dict(self.EDIT), {"action": "edit", "path": "calc.py", "old": "def add", "new": "def plus"},
                 {"action": "done", "answer": "끝"}]
        with patch.object(agent, "ask", FakeModel(steps)):
            session.run("고쳐줘")
        self.assertEqual(session.session_allow, {"edit"})
        self.assertEqual((self.ws / "calc.py").read_text(), "def plus(a, b):\n    return a + b\n")
        self.assertEqual(session.printer.err.getvalue().count("승인 필요"), 1)

    def test_without_a_terminal_changes_are_denied(self):
        err = io.StringIO()
        session = cli.Session(storage.load_config(), self.ws, printer=cli.Printer(io.StringIO(), err, color=False))
        self.addCleanup(session.close)
        session.asker._opened, session.asker._tty = True, None   # /dev/tty도 없다
        session.asker.stdin = io.StringIO("")
        with patch.object(agent, "ask", FakeModel(self.steps())):
            session.run("고쳐줘")
        self.assertIn("return a - b", (self.ws / "calc.py").read_text())
        self.assertIn("터미널이 없어", err.getvalue())

    def test_history_carries_to_the_next_turn(self):
        session = cli.Session(storage.load_config(), self.ws, chat_only=True,
                              printer=cli.Printer(io.StringIO(), io.StringIO(), color=False))
        with patch.object(agent, "ask", ChatModel("첫 답")):
            session.run("첫 질문")
        model = ChatModel("둘째 답")
        with patch.object(agent, "ask", model):
            session.run("둘째 질문")
        self.assertIn("첫 질문", model.prompts[0])
        self.assertEqual(len(session.history), 4)

    def test_mcp_manager_lives_for_the_session(self):
        session = cli.Session(storage.load_config(), self.ws, printer=cli.Printer(io.StringIO(), io.StringIO(), color=False))
        first = session.mcp_manager()
        self.assertIs(session.mcp_manager(), first)
        session.close()
        self.assertIsNone(session._mcp)


class CommandTests(Base):
    def session(self):
        out, err = io.StringIO(), io.StringIO()
        return cli.Session(storage.load_config(), self.ws, printer=cli.Printer(out, err, color=False)), err

    def test_exit_help_clear(self):
        s, err = self.session()
        self.assertEqual(cli.handle_command(s, "/exit")[0], "exit")
        cli.handle_command(s, "/help")
        self.assertIn("/model", err.getvalue())
        s.history.append({"role": "user", "content": "x"})
        cli.handle_command(s, "/clear")
        self.assertEqual(s.history, [])

    def test_mode_and_chat_switch(self):
        s, err = self.session()
        cli.handle_command(s, "/mode auto_edit")
        self.assertEqual(s.mode, "auto_edit")
        cli.handle_command(s, "/mode yolo")
        self.assertEqual(s.mode, "auto_edit")
        cli.handle_command(s, "/chat")
        self.assertTrue(s.chat_only)
        cli.handle_command(s, "/agent")
        self.assertFalse(s.chat_only)

    def test_model_list_and_switch(self):
        s, err = self.session()
        models = s._models(s._mode())
        cli.handle_command(s, "/model")
        self.assertIn(models[0][0], err.getvalue())
        target = models[-1][0]
        cli.handle_command(s, f"/model {target}")
        self.assertEqual(s.current_model(), target)
        cli.handle_command(s, "/model nope")
        self.assertEqual(s.current_model(), target)

    def test_skill_command_forces_the_skill(self):
        skill_dir = self.ws / "skills" / "greet"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\nname: greet\ndescription: 인사하기\n---\n공손하게 인사한다.\n")
        s, err = self.session()
        cli.handle_command(s, "/skills")
        self.assertIn("/greet", err.getvalue())
        action, task, skill = cli.handle_command(s, "/greet 교수님께")
        self.assertEqual((action, task, skill.name), ("run", "교수님께", "greet"))

    def test_init_needs_agent_mode(self):
        s, err = self.session()
        self.assertEqual(cli.handle_command(s, "/init")[0], "run")
        s.chat_only = True
        self.assertEqual(cli.handle_command(s, "/init")[0], "handled")

    def test_unknown_command(self):
        s, err = self.session()
        self.assertEqual(cli.handle_command(s, "/nope")[0], "handled")
        self.assertIn("알 수 없는", err.getvalue())

    def test_memory_and_mcp(self):
        s, err = self.session()
        cli.handle_command(s, "/memory")
        cli.handle_command(s, "/mcp")
        self.assertIn("mcp.json", err.getvalue())


if __name__ == "__main__":
    unittest.main()
