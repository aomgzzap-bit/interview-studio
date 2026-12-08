import json
import unittest

from interview_studio import exporter
from interview_studio.models import Segment, format_srt_timestamp, format_timestamp

SEGS = [Segment(3.12, 7.4, "안녕하세요.", "기자"), Segment(8, 9.5, "네.", None)]


class ExporterTest(unittest.TestCase):
    def test_timestamps(self):
        self.assertEqual(format_timestamp(3661.5), "01:01:01")
        self.assertEqual(format_srt_timestamp(3661.5), "01:01:01,500")
        self.assertEqual(format_timestamp(-5), "00:00:00")

    def test_txt(self):
        txt = exporter.to_txt(SEGS)
        self.assertIn("[00:00:03 → 00:00:07] 기자: 안녕하세요.", txt)
        self.assertIn("] 네.", txt)  # 화자 없음 → 접두어 없음

    def test_srt(self):
        srt = exporter.to_srt(SEGS)
        self.assertTrue(srt.startswith("1\n00:00:03,120 --> 00:00:07,400\n기자: 안녕하세요."))
        self.assertIn("\n2\n00:00:08,000", srt)

    def test_csv_has_bom_and_korean(self):
        data = exporter.to_csv_bytes(SEGS)
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))
        self.assertIn("안녕하세요.", data.decode("utf-8-sig"))

    def test_json_keeps_korean(self):
        raw = exporter.to_json(SEGS, {"k": 1})
        self.assertIn("안녕하세요.", raw)
        self.assertEqual(json.loads(raw)["segments"][0]["speaker"], "기자")

    def test_markdown(self):
        self.assertIn("**기자** `00:00:03`", exporter.to_markdown(SEGS))


if __name__ == "__main__":
    unittest.main()
