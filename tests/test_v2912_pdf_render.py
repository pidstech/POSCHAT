# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.12 스캔 PDF 판독 부품(PDFium): 사용자 제보 — '이 기기의 POSCHAT에 PDF를 이미지로 변환하는 부품이 없다'로 판독이 멈췄다.
소스 실행이면 빠진 휠을 깔고, 설치본은 PDFium을 통째로 묶고 --selftest가 실제로 한 쪽을 그려 본다."""
import builtins
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pdf_ocr  # noqa: E402

REAL_IMPORT = builtins.__import__


def no_pdfium(installed):
    def fake(name, *a, **k):
        if name.startswith("pypdfium2") and not installed["done"]:
            raise ImportError("No module named 'pypdfium2'")
        return REAL_IMPORT(name, *a, **k)
    return fake


class PdfRenderTests(unittest.TestCase):
    def test_selfcheck_renders(self):
        self.assertTrue(pdf_ocr.selfcheck().startswith("OK 200x100"))

    def test_pin_matches_requirements(self):
        req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn(pdf_ocr.PDFIUM_PIN, re.findall(r"^\S+", req, re.M))

    def test_release_lock_has_every_requirement(self):
        # 2.9.11 설치본에 PDFium이 빠진 진짜 원인: requirements.txt에 더하고 잠금 파일(requirements-release.lock)을 다시 만들지 않았다
        def pins(text):
            out = {}
            for line in text.splitlines():
                m = re.match(r"^([A-Za-z0-9_.\-]+)==([^\s;\\]+)", line.strip())
                if m:
                    out[m.group(1).lower().replace("_", "-")] = m.group(2)
            return out
        req = pins((ROOT / "requirements.txt").read_text(encoding="utf-8"))
        lock = pins((ROOT / "requirements-release.lock").read_text(encoding="utf-8"))
        for name, ver in req.items():
            self.assertEqual(lock.get(name), ver, f"{name}=={ver}이 requirements-release.lock에 없습니다(uv pip compile로 다시 만드세요)")

    def test_build_bundles_pdfium_raw(self):
        text = (ROOT / "build_installer.py").read_text(encoding="utf-8")
        self.assertIn('"--collect-all", "pypdfium2_raw"', text)

    def test_source_run_installs_missing_wheel(self):
        installed = {"done": False}
        calls = []

        def run(args, **kw):
            calls.append(args)
            installed["done"] = True
            return subprocess.CompletedProcess(args, 0, "", "")
        with patch.dict(sys.modules), patch.object(builtins, "__import__", no_pdfium(installed)), \
                patch.object(subprocess, "run", run):
            for m in [m for m in list(sys.modules) if m.startswith("pypdfium2")]:
                del sys.modules[m]
            self.assertTrue(pdf_ocr.available())
        self.assertEqual(calls[0][1:4], ["-m", "pip", "install"])
        self.assertIn(pdf_ocr.PDFIUM_PIN, calls[0])

    def test_frozen_does_not_install_and_says_reinstall(self):
        installed = {"done": False}
        with patch.object(builtins, "__import__", no_pdfium(installed)), patch.object(sys, "frozen", True, create=True), \
                patch.object(subprocess, "run", side_effect=AssertionError("설치본에서 pip를 부르면 안 됨")):
            self.assertFalse(pdf_ocr.available())
            with self.assertRaises(pdf_ocr.OcrError) as cm:
                pdf_ocr._open(os.devnull)
        self.assertIn("최신판을 다시 설치", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
