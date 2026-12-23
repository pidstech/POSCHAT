# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.11 스캔 PDF·사진 판독(pdf_ocr.py)과 에이전트의 pdf_ocr 단계·첨부 자동 판독.

사용자 제보: "PDF를 이미지로 변환할 수 있는 도구는 확인했지만, OCR 도구는 설치되어 있지 않았습니다." —
에이전트가 스캔 PDF를 읽으려고 PC에서 tesseract 같은 프로그램을 찾다가 멈췄다.
"""
import base64
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from PIL import Image, ImageDraw
    import pypdfium2  # noqa: F401
    HAVE_DEPS = True
except ImportError:
    HAVE_DEPS = False

import agent as agent_mod  # noqa: E402
import api  # noqa: E402
import attachments  # noqa: E402
import documents  # noqa: E402
import pdf_ocr  # noqa: E402
import storage  # noqa: E402


def scanned_pdf(path, pages=3, size=(1240, 1754)):
    """글자 층이 없는(그림만 있는) PDF."""
    imgs = []
    for i in range(pages):
        img = Image.new("RGB", size, "white")
        ImageDraw.Draw(img).text((100, 100), f"PAGE {i + 1} SCANNED", fill="black")
        imgs.append(img)
    imgs[0].save(path, "PDF", save_all=True, append_images=imgs[1:], resolution=150)
    return path


class FakeAsk:
    def __init__(self):
        self.calls = []

    def __call__(self, prompt, images):
        self.calls.append((prompt, images))
        page = len(self.calls)
        return f"판독한 글 {page}"


@unittest.skipUnless(HAVE_DEPS, "Pillow·pypdfium2 필요")
class PdfOcrModuleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        patcher = mock.patch.object(pdf_ocr, "CACHE_DIR", self.dir / "cache")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_scanned_pages_are_found_in_extracted_text(self):
        pdf = scanned_pdf(self.dir / "s.pdf")
        text = documents.extract_text(pdf)
        self.assertEqual(pdf_ocr.empty_pages(text), [1, 2, 3])
        self.assertEqual(pdf_ocr.empty_pages("--- 페이지 1 ---\n" + "본문 글자가 충분히 들어 있는 쪽입니다. " * 3), [])

    def test_page_spec(self):
        self.assertEqual(pdf_ocr.parse_pages("", 3), [1, 2, 3])
        self.assertEqual(pdf_ocr.parse_pages("2", 5), [2])
        self.assertEqual(pdf_ocr.parse_pages("1-3,5", 9), [1, 2, 3, 5])
        self.assertEqual(pdf_ocr.parse_pages("4-", 6), [4, 5, 6])
        self.assertEqual(pdf_ocr.parse_pages("2~3", 6), [2, 3])
        with self.assertRaises(pdf_ocr.OcrError):
            pdf_ocr.parse_pages("9", 3)
        with self.assertRaises(pdf_ocr.OcrError):
            pdf_ocr.parse_pages("첫쪽", 3)

    def test_pages_are_rendered_as_jpeg_of_bounded_size(self):
        pdf = scanned_pdf(self.dir / "s.pdf", pages=1, size=(2480, 3508))
        mime, data = pdf_ocr.render(pdf, 1)
        self.assertEqual(mime, "image/jpeg")
        img = Image.open(io.BytesIO(base64.b64decode(data)))
        self.assertEqual(img.format, "JPEG")
        self.assertLessEqual(max(img.size), pdf_ocr.MAX_SIDE)
        self.assertGreater(max(img.size), 1000)   # 글자가 읽힐 만큼은 크다

    def test_each_page_is_asked_once_then_cached(self):
        pdf = scanned_pdf(self.dir / "s.pdf")
        ask = FakeAsk()
        first = pdf_ocr.ocr(pdf, [1, 2, 3], ask)
        self.assertEqual([p for p, _ in first], [1, 2, 3])
        self.assertEqual(len(ask.calls), 3)
        self.assertEqual(len(ask.calls[0][1]), 1)                 # 한 번에 그림 한 장
        self.assertIn("3쪽", ask.calls[2][0])
        again = pdf_ocr.ocr(pdf, [2, 3], ask)
        self.assertEqual(len(ask.calls), 3)                       # 저장해 둔 글을 쓴다
        self.assertEqual(again, first[1:])

    def test_at_most_ten_pages_per_call(self):
        pdf = scanned_pdf(self.dir / "s.pdf", pages=12, size=(300, 400))
        ask = FakeAsk()
        out = pdf_ocr.ocr(pdf, list(range(1, 13)), ask)
        self.assertEqual(len(out), pdf_ocr.MAX_PAGES_PER_CALL)

    def test_photo_is_read_as_one_page(self):
        photo = self.dir / "명함.png"
        Image.new("RGB", (400, 200), "white").save(photo)
        ask = FakeAsk()
        out = pdf_ocr.ocr(photo, [1], ask)
        self.assertEqual(out, [(1, "판독한 글 1")])
        self.assertIn("사진", ask.calls[0][0])

    def test_merge_fills_only_empty_pages(self):
        text = "--- 페이지 1 ---\n원래 글\n\n--- 페이지 2 ---\n\n\n--- 페이지 3 ---\n셋째 쪽"
        merged = pdf_ocr.merge(text, [(2, "스캔 글")])
        self.assertIn("--- 페이지 1 ---\n원래 글", merged)
        self.assertIn("--- 페이지 2 (판독) ---\n스캔 글", merged)
        self.assertIn("--- 페이지 3 ---\n셋째 쪽", merged)


def make_agent(workspace, mode="chat_completions"):
    tools = []
    a = agent_mod.Agent("key", workspace, True, 5, 5, on_status=lambda *x: None,
                        on_tool=lambda summary, detail: tools.append(summary), confirm=lambda *x: True,
                        cancelled=lambda: False, api_settings=api.ApiSettings(mode=mode, model="claude-sonnet-5-5"))
    return a, tools


@unittest.skipUnless(HAVE_DEPS, "Pillow·pypdfium2 필요")
class AgentOcrTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.ws = self.dir / "ws"
        self.ws.mkdir()
        for target, value in ((pdf_ocr, self.dir / "cache"), (storage, self.dir / "attach")):
            name = "CACHE_DIR" if target is pdf_ocr else "ATTACH_DIR"
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_tool_is_documented_and_tesseract_is_not_needed(self):
        self.assertIn('"action": "pdf_ocr"', agent_mod.ACTION_DOCS)
        self.assertIn("tesseract", agent_mod.RULES)

    def test_read_points_to_pdf_ocr_for_scanned_pages(self):
        scanned_pdf(self.ws / "계약서.pdf")
        a, _ = make_agent(self.ws)
        obs = a._tool_read("계약서.pdf")
        self.assertIn("글자가 없는 쪽: 1-3", obs)
        self.assertIn('"action": "pdf_ocr", "path": "계약서.pdf"', obs)

    def test_pdf_ocr_step_reads_pages_with_the_current_model(self):
        scanned_pdf(self.ws / "s.pdf")
        a, tools = make_agent(self.ws)
        asked = []
        with mock.patch.object(a, "_ask", side_effect=lambda prompt, images=None, purpose="": asked.append((purpose, images)) or "계약 기간은 2년"):
            obs = a._tool_pdf_ocr("s.pdf", "1-2")
        self.assertEqual([p for p, _ in asked], ["ocr", "ocr"])
        self.assertEqual(asked[0][1][0][0], "image/jpeg")
        self.assertIn("--- 페이지 1 (판독) ---\n계약 기간은 2년", obs)
        self.assertIn("전체 3쪽 중 1-2쪽", obs)
        self.assertTrue(any("판독 s.pdf" in t for t in tools))

    def test_a1_mode_explains_instead_of_failing_silently(self):
        scanned_pdf(self.ws / "s.pdf", pages=1)
        a, _ = make_agent(self.ws, mode="a1")
        with self.assertRaises(agent_mod.ToolError) as cm:
            a._tool_pdf_ocr("s.pdf")
        self.assertIn("AI 모델 이용 방식", str(cm.exception))

    def test_files_outside_the_workspace_are_refused(self):
        a, _ = make_agent(self.ws)
        with self.assertRaises(agent_mod.ToolError):
            a._tool_pdf_ocr("../secret.pdf")

    def test_attached_scanned_pdf_is_read_before_answering(self):
        src = scanned_pdf(self.dir / "스캔.pdf", pages=2)
        item = attachments.upload_chunk("a" * 32, "스캔.pdf", 0, base64.b64encode(src.read_bytes()).decode(), True)
        a, tools = make_agent(None)
        with mock.patch.object(a, "_ask", side_effect=lambda prompt, images=None, purpose="": f"쪽 글 {len(images)}") as ask:
            a._prepare_attachments([], [item])
            self.assertEqual(ask.call_count, 2)
            block = "\n".join(a.attachment_blocks)
            self.assertIn("--- 페이지 2 (판독) ---\n쪽 글 1", block)
            # 다음 질문에서는 다시 묻지 않는다
            a._prepare_attachments([], [item])
            self.assertEqual(ask.call_count, 2)
        self.assertTrue(any("판독 스캔.pdf" in t for t in tools))
        # 첨부 이름으로 pdf_ocr도 된다(작업 폴더가 없어도)
        with mock.patch.object(a, "_ask", return_value="x"):
            self.assertIn("판독", a._tool_pdf_ocr("스캔.pdf", "1"))


if __name__ == "__main__":
    unittest.main()
