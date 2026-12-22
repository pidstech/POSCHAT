# SPDX-FileCopyrightText: 2026 Beomjoon Kim
# SPDX-License-Identifier: AGPL-3.0-only
"""2.9.7 보안: 공유 드라이브가 악의적인 참가자·서버의 항목을 받아도 안전한가(이름, 되돌리기, 지우기, 링크, 멈춤)."""
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import account  # noqa: E402
import e2e  # noqa: E402
import room_drive  # noqa: E402

RID = "room-id-0123456789"


class FakeServer:
    """account.drive_list/get를 흉내 내는 서버. 항목을 마음대로 만들 수 있다(악의적인 서버·참가자)."""

    def __init__(self, key):
        self.key, self.entries, self.bodies, self.seq = key, [], {}, 0

    def put(self, path, data=None, ver=1, deleted=None, by="b@example.com", meta_deleted=None, seq=None):
        self.seq = seq or self.seq + 1
        entry = e2e.drive_entry(self.key, RID, path)
        meta = {"path": path, "by": by, "at": 1.0, **({"ver": ver} if ver is not None else {})}
        if data is not None:
            meta.update(sha=hashlib.sha256(data).hexdigest(), size=len(data))
            self.bodies[entry] = (self.seq, e2e.drive_seal_file(data, self.key, RID, entry))
        if meta_deleted is not None:
            meta["deleted"] = meta_deleted
        elif data is None:
            meta["deleted"] = True
        self.entries = [e for e in self.entries if e["entry"] != entry]
        self.entries.append({"entry": entry, "seq": self.seq, "meta": e2e.room_seal(meta, self.key, RID), "size": 1,
                             "deleted": data is None if deleted is None else deleted, "by": by})
        return entry

    def drive_list(self, rid, after):
        return {"entries": sorted([e for e in self.entries if e["seq"] > after], key=lambda e: e["seq"]),
                "more": False, "used": 0, "cap": 1}

    def drive_get(self, rid, entry):
        seq, body = self.bodies[entry]
        return {"seq": seq, "body": body}


class DriveSecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name) / "room"
        self.folder.mkdir()
        self.key = e2e.new_room_key()
        self.server = FakeServer(self.key)
        self.patches = [patch.object(account, "drive_list", self.server.drive_list),
                        patch.object(account, "drive_get", self.server.drive_get)]
        for p in self.patches:
            p.start()
        self.d = room_drive.Drive(RID, self.key, self.folder, "a@example.com")

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_names_that_hide_extensions_or_break_windows_are_refused(self):
        for bad in ("invoice‮gpj.exe", "a​.txt", "CON", "aux.txt", "nul", "COM1.log", "x/" + "a" * 130,
                    "venv/Lib/site-packages/evil.pth", "__pycache__/x.cpython-312.pyc", "node_modules/a.js", ".git/hooks/x",
                    "a/" * 60 + "b", "../x", "a/../b"):
            self.assertFalse(room_drive.valid(bad), bad)
        for good in ("보고서.md", "결과/plot.png", "src/main.py", "console.txt", "auxiliary.txt"):
            self.assertTrue(room_drive.valid(good), good)
        self.server.put("invoice‮gpj.exe", b"MZ")
        self.d.pull()
        self.assertEqual(list(self.folder.iterdir()), [p for p in self.folder.iterdir() if p.name == ".poschat"])

    def test_server_cannot_roll_back_or_fake_a_delete(self):
        self.server.put("보고서.md", b"v1", ver=1)
        self.d.pull()
        self.server.put("보고서.md", b"v2", ver=2)
        self.d.pull()
        f = self.folder / "보고서.md"
        self.assertEqual(f.read_bytes(), b"v2")
        self.server.put("보고서.md", b"v1", ver=1)                 # 옛 암호문을 새 번호로 다시 내민다
        self.d.pull()
        self.assertEqual(f.read_bytes(), b"v2")
        self.server.put("보고서.md", b"v2", ver=3, deleted=True, meta_deleted=False)   # 서버만 '지움'이라고 한다
        self.d.pull()
        self.assertTrue(f.exists())
        # 진짜 지우기(참가자가 지움, 더 새 버전): 바로 없애지 않고 휴지통으로 옮긴다
        self.server.put("보고서.md", None, ver=3)
        self.d.pull()
        self.assertFalse(f.exists())
        trashed = list((self.folder / room_drive.TRASH).rglob("보고서.md"))
        self.assertEqual([p.read_bytes() for p in trashed], [b"v2"])

    def test_entries_from_older_apps_still_sync(self):
        self.server.put("a.txt", b"v1", ver=1)
        self.d.pull()
        e = self.server.put("a.txt", b"old app", ver=None)          # 2.9.6 앱(ver 없음), 시각이 같으면(되풀이) 거절
        self.d.pull()
        self.assertEqual((self.folder / "a.txt").read_bytes(), b"v1")
        meta = {"path": "a.txt", "by": "c@example.com", "at": 5.0, "sha": hashlib.sha256(b"old app").hexdigest(), "size": 7}
        self.server.seq += 1
        self.server.bodies[e] = (self.server.seq, e2e.drive_seal_file(b"old app", self.key, RID, e))
        self.server.entries[-1].update(seq=self.server.seq, meta=e2e.room_seal(meta, self.key, RID))
        self.d.pull()
        self.assertEqual((self.folder / "a.txt").read_bytes(), b"old app")
        self.assertEqual(self.d.files["a.txt"]["ver"], 1)            # 아는 버전을 이어 간다
        self.server.put("a.txt", b"v2", ver=2)
        self.d.pull()
        self.assertEqual((self.folder / "a.txt").read_bytes(), b"v2")

    def test_one_bad_entry_does_not_stop_sync(self):
        self.server.put("a", b"file")
        self.server.put("a/b", b"under a file")                    # 'a'가 파일이라 폴더를 만들 수 없다
        self.server.put("later.txt", b"ok")
        self.d.pull()
        self.assertEqual((self.folder / "later.txt").read_bytes(), b"ok")
        self.assertEqual(self.d.state["cursor"], self.server.seq)
        self.assertTrue(self.d.state["retry"])                     # 못 쓴 항목은 다음에 다시

    def test_links_are_not_uploaded_or_followed(self):
        secret = Path(self.tmp.name) / "id_rsa"
        secret.write_text("PRIVATE")
        os.symlink(secret, self.folder / "key.txt")
        out, _ = room_drive.scan(self.folder)
        self.assertNotIn("key.txt", out)
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        os.symlink(outside, self.folder / "linked")                 # 링크된 폴더로 밖에 쓰지 않는다
        self.server.put("linked/x.txt", b"pwn")
        self.d.pull()
        self.assertFalse((outside / "x.txt").exists())

    def test_pulled_files_record_server_checked_author(self):
        self.server.put("a.txt", b"x", by="b@example.com")
        self.server.entries[-1]["meta"] = e2e.room_seal({"path": "a.txt", "by": "host@example.com", "at": 1.0, "ver": 1,
                                                          "sha": hashlib.sha256(b"x").hexdigest(), "size": 1}, self.key, RID)
        self.d.pull()
        self.assertEqual(self.d.files["a.txt"]["by"], "b@example.com")   # 암호문 안의 자기 신고(host)가 아니라 서버가 확인한 회원


if __name__ == "__main__":
    unittest.main()
