# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.10 POSCHAT 전용 Python 받기: 해시가 맞아야 풀고, 폴더 밖을 가리키는 항목은 풀지 않는다."""
import hashlib
import io
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import py_runtime  # noqa: E402
import storage  # noqa: E402


def make_archive(path, evil=False):
    exe = "python/python.exe" if os.name == "nt" else "python/bin/python3"
    with tarfile.open(path, "w:gz") as tar:
        for name, data in ((exe, b"#!/bin/sh\necho hi\n"), ("python/lib/x.txt", b"x")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(data))
        if evil:
            info = tarfile.TarInfo("../escaped.txt")
            info.size = 1
            tar.addfile(info, io.BytesIO(b"!"))
            link = tarfile.TarInfo("python/link")
            link.type = tarfile.SYMTYPE
            link.linkname = "/etc/passwd"
            tar.addfile(link)
    data = Path(path).read_bytes()
    return len(data), hashlib.sha256(data).hexdigest()


class PyRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.saved = storage.APP_DIR
        storage.APP_DIR = self.root / "app"

    def tearDown(self):
        storage.APP_DIR = self.saved
        self.tmp.cleanup()

    def fake_build(self, archive, size, sha):
        return patch.object(py_runtime, "build", return_value=("py.tar.gz", archive.as_uri(), size, sha))

    def test_download_checks_hash_and_extracts_safely(self):
        archive = self.root / "py.tar.gz"
        size, sha = make_archive(archive, evil=True)
        self.assertEqual(py_runtime.installed(), "")
        with self.fake_build(archive, size, sha):
            exe = py_runtime.ensure()
        self.assertTrue(Path(exe).is_file())
        self.assertEqual(py_runtime.installed(), exe)
        self.assertFalse((storage.APP_DIR / "escaped.txt").exists())
        self.assertFalse((py_runtime.runtime_dir() / "python" / "link").exists())
        self.assertFalse(Path(str(py_runtime.runtime_dir()) + ".part").exists())

    def test_wrong_hash_is_rejected(self):
        archive = self.root / "py.tar.gz"
        size, _ = make_archive(archive)
        with self.fake_build(archive, size, "0" * 64), self.assertRaises(py_runtime.PyRuntimeError) as cm:
            py_runtime.ensure()
        self.assertIn("SHA-256", str(cm.exception))
        self.assertEqual(py_runtime.installed(), "")

    def test_every_supported_platform_has_a_pinned_build(self):
        for key, (triple, size, sha) in py_runtime.BUILDS.items():
            self.assertRegex(sha, r"^[0-9a-f]{64}$")
            self.assertGreater(size, 10_000_000)
            self.assertIn(triple.split("-")[0], ("x86_64", "aarch64"))
        with patch.object(py_runtime, "_platform", return_value=("windows", "x86_64")):
            name, url, _, _ = py_runtime.build()
        self.assertTrue(url.startswith("https://github.com/astral-sh/python-build-standalone/releases/download/"))
        self.assertIn("%2B", url)
        with patch.object(py_runtime, "_platform", return_value=("sunos", "sparc")):
            self.assertIsNone(py_runtime.build())


if __name__ == "__main__":
    unittest.main()
