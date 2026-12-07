# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""POSCHAT CLI 배포(2.4): 실행 파일의 CLI 진입(poschat·cli 인자), Windows 사용자 PATH 글 다루기,
spec에 콘솔용 poschat.exe 더하기, macOS·Linux의 ~/.local/bin/poschat 실행 스크립트."""
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.modules.setdefault("webview", types.SimpleNamespace(FOLDER_DIALOG=20))

import build_installer  # noqa: E402
import main  # noqa: E402
import win_path  # noqa: E402

SPEC = """# -*- mode: python ; coding: utf-8 -*-


a = Analysis(['C:\\\\src\\\\main.py'], pathex=[], binaries=[], datas=[])
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='PostechChat',
    debug=False,
    console=False,
    icon=['C:\\\\src\\\\assets\\\\icon.ico'],
    version='C:\\\\build\\\\version-PostechChat.exe.txt',
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    name='PostechChat',
)
"""


class CliArgsTests(unittest.TestCase):
    def test_poschat_executable_name(self):
        self.assertEqual(main.cli_args([r"C:\Apps\PostechChat\poschat.exe", "질문"]), ["질문"])
        self.assertEqual(main.cli_args(["/usr/local/bin/poschat"]), [])

    def test_cli_argument(self):
        self.assertEqual(main.cli_args(["PostechChat", "cli", "-m", "x"]), ["-m", "x"])

    def test_builtin_mcp_server_goes_to_the_app_path(self):
        # poschat.exe가 sys.executable이면 내장 MCP 서버도 poschat.exe --mcp-server 이름으로 뜬다
        self.assertIsNone(main.cli_args([r"C:\x\poschat.exe", "--mcp-server", "office"]))

    def test_app_arguments_are_not_cli(self):
        for argv in (["PostechChat"], ["PostechChat", "--selftest"], ["PostechChat.exe", "--uninstall"], []):
            self.assertIsNone(main.cli_args(argv))


class WinPathTests(unittest.TestCase):
    def test_add_once(self):
        value = r"C:\Windows;%USERPROFILE%\bin"
        added = win_path.with_folder(value, r"C:\Users\a\AppData\Local\Programs\PostechChat")
        self.assertEqual(added, value + r";C:\Users\a\AppData\Local\Programs\PostechChat")
        self.assertEqual(win_path.with_folder(added, r"c:\users\a\appdata\local\programs\postechchat\\"), added)
        self.assertEqual(win_path.with_folder(added, '"C:\\Users\\a\\AppData\\Local\\Programs\\PostechChat"'), added)

    def test_add_to_empty(self):
        self.assertEqual(win_path.with_folder("", r"C:\P"), r"C:\P")
        self.assertEqual(win_path.with_folder(None, r"C:\P"), r"C:\P")

    def test_remove_keeps_other_entries(self):
        value = r"C:\A;C:\P\;%USERPROFILE%\bin;c:\p"
        self.assertEqual(win_path.without_folder(value, r"C:\P"), r"C:\A;%USERPROFILE%\bin")
        self.assertEqual(win_path.without_folder(r"C:\P", r"C:\P"), "")


class SpecTests(unittest.TestCase):
    def test_adds_a_console_poschat_exe_to_the_same_collect(self):
        out = build_installer.add_cli_exe(SPEC, r"C:\build\version-poschat.exe.txt")
        compile(out, "spec", "exec")   # 올바른 파이썬
        exe, cli = out.split("exe_cli = EXE(", 1)
        self.assertIn("console=False", exe)
        self.assertIn("name='poschat'", cli)
        self.assertIn("console=True", cli)
        self.assertIn(r"version='C:\\build\\version-poschat.exe.txt'", cli)
        self.assertIn("coll = COLLECT(\n    exe,\n    exe_cli,", out)
        self.assertEqual(out.count("name='PostechChat'"), 2)   # 앱 실행 파일과 앱 폴더 이름은 그대로

    def test_unexpected_spec_stops_the_build(self):
        with self.assertRaises(SystemExit):
            build_installer.add_cli_exe(SPEC.replace("console=False", "console=True"))


@unittest.skipIf(os.name == "nt", "실행 스크립트는 macOS·Linux용")
class LauncherTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.script = self.home / ".local" / "bin" / "poschat"

    def test_creates_an_executable_script_that_passes_arguments(self):
        target = self.home / "앱 폴더" / "POSCHAT's.AppImage"
        target.parent.mkdir()
        target.write_text('#!/bin/sh\nprintf "%s|" "$@"\n')
        target.chmod(0o755)
        self.assertEqual(main.register_cli_launcher(str(target), self.home), self.script)
        self.assertTrue(os.access(self.script, os.X_OK))
        out = subprocess.run([str(self.script), "질문 하나", "-m", "x"], capture_output=True, text=True).stdout
        self.assertEqual(out, "cli|질문 하나|-m|x|")

    def test_updates_its_own_script_but_not_a_users_file(self):
        main.register_cli_launcher("/old/POSCHAT.AppImage", self.home)
        self.assertEqual(main.register_cli_launcher("/new/POSCHAT.AppImage", self.home), self.script)
        self.assertIn("/new/POSCHAT.AppImage", self.script.read_text())
        self.assertIsNone(main.register_cli_launcher("/new/POSCHAT.AppImage", self.home))   # 같으면 다시 쓰지 않는다
        self.script.write_text("#!/bin/sh\necho mine\n")
        self.assertIsNone(main.register_cli_launcher("/new/POSCHAT.AppImage", self.home))
        self.assertEqual(self.script.read_text(), "#!/bin/sh\necho mine\n")

    def test_no_target_outside_packaged_apps(self):
        with patch.dict(os.environ, {"APPIMAGE": ""}), patch.object(sys, "frozen", False, create=True):
            self.assertIsNone(main.register_cli_launcher(home=self.home))
        with patch.dict(os.environ, {"POSCHAT_NO_CLI_LINK": "1", "APPIMAGE": "/a/POSCHAT.AppImage"}):
            self.assertIsNone(main.register_cli_launcher(home=self.home))
        self.assertFalse(self.script.exists())

    @unittest.skipUnless(sys.platform == "darwin", "macOS")
    def test_mac_skips_disk_image_paths(self):
        with patch.object(sys, "frozen", True, create=True), \
                patch.object(sys, "executable", "/Volumes/POSCHAT/PostechChat.app/Contents/MacOS/PostechChat"):
            self.assertIsNone(main._cli_launcher_target())


class CliRunTests(unittest.TestCase):
    def test_without_console_streams(self):
        import cli
        with patch.object(sys, "stdout", None):
            self.assertEqual(cli.run(["--version"]), cli.EXIT_USAGE)


if __name__ == "__main__":
    unittest.main()
