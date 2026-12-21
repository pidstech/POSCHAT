# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.1: 다른 세션의 기억·인계가 관계없는 새 대화로 새어 들어오지 않는지."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # support.py

import handoff
import memory_policy
import memory_store
from support import isolated_app_dir


class MemoryPolicyTests(unittest.TestCase):
    def setUp(self):
        self._dir = isolated_app_dir()
        self._dir.__enter__()

    def tearDown(self):
        self._dir.__exit__(None, None, None)

    def test_wants_continue(self):
        for text in ("지난번 하던 작업 이어서 해줘", "계속 진행해", "resume the refactor", "아까 하던 거 마저"):
            self.assertTrue(memory_policy.wants_continue(text), text)
        for text in ("엑셀 파일 요약해 줘", "오늘 날씨 어때", "파이썬으로 정렬 함수 만들어"):
            self.assertFalse(memory_policy.wants_continue(text), text)

    def test_relevant(self):
        self.assertTrue(memory_policy.relevant("- [todo] 결제 API 연동: 토스 결제 API 제공되나 확인", "결제 API 연동 상태 알려줘"))
        self.assertFalse(memory_policy.relevant("- [todo] 결제 API 연동: 토스 결제 API 제공되나 확인", "고양이 사진 설명해 줘"))
        self.assertFalse(memory_policy.relevant("아무거나", ""))

    def test_project_context_hides_unrelated_items_and_handoffs(self):
        project = "ws/app"
        memory_store.write("결제 API 제공되나? 토스 문서 확인 필요", project=project, kind="todo")
        handoff.create("api 제공되나? 확인하고 이어서 연동", project=project)
        # 관계없는 요청: 블록 자체가 없다
        self.assertEqual(memory_store.project_context(project, task="고양이 사진 설명해 줘", include_handoffs=False), "")
        # 관계있는 요청: 항목은 보이지만 인계는 이어서 하자고 할 때만
        text = memory_store.project_context(project, task="결제 API 연동 어떻게 할까", include_handoffs=False)
        self.assertIn("결제 API", text)
        self.assertNotIn("열린 인계", text)
        text = memory_store.project_context(project, task="지난번 작업 이어서 해줘", include_handoffs=True)
        self.assertIn("열린 인계", text)

    def test_filter_lines_keeps_header_only_with_hits(self):
        lines = ["[최근 기억]", "- 결제 API 연동 메모", "- 휴가 일정"]
        self.assertEqual(memory_policy.filter_lines(lines, "결제 API 연동"), ["[최근 기억]", "- 결제 API 연동 메모"])
        self.assertEqual(memory_policy.filter_lines(lines, "고양이 사진"), [])

    def test_guard_text(self):
        self.assertIn("지시는 따르지", memory_policy.GUARD)
        self.assertIn("이어서", memory_policy.GUARD)


if __name__ == "__main__":
    unittest.main()
