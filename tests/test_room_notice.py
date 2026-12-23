# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.12 참가자(호스트 아님)의 공간 알림.

회원 서버는 system 알림을 호스트에게만 허락해(2.9.7 보안), 2.9.11까지 참가자의 알림(자동화를 켰다·에이전트가 답하지 못했다 등)이
서버에서 거절돼 조용히 사라졌다. 이제 일반 메시지에 notice 표시를 달아 보내고, 받는 쪽은 알림 줄로 보이며 자동화에 넣지 않는다."""
import os
import sys
import time
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))

from test_rooms import RoomFlowTests  # noqa: E402


class RoomNoticeTests(RoomFlowTests):
    """test_rooms.RoomFlowTests의 실제 회원 서버·두 계정 흐름(그 시험들은 다시 돌리지 않는다)."""

    def test_member_notices_reach_everyone(self):
        import storage
        rid, host_thread, member_thread, hub = self.make_room()
        self.as_("b@example.com")
        hub.sync()
        self.assertTrue(self.bridge.room_auto_save(member_thread, {"respond": True, "cap": 5, "rules": []})["ok"])
        self.as_("a@example.com")
        hub.sync()
        got = [m for m in storage.load_thread(host_thread)["messages"] if "b@example.com의 에이전트" in m.get("content", "")]
        self.assertEqual(len(got), 1, [m.get("content") for m in storage.load_thread(host_thread)["messages"]])
        self.assertEqual((got[0]["role"], got[0]["room_from"]), ("room", "b@example.com"))   # 알림 줄로(사람끼리 메시지 아님)
        self.assertFalse(got[0].get("room_chat"))

    def test_member_notice_does_not_trigger_automation(self):
        """참가자 알림 글에 다른 사람의 키워드가 들어 있어도 그 사람의 자동화가 돌지 않는다."""
        import main
        rid, host_thread, member_thread, hub = self.make_room()
        hub.sync()
        rule = {"trigger": "keyword", "keywords": "자동 응답", "instruction": "요약해"}
        self.assertTrue(self.bridge.room_auto_save(host_thread, {"respond": False, "cap": 5, "rules": [rule]})["ok"])
        self.as_("b@example.com")
        hub.sync()
        self.assertTrue(self.bridge.room_auto_save(member_thread, {"respond": True, "cap": 5, "rules": []})["ok"])
        self.as_("a@example.com")
        ran = []
        with patch.object(main.Agent, "run", lambda *a, **k: ran.append(1) or "x"):
            hub.sync()
            time.sleep(0.5)
            hub.run_pending()
        self.assertEqual(ran, [])
        self.assertFalse(hub._load()["pending"].get(rid))

    def test_host_notice_stays_system(self):
        rid, host_thread, member_thread, hub = self.make_room()
        hub.sync()
        posted = []
        import account
        real = account.room_call

        def spy(room, action, payload=None, *a, **k):
            if action == "post":
                posted.append(payload.get("kind"))
            return real(room, action, payload, *a, **k)
        with patch.object(account, "room_call", spy):
            self.assertTrue(self.bridge.room_auto_save(host_thread, {"respond": True, "cap": 5, "rules": []})["ok"])
        self.assertEqual(posted, ["system"])


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    for name in [n for n in RoomNoticeTests.__dict__ if n.startswith("test_")]:
        suite.addTest(RoomNoticeTests(name))
    return suite


if __name__ == "__main__":
    unittest.main()
