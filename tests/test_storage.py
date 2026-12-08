import json
import tempfile
import unittest
from pathlib import Path

from interview_studio.editing import EditSession
from interview_studio.storage import ORIGINAL_FILE, StorageError, Workspace, audio_fingerprint

from .helpers import make_result

FP = audio_fingerprint(b"some audio bytes")


class StorageTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "ws"
        self.ws = Workspace(self.root)

    def test_fingerprint(self):
        self.assertEqual(FP, audio_fingerprint(b"some audio bytes"))
        self.assertNotEqual(FP, audio_fingerprint(b"other"))
        self.assertEqual(len(FP), 16)

    def test_roundtrip_original_and_edited(self):
        result = make_result()
        self.ws.save_original(FP, result)
        s = EditSession.from_result(result)
        s.set_text(1, "네 만나 뵙게 되어 반갑습니다")
        s.rename_speaker("SPEAKER_00", "기자")
        self.ws.save_edited(FP, s)
        loaded = self.ws.load(FP)
        self.assertEqual(loaded.to_dict(), s.to_dict())
        self.assertEqual(loaded.original[1].text, "네 만나서 반갑습니다")
        self.assertEqual(loaded.result.warnings, ["테스트 경고"])
        self.assertTrue(loaded.result.diarized)

    def test_original_file_untouched_by_edits(self):
        self.ws.save_original(FP, make_result())
        path = self.root / FP / ORIGINAL_FILE
        before = path.read_bytes()
        s = EditSession.from_result(make_result())
        s.set_text(0, "고침")
        self.ws.save_edited(FP, s)
        s.set_text(0, "또 고침")
        self.ws.save_edited(FP, s)
        self.assertEqual(path.read_bytes(), before)

    def test_load_without_edits_gives_fresh_session(self):
        self.ws.save_original(FP, make_result())
        s = self.ws.load(FP)
        self.assertEqual(s.changed_indices(), [])

    def test_rerun_archives_previous_work(self):
        self.ws.save_original(FP, make_result())
        s = EditSession.from_result(make_result())
        s.set_text(0, "소중한 편집")
        self.ws.save_edited(FP, s)
        self.ws.save_original(FP, make_result())          # 같은 파일을 다시 녹취
        self.assertFalse((self.root / FP / "edited.json").exists())
        archived = list((self.root / FP / "archive").glob("*/edited.json"))
        self.assertEqual(len(archived), 1)
        self.assertIn("소중한 편집", archived[0].read_text(encoding="utf-8"))
        self.assertEqual(len(list((self.root / FP / "archive").glob("*/original.json"))), 1)

    def test_save_edited_requires_original(self):
        with self.assertRaises(StorageError):
            self.ws.save_edited(FP, EditSession.from_result(make_result()))

    def test_bad_fingerprint_rejected(self):
        for bad in ("../etc", "", "ABC", "zz" * 8, "a/b" * 4):
            with self.assertRaises(StorageError):
                self.ws.exists(bad)

    def test_mismatched_edit_file_rejected(self):
        self.ws.save_original(FP, make_result())
        self.ws.save_edited(FP, EditSession.from_result(make_result()))
        path = self.root / FP / ORIGINAL_FILE
        data = json.loads(path.read_text(encoding="utf-8"))
        data["result"]["segments"][0]["text"] = "누군가 원본을 바꿈"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(StorageError):
            self.ws.load(FP)

    def test_corrupt_files_raise_storage_error(self):
        self.ws.save_original(FP, make_result())
        (self.root / FP / ORIGINAL_FILE).write_text("{not json", encoding="utf-8")
        with self.assertRaises(StorageError):
            self.ws.load(FP)
        self.assertIsNone(self.ws.summary(FP))

    def test_summary(self):
        self.assertIsNone(self.ws.summary(FP))
        self.ws.save_original(FP, make_result())
        s = EditSession.from_result(make_result())
        s.set_text(0, "고침")
        self.ws.save_edited(FP, s)
        info = self.ws.summary(FP)
        self.assertEqual((info["source_name"], info["segments"], info["modified"]), ("interview.mp3", 4, 1))
        self.assertTrue(info["saved_at"])


if __name__ == "__main__":
    unittest.main()
