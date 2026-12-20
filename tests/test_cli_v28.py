# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""POSCHAT CLI 2.8: 세션 저장·이어 하기, 권한 규칙·프로젝트 설정 신뢰, @파일, JSON 출력, /compact·/status·/diff, 자동완성, AGENTS.md."""
import io
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent  # noqa: E402
import cli  # noqa: E402
import cli_support  # noqa: E402
import storage  # noqa: E402
from test_cli import PY, Base, ChatModel, FakeTTY  # noqa: E402
from test_code_agent import FakeModel  # noqa: E402

EDIT = {"action": "edit", "path": "calc.py", "old": "return a - b", "new": "return a + b"}


class SessionTests(Base):
    def test_saved_and_continued(self):
        code, out, _ = self.cli(["--chat", "첫 질문"], ChatModel("첫 답"))
        self.assertEqual(code, cli.EXIT_OK)
        saved = cli_support.SessionStore().latest(str(self.ws.resolve()))
        self.assertEqual(saved["title"], "첫 질문")
        self.assertEqual(len(saved["history"]), 2)
        model = ChatModel("둘째 답")
        code, _, err = self.cli(["--chat", "-c", "이어서"], model)
        self.assertIn("이어 합니다", err)
        self.assertIn("첫 질문", model.prompts[0])
        again = cli_support.SessionStore().load(saved["id"])
        self.assertEqual(len(again["history"]), 4)               # 같은 세션에 이어 저장
        code, _, _ = self.cli(["--chat", "-r", saved["id"][:5], "또"], ChatModel("셋째"))
        self.assertEqual(len(cli_support.SessionStore().load(saved["id"])["history"]), 6)

    def test_no_session_and_missing(self):
        self.cli(["--chat", "--no-session", "비밀 질문"], ChatModel("답"))
        self.assertIsNone(cli_support.SessionStore().latest(str(self.ws.resolve())))
        code, _, err = self.cli(["-c", "이어서"], ChatModel("답"))
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("이어 할 세션이 없습니다", err)

    def test_resume_command_lists_and_restores(self):
        self.cli(["--chat", "예산 질문"], ChatModel("예산 답"))
        s = cli.Session(storage.load_config(), self.ws, printer=cli.Printer(io.StringIO(), io.StringIO(), color=False))
        self.addCleanup(s.close)
        cli.handle_command(s, "/resume")
        self.assertIn("예산 질문", s.printer.err.getvalue())
        cli.handle_command(s, "/resume 1")
        self.assertEqual(len(s.history), 2)
        self.assertTrue(s.chat_only)


class RuleTests(Base):
    def test_parse_and_decide(self):
        r = cli_support.Rules(["run:pytest*", "edit:src/*"], ["run:pytest --slow*"])
        self.assertEqual(r.decide("run", "명령 실행", "/w>\npytest -q")[0], "allow")
        self.assertEqual(r.decide("run", "명령 실행", "/w>\npytest --slow x")[0], "deny")
        self.assertEqual(r.decide("edit", "수정: src/a.py", "diff")[0], "allow")
        self.assertEqual(r.decide("edit", "수정: README.md", "diff")[0], "")
        self.assertEqual(r.decide("exec", "명령 실행", "/w>\npytest; rm -rf /")[0], "")   # 위험한 명령은 allow로 건너뛰지 않는다
        with self.assertRaises(ValueError):
            cli_support.Rules(["pytest"])

    def test_allow_rule_skips_question_and_deny_blocks(self):
        steps = [EDIT, {"action": "run", "command": f"{PY} -c \"print('ok-run')\""}, {"action": "done", "answer": "끝"}]
        code, _, err = self.cli(["--allow", "edit:calc.py", "--deny", f"run:{PY}*", "고쳐줘"], FakeModel(steps), stdin=FakeTTY(""))
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("return a + b", (self.ws / "calc.py").read_text())
        self.assertIn("규칙으로 허용", err)
        self.assertIn("규칙으로 거부", err)
        self.assertNotIn("승인 필요", err)
        self.assertNotIn("ok-run\n", err)

    def test_bad_rule_is_usage_error(self):
        code, _, err = self.cli(["--allow", "아무거나", "x"], ChatModel("답"))
        self.assertEqual(code, cli.EXIT_USAGE)

    def test_project_allow_needs_trust_and_rechecks_when_changed(self):
        (self.ws / ".poschat").mkdir()
        cfg = self.ws / ".poschat" / "settings.json"
        cfg.write_text(json.dumps({"permissions": {"allow": ["edit:calc.py"], "deny": ["run:*"]}}))
        notes = []
        rules = cli_support.load_rules(self.ws, ask_trust=lambda allow: False, note=notes.append)
        self.assertEqual(rules.decide("edit", "수정: calc.py", "")[0], "")       # 믿지 않음: allow 안 씀
        self.assertEqual(rules.decide("run", "명령 실행", "w>\nls")[0], "deny")  # deny는 그대로
        asked = []
        rules = cli_support.load_rules(self.ws, ask_trust=lambda allow: asked.append(allow) or True)
        self.assertEqual(rules.decide("edit", "수정: calc.py", "")[0], "allow")
        rules = cli_support.load_rules(self.ws, ask_trust=lambda allow: asked.append(allow) or True)
        self.assertEqual(len(asked), 1)                                          # 한 번 믿으면 다시 묻지 않는다
        cfg.write_text(json.dumps({"permissions": {"allow": ["run:*"]}}))
        cli_support.load_rules(self.ws, ask_trust=lambda allow: asked.append(allow) or False)
        self.assertEqual(len(asked), 2)                                          # 파일이 바뀌면 다시 묻는다
        rules = cli_support.load_rules(self.ws, ask_trust=None)                  # 터미널 없음
        self.assertEqual(rules.decide("run", "명령 실행", "w>\nls")[0], "")

    def test_slash_allow_and_status(self):
        s = cli.Session(storage.load_config(), self.ws, printer=cli.Printer(io.StringIO(), io.StringIO(), color=False))
        self.addCleanup(s.close)
        cli.handle_command(s, "/allow run:make*")
        cli.handle_command(s, "/status")
        err = s.printer.err.getvalue()
        self.assertIn("허용 run:make*", err)
        self.assertIn(f"세션 {s.sid}", err)


class InputTests(Base):
    def test_mentions_attach_files(self):
        (self.ws / "notes.md").write_text("회의는 목요일")
        model = ChatModel("목요일입니다")
        code, _, err = self.cli(["--chat", "@notes.md 회의 언제야? @없는파일.txt"], model)
        self.assertIn("[첨부 파일: notes.md]", model.prompts[0])
        self.assertIn("회의는 목요일", model.prompts[0])
        self.assertNotIn("없는파일", "".join(p.split("[현재 요청]")[0] for p in model.prompts))
        self.assertIn("붙인 파일: notes.md", err)

    def test_completions(self):
        (self.ws / "src").mkdir()
        (self.ws / "src" / "app.py").write_text("")
        s = cli.Session(storage.load_config(), self.ws, printer=cli.Printer(io.StringIO(), io.StringIO(), color=False))
        self.addCleanup(s.close)
        self.assertIn("/compact", cli.completions(s, "/com", "/com"))
        self.assertIn("auto_edit", cli.completions(s, "/mode au", "au"))
        self.assertEqual(cli.completions(s, "@sr", "@sr"), ["@src/"])
        self.assertEqual(cli.completions(s, "고쳐 @src/a", "@src/a"), ["@src/app.py"])


class OutputTests(Base):
    def test_json_output(self):
        code, out, _ = self.cli(["-p", "--output-format", "json", "calc.py 봐줘"], FakeModel([
            {"action": "read", "path": "calc.py"}, {"action": "done", "answer": "빼기를 합니다."}]))
        self.assertEqual(code, cli.EXIT_OK)
        data = json.loads(out)
        self.assertEqual(data["result"], "빼기를 합니다.")
        self.assertFalse(data["is_error"])
        self.assertTrue(any("calc.py" in t for t in data["tools"]))
        self.assertTrue(data["session_id"])

    def test_stream_json(self):
        code, out, _ = self.cli(["--output-format", "stream-json", "calc.py 봐줘"], FakeModel([
            {"action": "read", "path": "calc.py"}, {"action": "done", "answer": "끝"}]))
        lines = [json.loads(x) for x in out.splitlines()]
        self.assertEqual(lines[0]["type"], "tool")
        self.assertEqual(lines[-1]["type"], "result")
        self.assertEqual(lines[-1]["result"], "끝")

    def test_json_error_and_print_without_prompt(self):
        cfg = storage.load_config()
        cfg["api_key"] = ""
        storage.save_config(cfg)
        code, out, _ = self.cli(["--output-format", "json", "안녕"], ChatModel("x"))
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertTrue(json.loads(out)["is_error"])
        code, _, err = self.cli(["-p"], ChatModel("x"), stdin=FakeTTY(""))
        self.assertEqual(code, cli.EXIT_USAGE)


class CommandTests(Base):
    def session(self):
        s = cli.Session(storage.load_config(), self.ws, printer=cli.Printer(io.StringIO(), io.StringIO(), color=False))
        self.addCleanup(s.close)
        return s

    def test_compact_summarizes_old_messages(self):
        s = self.session()
        for i in range(4):
            s.history += [storage.make_message("user", f"질문 {i}"), storage.make_message("assistant", f"답 {i}")]
        model = ChatModel("- 목표: 계산기 고치기\n- 결정: 더하기로")
        with patch.object(agent, "ask", model):
            cli.handle_command(s, "/compact 결정 위주로")
        self.assertIn("결정 위주로", model.prompts[0])
        self.assertIn("질문 0", model.prompts[0])
        self.assertEqual(len(s.history), 2 + cli.COMPACT_KEEP)
        self.assertIn("[이전 대화 요약]", s.history[1]["content"])
        self.assertEqual(s.history[-1]["content"], "답 3")
        self.assertIn("6개를 요약", s.printer.err.getvalue())

    def test_diff(self):
        s = self.session()
        cli.handle_command(s, "/diff")
        self.assertIn("오류", s.printer.err.getvalue())   # git 저장소가 아님
        subprocess.run(["git", "init", "-q", str(self.ws)], check=True)
        subprocess.run(["git", "-C", str(self.ws), "-c", "user.email=t@t", "-c", "user.name=t", "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.ws), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"], check=True)
        (self.ws / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        cli.handle_command(s, "/diff")
        self.assertIn("+    return a + b", s.printer.err.getvalue())


class InitFileTests(Base):
    def test_agents_md_is_read_when_no_init(self):
        self.assertIsNone(agent.load_init(str(self.ws)))
        (self.ws / "AGENTS.md").write_text("테스트는 pytest로")
        self.assertEqual(agent.load_init(str(self.ws)), "테스트는 pytest로")
        (self.ws / "INIT.md").write_text("INIT 우선")
        self.assertEqual(agent.load_init(str(self.ws)), "INIT 우선")


if __name__ == "__main__":
    unittest.main()
