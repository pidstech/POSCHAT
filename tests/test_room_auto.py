# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.11 공용 작업 공간: 에이전트끼리 소통(@자동 응답)·자동화(파일·키워드·AI 판단).

원칙: 내 에이전트는 내가 이 공간에서 켜 둔 것만, 내 PC에서 내 크레딧으로, 하루 상한 안에서 움직인다."""
import base64
import os
import sys
import time
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))

import room_auto  # noqa: E402
from test_rooms import RoomFlowTests  # noqa: E402


class RoomAutoLogicTests(unittest.TestCase):
    def test_mentions(self):
        me = "kim.ab@example.com"
        for text in ("@kim.ab 이거 봐 줘", "안녕 @Kim.AB!", "@kim.ab@example.com 요약", "끝에 @kim.ab"):
            self.assertTrue(room_auto.mentions(text, me), text)
        for text in ("kim.ab 이거", "@kim.abc 아님", "이메일 kim.ab@example.com", "@kim"):
            self.assertFalse(room_auto.mentions(text, me), text)

    def test_clean_and_caps(self):
        st = room_auto.clean({"respond": True, "cap": 3, "rules": [
            {"trigger": "keyword", "keywords": "#정리, 요약해", "instruction": "정리하기"},
            {"trigger": "file", "folder": "/data/", "instruction": "요약"},
            {"trigger": "smart", "condition": "실험 결과가 올라오면", "instruction": "표로"}]})
        self.assertEqual(st["rules"][0]["keywords"], ["#정리", "요약해"])
        self.assertEqual(st["rules"][1]["folder"], "data")
        for bad in ({"cap": 0}, {"cap": 999}, {"rules": [{"trigger": "x", "instruction": "a"}]},
                    {"rules": [{"trigger": "keyword", "instruction": "a"}]}, {"rules": [{"trigger": "smart", "instruction": "a"}]},
                    {"rules": [{"trigger": "file", "instruction": ""}]}, {"rules": [{"trigger": "file", "folder": "../x", "instruction": "a"}]}):
            with self.assertRaises(room_auto.AutoError, msg=bad):
                room_auto.clean(bad)
        self.assertEqual(room_auto.remaining(st), 3)
        self.assertTrue(room_auto.take(st) and room_auto.take(st) and room_auto.take(st))
        self.assertFalse(room_auto.take(st))
        self.assertEqual(room_auto.file_hits({"folder": "data"}, ["data/a.csv", "database.txt", "x/data/b"]), ["data/a.csv"])
        self.assertTrue(room_auto.judge_yes(" yes."))
        self.assertFalse(room_auto.judge_yes("NO"))
        self.assertIn("자동 응답", room_auto.describe(st, "a@example.com"))
        self.assertIn("모두 껐습니다", room_auto.describe(room_auto.default(), "a@example.com"))
        self.assertIn("POSTECH GenAI", room_auto.describe(st, "a@example.com"))
        self.assertTrue(room_auto.is_auto(["s", "t", "1", [], [], {"auto": 1}]))
        self.assertFalse(room_auto.is_auto(["s", "t", "1", [], []]))

    def test_web_search_without_own_keys(self):
        """자동화의 웹 검색은 개인 Claude·OpenAI 키(공식 웹 검색)를 쓰지 않는다."""
        import web_research
        import web_search_api
        web_research._cache.clear()
        with patch.object(web_research, "_has_firecrawl", return_value=False), \
                patch.object(web_research, "_ddg", side_effect=web_research.WebError("막힘")), \
                patch.object(web_research, "_wikipedia", return_value=[{"title": "위키", "url": "https://w.example", "snippet": ""}]), \
                patch.object(web_search_api, "search", return_value=[{"title": "키", "url": "https://k.example", "snippet": ""}]) as paid:
            self.assertEqual(web_research.search("질문 하나", own_keys=False)[0]["title"], "위키")
            self.assertEqual(paid.call_count, 0)
            self.assertEqual(web_research.search("질문 둘")[0]["title"], "키")
            self.assertEqual(paid.call_count, 1)
        web_research._cache.clear()


class RoomAutoFlowTests(RoomFlowTests):
    """test_rooms.RoomFlowTests의 실제 회원 서버·두 계정 흐름을 그대로 쓴다(그 시험들은 다시 돌리지 않는다)."""

    def auto(self, thread_id, **settings):
        r = self.bridge.room_auto_save(thread_id, {"respond": False, "cap": 20, "rules": [], **settings})
        self.assertTrue(r["ok"], r)
        return r["auto"]

    def test_mention_runs_my_agent_only_when_i_turned_it_on(self):
        import storage
        rid, host_thread, member_thread, hub = self.make_room()
        hub.sync()
        # 꺼져 있으면 알림만, 에이전트는 돌지 않는다
        self.as_("b@example.com")
        self.run_mine(member_thread, "@a 이 표 좀 봐 줄래?")
        self.as_("a@example.com")
        pushed = []
        real = self.bridge._push
        with patch.object(self.bridge, "_push", lambda ev: (pushed.append(ev), real(ev))):
            self.assertEqual(self.sync_counting(hub), [])
        self.assertTrue(any("자동 응답은 꺼져" in str(e.get("text")) for e in pushed), pushed)
        # 켜면 내 에이전트가 답한다(내 크레딧으로), 참가자에게 무엇을 켰는지 알린다
        st = self.auto(host_thread, respond=True, cap=5)
        self.assertEqual(st["remaining"], 5)
        self.as_("b@example.com")
        hub.sync()
        notes = [m["content"] for m in storage.load_thread(member_thread)["messages"] if m["role"] == "room"]
        self.assertTrue(any("@a로 부르면 자동 응답" in n and "a@example.com" in n for n in notes), notes)
        self.run_mine(member_thread, "@a 다시 봐 줄래?")
        self.as_("a@example.com")
        tasks = self.sync_counting(hub)
        self.assertEqual(len(tasks), 1, tasks)
        self.assertIn("[자동 응답] b@example.com", tasks[0])
        self.assertIn("@a 다시 봐 줄래?", tasks[0])
        self.assertEqual(self.bridge.room_auto_get(host_thread)["auto"]["remaining"], 4)

    def test_agents_do_not_call_each_other_forever(self):
        rid, host_thread, member_thread, hub = self.make_room()
        hub.sync()
        self.auto(host_thread, respond=True)
        self.as_("b@example.com")
        hub.sync()
        self.auto(member_thread, respond=True)
        # 깊이가 이미 MAX_DEPTH인 에이전트 답은 불러도 돌지 않는다
        tid = hub._load()["threads"][rid]
        msg = {"id": "x1"}
        for depth, expect in ((room_auto.MAX_DEPTH - 1, 1), (room_auto.MAX_DEPTH, 0)):
            with hub._lock:
                hub._load()["pending"].pop(rid, None)
            hub._auto_message(rid, tid, "agent", "a@example.com", {"text": "@b 확인해 줘", "depth": depth}, msg)
            self.assertEqual(len(hub._load()["pending"].get(rid, [])), expect, depth)
        item = hub._load()["pending"][rid][0] if hub._load()["pending"].get(rid) else None
        self.assertIsNone(item)
        hub._auto_message(rid, tid, "agent", "a@example.com", {"text": "@b 확인", "depth": 1}, msg)
        self.assertEqual(hub._load()["pending"][rid][-1][5], {"auto": 2})   # 다음 답은 깊이 2로 나간다
        with hub._lock:
            hub._load()["pending"].pop(rid, None)

    def test_keyword_and_smart_rules_with_daily_cap(self):
        rid, host_thread, member_thread, hub = self.make_room()
        hub.sync()
        self.auto(host_thread, cap=2, rules=[
            {"trigger": "keyword", "keywords": "#정리", "name": "정리", "instruction": "지금까지 결정한 것을 표로 정리"},
            {"trigger": "smart", "condition": "실험 수치가 올라왔을 때", "name": "수치", "instruction": "수치를 그래프로"}])
        self.as_("b@example.com")
        self.run_mine(member_thread, "#정리 부탁해요")
        self.run_mine(member_thread, "정확도 0.91 나왔어요")
        self.run_mine(member_thread, "#정리 한 번 더")
        self.as_("a@example.com")
        with patch.object(self.bridge, "_room_judge", side_effect=lambda tid, prompt: "YES" if "0.91" in prompt else "NO") as judge:
            tasks = self.sync_counting(hub)
            self.wait(lambda: judge.call_count >= 1)
            time.sleep(0.5)
            self.wait(lambda: not self.bridge._chat_runs)
            tasks += self.sync_counting(hub)
        joined = "\n".join(tasks)
        self.assertIn("[자동화 '정리']", joined)
        self.assertIn("지금까지 결정한 것을 표로 정리", joined)
        self.assertEqual(self.bridge.room_auto_get(host_thread)["auto"]["remaining"], 0)   # 상한 2번을 다 썼다
        import storage
        notes = [m["content"] for m in storage.load_thread(host_thread)["messages"] if m["role"] == "room"]
        self.assertTrue(any("상한" in n for n in notes), notes)

    def test_file_rule_runs_when_someone_else_uploads(self):
        rid, host_thread, member_thread, hub = self.make_room()
        hub.sync()
        self.auto(host_thread, rules=[{"trigger": "file", "folder": "데이터", "name": "새 데이터", "instruction": "CSV를 요약"}])
        self.as_("b@example.com")
        hub.sync()
        b64 = base64.b64encode(b"a,b\n1,2\n").decode()
        self.assertTrue(self.bridge.room_drive_upload(member_thread, "up12345678", "데이터", "결과.csv", 0, b64, True)["ok"])
        self.assertTrue(self.bridge.room_drive_upload(member_thread, "up87654321", "기타", "메모.txt", 0, b64, True)["ok"])
        self.as_("a@example.com")
        tasks = self.sync_counting(hub)
        time.sleep(0.5)
        self.wait(lambda: not self.bridge._chat_runs)
        tasks += self.sync_counting(hub)
        joined = "\n".join(tasks)
        self.assertIn("[자동화 '새 데이터']", joined)
        self.assertIn("데이터/결과.csv", joined)
        self.assertNotIn("기타/메모.txt", joined)
        # 내가 올린 파일로는 내 자동화가 돌지 않는다
        self.assertTrue(self.bridge.room_drive_upload(host_thread, "up11112222", "데이터", "내것.csv", 0, b64, True)["ok"])
        self.assertEqual(self.sync_counting(hub), [])

    # ---- 2.9.11: 자동 응답·자동화는 POSTECH GenAI API로만(ChatGPT 요금제·개인 API 키는 쓰지 않는다) ----

    ALL_RULES = [{"trigger": "keyword", "keywords": "#정리", "name": "정리", "instruction": "표로 정리"},
                 {"trigger": "smart", "condition": "수치가 올라왔을 때", "name": "수치", "instruction": "그래프로"},
                 {"trigger": "file", "folder": "데이터", "name": "새 데이터", "instruction": "CSV를 요약"}]

    def set_model(self, thread_id, model):
        import storage
        with self.bridge._lock:
            thread = storage.load_thread(thread_id)
            thread["model"] = model
            storage.save_thread(thread)

    def runs_seen(self, hub, rounds=2):
        """동기화하며 이 기기에서 돈 에이전트마다 (키, 이용 방식, 모델, 개인 키로 웹 검색, task)."""
        import main
        seen = []

        def fake(self_, history, task, *a, **k):
            seen.append((self_.api_key, self_.api_settings.mode, self_.api_settings.model, self_.own_search_keys, task))
            return "답"
        with patch.object(main.Agent, "run", fake):
            for _ in range(rounds):
                hub.sync()
                time.sleep(0.3)
                self.wait(lambda: not self.bridge._chat_runs)
        return seen

    def test_automation_runs_only_on_postech_genai(self):
        import api
        rid, host_thread, member_thread, hub = self.make_room()
        hub.sync()
        self.auto(host_thread, respond=True)
        cases = [(api.CHATGPT_PREFIX + api.DEFAULT_CHATGPT_MODEL, {}),                         # 이 대화만 ChatGPT 요금제
                 ("auto", {"api_mode": api.CHATGPT_MODE}),                                     # 기본 이용 방식이 ChatGPT 요금제
                 ("claude-opus-5-5", {"api_mode": api.ANTHROPIC_MODE, "anthropic_api_key": "sk-ant-x"})]   # 개인 Claude 키
        for i, (model, config) in enumerate(cases):
            self.as_("b@example.com")
            hub.sync()
            self.run_mine(member_thread, f"@a 이것 좀 봐 줄래? {i}")
            self.as_("a@example.com")
            self.set_model(host_thread, model)
            with patch.dict(self.bridge._config, config), patch.object(self.bridge, "_chatgpt_key", return_value=api.CHATGPT_KEY):
                st = self.bridge.room_auto_get(host_thread)["auto"]
                seen = self.runs_seen(hub)
            self.assertEqual(len(seen), 1, (model, seen))
            key, mode, gen_model, own_keys, task = seen[0]
            self.assertEqual((key, mode, own_keys), ("test-key", api.DEFAULT_MODE, False), model)
            self.assertIn(gen_model, {m for m, _ in api.MODELS}, model)
            self.assertIn(f"봐 줄래? {i}", task)
            self.assertEqual((st["blocked"], st["gen_only"]), ("", room_auto.GEN_ONLY))
            self.assertTrue(st["gen_model"])
        # POSTECH 이용 방식이면 그 방식과 대화의 POSTECH 모델을 그대로 쓴다
        key, settings = self.bridge._room_auto_api({"model": "claude-opus-5-5"})
        self.assertEqual((key, settings.mode, settings.model), ("test-key", api.DEFAULT_MODE, "claude-opus-5-5"))
        # AI 판단도 POSTECH GenAI로만 묻는다
        self.set_model(host_thread, api.CHATGPT_PREFIX + api.DEFAULT_CHATGPT_MODEL)
        with patch.dict(self.bridge._config, {"api_mode": api.CHATGPT_MODE}), patch.object(api, "ask", return_value="NO") as ask:
            self.assertEqual(self.bridge._room_judge(host_thread, "판단?"), "NO")
        self.assertEqual((ask.call_args[0][0], ask.call_args[1]["settings"].mode), ("test-key", api.DEFAULT_MODE))

    def test_automation_stops_without_postech_key_or_in_local_only(self):
        import api
        import main
        import storage
        rid, host_thread, member_thread, hub = self.make_room()
        hub.sync()
        self.auto(host_thread, respond=True, rules=self.ALL_RULES)
        b64 = base64.b64encode(b"a,b\n1,2\n").decode()
        for n, (stop, why) in enumerate(((patch.object(self.bridge, "_postech_key", return_value=""), room_auto.NO_GEN_KEY),
                                         (patch.object(main.adaptive_engine, "local_only", return_value=True), room_auto.LOCAL_ONLY))):
            self.as_("b@example.com")
            hub.sync()
            for text in ("@a 이것 좀 봐 줄래?", "#정리 부탁", "정확도 0.91 나왔어요"):
                self.run_mine(member_thread, text)
            self.assertTrue(self.bridge.room_drive_upload(member_thread, f"up{n}2345678", "데이터", f"결과{n}.csv", 0, b64, True)["ok"])
            self.as_("a@example.com")
            with stop, patch.object(api, "ask", side_effect=AssertionError("판단을 물으면 안 된다")):
                seen = self.runs_seen(hub)
                st = self.bridge.room_auto_get(host_thread)["auto"]
            self.assertEqual(seen, [], why)
            self.assertEqual((st["blocked"], st["gen_model"]), (why, ""))
            self.assertEqual((st["remaining"], st["judges_left"]), (20, room_auto.JUDGE_CAP))   # 횟수도 쓰지 않는다
            notes = [m["content"] for m in storage.load_thread(host_thread)["messages"] if m["role"] == "room"]
            self.assertEqual(notes.count(why), 1, notes)                                        # 알림은 하루 한 번
        self.assertFalse(hub._load()["pending"].get(rid) or hub._load()["inflight"].get(rid))

    def test_my_messages_and_automation_run_separately(self):
        """내 메시지는 대화 모델(ChatGPT 요금제)로, 자동으로 시작한 일은 그다음에 POSTECH GenAI로 따로 돈다."""
        import api
        rid, host_thread, member_thread, hub = self.make_room()
        hub.sync()
        self.set_model(host_thread, api.CHATGPT_PREFIX + api.DEFAULT_CHATGPT_MODEL)
        hub._enqueue(rid, "b@example.com", "남이 부른 일", "x1", auto=1)
        hub._enqueue(rid, "a@example.com", "내가 쓴 메시지", "x2")
        with patch.object(self.bridge, "_chatgpt_key", return_value=api.CHATGPT_KEY):
            seen = self.runs_seen(hub, rounds=3)
        self.assertEqual([(s[0], s[1], s[3]) for s in seen],
                         [(api.CHATGPT_KEY, api.CHATGPT_MODE, True), ("test-key", api.DEFAULT_MODE, False)], seen)
        self.assertIn("내가 쓴 메시지", seen[0][4])
        self.assertNotIn("남이 부른 일", seen[0][4])
        self.assertIn("남이 부른 일", seen[1][4])

    def test_automated_run_refuses_anything_but_postech(self):
        """마지막 방어: 자동으로 시작한 실행은 POSTECH 키가 없으면 시작하지 않고, POSTECH 방식이 아닌 설정이면 돌지 않는다."""
        import api
        import main
        import storage
        rid, host_thread, member_thread, hub = self.make_room()
        hub.sync()
        room = hub.rooms[rid]
        with patch.object(self.bridge, "_postech_key", return_value=""):
            self.assertEqual(self.bridge._room_run(host_thread, "남이 시작한 일", set(), room, auto=True),
                             {"ok": False, "error": room_auto.NO_GEN_KEY})
        bad = api.ApiSettings(mode=api.CHATGPT_MODE, model=api.DEFAULT_CHATGPT_MODEL)
        with patch.object(self.bridge, "_room_auto_api", return_value=("k", bad)), \
                patch.object(main.Agent, "run", side_effect=AssertionError("돌면 안 된다")) as run:
            self.assertTrue(self.bridge._room_run(host_thread, "남이 시작한 일", set(), room, auto=True)["ok"])
            self.wait(lambda: not self.bridge._chat_runs)
        self.assertEqual(run.call_count, 0)
        last = storage.load_thread(host_thread)["messages"][-1]
        self.assertEqual(last["role"], "error")
        self.assertIn("POSTECH GenAI", last["content"])


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(RoomAutoLogicTests))
    for name in [n for n in RoomAutoFlowTests.__dict__ if n.startswith("test_")]:
        suite.addTest(RoomAutoFlowTests(name))
    return suite


if __name__ == "__main__":
    unittest.main()
