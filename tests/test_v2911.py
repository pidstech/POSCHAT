# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.11: Agents(만들기·관리, 대화마다 고르기), 대화 폴더 패널(session_files), POSTECH 모델 목록 정리."""
import base64
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.modules.setdefault("webview", types.SimpleNamespace(FOLDER_DIALOG=20))

import agent as agent_mod  # noqa: E402
import agents_store  # noqa: E402
import api  # noqa: E402
import session_files  # noqa: E402
import storage  # noqa: E402
from support import isolated_app_dir, preserved_hooks  # noqa: E402


class AgentsStoreTests(unittest.TestCase):
    def setUp(self):
        self.iso = isolated_app_dir()
        self.iso.__enter__()
        self.addCleanup(self.iso.__exit__, None, None, None)

    def test_create_edit_delete(self):
        a = agents_store.save({"name": "논문 리뷰어", "instructions": "표로 정리", "permission": "read"})
        self.assertTrue(a["id"].startswith("ag_"))
        self.assertEqual(agents_store.get(a["id"])["permission"], "read")
        agents_store.save({"id": a["id"], "name": "리뷰어", "instructions": "짧게"})
        self.assertEqual([x["name"] for x in agents_store.load()], ["리뷰어"])
        self.assertEqual(agents_store.get(a["id"])["permission"], "full")
        agents_store.delete(a["id"])
        self.assertEqual(agents_store.load(), [])

    def test_validation(self):
        for bad in ({"name": ""}, {"name": "x" * 41}, {"name": "기본 에이전트"}, {"name": "default"},
                    {"name": "a", "permission": "root"}, {"name": "a", "instructions": "x" * 8001}):
            with self.assertRaises(agents_store.AgentStoreError, msg=bad):
                agents_store.save(bad)
        agents_store.save({"name": "같은 이름"})
        with self.assertRaises(agents_store.AgentStoreError):
            agents_store.save({"name": "같은 이름"})

    def test_resolve_and_old_threads(self):
        a = agents_store.save({"name": "도우미"})
        self.assertEqual(agents_store.resolve("", True), (True, None))     # 고른 적 없는 예전 대화: 예전 스위치
        self.assertEqual(agents_store.resolve("", False), (False, None))
        self.assertEqual(agents_store.resolve("none"), (False, None))
        self.assertEqual(agents_store.resolve("default"), (True, None))
        self.assertEqual(agents_store.resolve(a["id"])[1]["name"], "도우미")
        self.assertEqual(agents_store.resolve("ag_gone"), (True, None))    # 지운 에이전트는 기본 에이전트로


def make_agent(workspace, persona=None):
    tools = []
    a = agent_mod.Agent("key", workspace, True, 5, 5, on_status=lambda *x: None,
                        on_tool=lambda summary, detail: tools.append(summary), confirm=lambda *x: True,
                        cancelled=lambda: False, api_settings=api.ApiSettings(mode="chat_completions", model="claude-sonnet-5-5"),
                        persona=persona)
    return a, tools


class PersonaTests(unittest.TestCase):
    def setUp(self):
        self.iso = isolated_app_dir()
        self.iso.__enter__()
        self.addCleanup(self.iso.__exit__, None, None, None)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name)

    def test_instructions_go_into_the_prompt(self):
        a, _ = make_agent(self.ws, {"id": "ag_1", "name": "리뷰어", "description": "논문 검토", "instructions": "근거는 쪽 번호와 함께",
                                    "permission": "full"})
        with patch.object(a, "_extract_memory", lambda task: None):
            a._prepare_context("이 논문 봐 줘")
        block = "\n".join(a.context_blocks)
        self.assertIn("[에이전트: 리뷰어]", block)
        self.assertIn("근거는 쪽 번호와 함께", block)

    def test_read_only_agent_cannot_change_files_or_run(self):
        (self.ws / "a.txt").write_text("hello", encoding="utf-8")
        a, tools = make_agent(self.ws, {"id": "ag_1", "name": "읽기만", "instructions": "", "permission": "read"})
        obs = a._execute({"action": "write", "path": "b.txt", "content": "x"})
        self.assertIn("읽기 전용", obs)
        self.assertFalse((self.ws / "b.txt").exists())
        self.assertIn("읽기 전용", a._execute({"action": "run", "command": "echo hi"}))
        self.assertIn("hello", a._execute({"action": "read", "path": "a.txt"}))
        self.assertTrue(any("읽기 전용 에이전트" in t for t in tools))

    def test_full_agent_is_not_restricted(self):
        a, _ = make_agent(self.ws, {"id": "ag_1", "name": "전체", "instructions": "", "permission": "full"})
        a._execute({"action": "write", "path": "b.txt", "content": "x", "reason": "시험"})
        self.assertTrue((self.ws / "b.txt").exists())


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.iso = isolated_app_dir()
        self.root = self.iso.__enter__()
        self.addCleanup(self.iso.__exit__, None, None, None)
        p = patch.object(storage, "SESSIONS_DIR", Path(self.root) / "sessions")
        p.start()
        self.addCleanup(p.stop)
        hooks = preserved_hooks()
        hooks.__enter__()
        self.addCleanup(hooks.__exit__, None, None, None)
        import main

        self.main = main
        self.bridge = main.Bridge()
        self.bridge._push = lambda ev: None
        self.addCleanup(self.bridge._events.stop)
        self.addCleanup(self.bridge._mcp.shutdown)

    def test_choose_agent_per_thread_and_new_threads_follow(self):
        b = self.bridge
        made = b.agent_save({"name": "코더", "model": "claude-opus-5-5", "permission": "full"})
        self.assertTrue(made["ok"], made)
        t = b.new_thread()
        r = b.set_thread_agent(t["id"], made["agent"]["id"])
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["thread"]["agent"], made["agent"]["id"])
        self.assertEqual(r["thread"]["model"], "claude-opus-5-5")   # 에이전트의 모델로
        nxt = b.new_thread()
        self.assertEqual(nxt["agent"], made["agent"]["id"])          # 새 대화도 같은 선택
        self.assertEqual(nxt["model"], "claude-opus-5-5")
        self.assertTrue(b.set_thread_agent(nxt["id"], "none")["ok"])
        self.assertFalse(b._config["agent_mode"])
        self.assertFalse(b.set_thread_agent(nxt["id"], "ag_nope")["ok"])
        self.assertTrue(b.agent_delete(made["agent"]["id"])["ok"])
        self.assertEqual(b.get_state()["agents"], [])

    def test_chatgpt_plan_model_is_allowed_to_control_the_computer(self):
        """사용자 질문: 'GPT 로그인 모델로 컴퓨터 조작'. 그림을 보낼 수 있어 막지 않는다(a1만 막는다)."""
        b = self.bridge
        with patch.object(b, "_desktop_available", return_value=True):
            self.assertEqual(b._desktop_refusal("chatgpt:gpt-5.5"), "")
            b._config["api_mode"] = "a1"
            self.assertIn("a1", b._desktop_refusal("claude-sonnet-5-5"))

    def test_session_folder_panel(self):
        b = self.bridge
        b._config["workspace_chosen"] = True
        t = b.new_thread()
        thread = storage.load_thread(t["id"])
        thread["workspace_chosen"] = True
        storage.save_thread(thread)
        folder = storage.session_dir(t["id"])
        (folder / "out").mkdir()
        (folder / "out" / "result.csv").write_text("a,b\n", encoding="utf-8")
        (folder / ".poschat").mkdir()
        (folder / ".poschat" / "secret").write_text("x", encoding="utf-8")
        r = b.session_files(t["id"])
        self.assertTrue(r["ok"], r)
        self.assertEqual([f["path"] for f in r["files"]], ["out/result.csv"])
        data = base64.b64encode(b"hello").decode()
        up = b.session_file_upload(t["id"], "u" * 12, "out", "메모.txt", 0, data, True)
        self.assertEqual(up["path"], "out/메모.txt")
        self.assertEqual((folder / "out" / "메모.txt").read_bytes(), b"hello")
        with patch.object(self.main, "open_path") as opened:
            shown = b.session_file_open(t["id"], "out/result.csv")   # 문서 종류가 아니면 열지 않고 글만
        opened.assert_not_called()
        self.assertIn("a,b", shown["text"])
        self.assertFalse(b.session_file_open(t["id"], "../x")["ok"])
        self.assertFalse(b.session_file_delete(t["id"], "")["ok"])
        self.assertTrue(b.session_file_delete(t["id"], "out")["ok"])
        self.assertFalse((folder / "out").exists())


class SessionFilesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "s"
        self.root.mkdir()

    def test_paths_stay_inside(self):
        for bad in ("../x", "a/../../x", "C:/Windows", "./a"):
            with self.assertRaises(session_files.SessionFilesError, msg=bad):
                session_files.resolve(self.root, bad, must_exist=False)
        # 앞의 /는 떼어 대화 폴더 안의 경로로 본다
        self.assertEqual(session_files.resolve(self.root, "/etc/passwd", must_exist=False), self.root.resolve() / "etc" / "passwd")

    def test_upload_in_chunks_and_free_name(self):
        session_files.upload_chunk(self.root, "a" * 10, "", "x.txt", 0, b"he", False)
        rel = session_files.upload_chunk(self.root, "a" * 10, "", "x.txt", 2, b"llo", True)
        self.assertEqual(rel, "x.txt")
        rel2 = session_files.upload_chunk(self.root, "b" * 10, "", "x.txt", 0, b"2", True)
        self.assertEqual(rel2, "x (2).txt")
        with self.assertRaises(session_files.SessionFilesError):
            session_files.upload_chunk(self.root, "c" * 10, "", "y.txt", 5, b"x", True)   # 순서 어긋남
        with self.assertRaises(session_files.SessionFilesError):
            session_files.upload_chunk(self.root, "d" * 10, "", ".bashrc", 0, b"x", True)

    def test_missing_folder_lists_nothing(self):
        self.assertEqual(session_files.listing(self.root / "none"), {"files": [], "truncated": False})


class ModelListTests(unittest.TestCase):
    def test_postech_models_are_only_the_chosen_families(self):
        ids = [m for m, _ in api.MODELS]
        self.assertEqual(ids[0], "claude-sonnet-5-5")
        for m in ids:
            self.assertTrue(m.startswith(("claude-sonnet", "claude-opus", "gpt-6", "gemini-3.8")), m)
        catalog = json.loads((Path(__file__).resolve().parent.parent / "models.json").read_text(encoding="utf-8"))
        self.assertEqual([m["id"] for m in catalog["chat_completions"]], ids)
        self.assertTrue(api.RESPONSES_MODELS)                 # Responses 방식은 GPT(-gs-)만 받으므로 따로 남는다
        self.assertEqual(api.MODEL_LABELS["gpt-5.1-gs-2025-11-13"], "GPT-5.1")   # 예전 대화의 모델 이름


if __name__ == "__main__":
    unittest.main()
