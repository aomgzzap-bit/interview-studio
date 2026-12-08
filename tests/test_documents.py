import csv
import io
import json
import unittest
import zipfile

from docx import Document
from docx.oxml.ns import qn

from interview_studio import documents as D
from interview_studio.editing import EditSession

from .helpers import make_result


def make_session() -> EditSession:
    s = EditSession.from_result(make_result())
    s.rename_speaker("SPEAKER_00", "기자")
    s.rename_speaker("SPEAKER_01", "홍길동 교수")
    s.set_text(1, "네 만나 뵙게 되어 영광입니다")
    return s


def docx_text(data: bytes) -> str:
    doc = Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs]
    for t in doc.tables:
        for row in t.rows:
            parts.extend(c.text for c in row.cells)
    return "\n".join(parts)


class TxtTest(unittest.TestCase):
    def test_edited_and_original_are_separate(self):
        s = make_session()
        edited = D.build_txt(s, "edited")
        original = D.build_txt(s, "original")
        self.assertIn("영광입니다", edited)
        self.assertNotIn("영광입니다", original)
        self.assertIn("만나서 반갑습니다", original)
        self.assertIn("— 편집본", edited.splitlines()[0])
        self.assertIn("— 원본", original.splitlines()[0])

    def test_has_timestamps_and_speaker_names(self):
        txt = D.build_txt(make_session(), "edited", "sentence")
        self.assertIn("[00:00:00 → 00:00:03] 기자: 안녕하세요 반갑습니다", txt)
        self.assertIn("[00:00:03 → 00:00:06] 홍길동 교수: 네 만나 뵙게 되어 영광입니다", txt)

    def test_turn_grouping_merges_consecutive_same_speaker(self):
        s = make_session()
        turn = D.build_txt(s, "edited", "turn", gap=2.0)
        sent = D.build_txt(s, "edited", "sentence")
        body = lambda t: [l for l in t.splitlines() if l.startswith("[")]
        self.assertEqual(len(body(sent)), 4)
        self.assertEqual(len(body(turn)), 3)  # 교수의 두 문장(간격 0.5초)이 한 묶음
        self.assertIn("[00:00:03 → 00:00:08] 홍길동 교수: 네 만나 뵙게 되어 영광입니다 오늘 주제는 무엇인가요", turn)

    def test_speaker_filter(self):
        txt = D.build_txt(make_session(), "edited", "sentence", only_speakers=["홍길동 교수"])
        self.assertNotIn("기자:", txt)
        self.assertEqual(len([l for l in txt.splitlines() if l.startswith("[")]), 2)

    def test_invalid_args(self):
        with self.assertRaises(ValueError):
            D.build_txt(make_session(), "draft")
        with self.assertRaises(ValueError):
            D.build_txt(make_session(), "edited", "paragraph")


class CsvTest(unittest.TestCase):
    def parse(self, data: bytes):
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))
        return list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))

    def test_edited_csv(self):
        rows = self.parse(D.build_csv(make_session(), "edited"))
        self.assertEqual(rows[0], ["번호", "시작", "종료", "시작(초)", "종료(초)", "화자", "문장", "수정됨"])
        self.assertEqual(rows[2][:3], ["2", "00:00:03", "00:00:06"])
        self.assertEqual(rows[2][5:], ["홍길동 교수", "네 만나 뵙게 되어 영광입니다", "Y"])
        self.assertEqual(rows[1][-1], "")

    def test_original_csv_has_same_numbers_without_edits(self):
        edited = self.parse(D.build_csv(make_session(), "edited"))
        original = self.parse(D.build_csv(make_session(), "original"))
        self.assertNotIn("수정됨", original[0])
        self.assertEqual([r[0] for r in edited], [r[0] for r in original])
        self.assertEqual(original[2][6], "네 만나서 반갑습니다")

    def test_formula_like_cells_are_neutralised(self):
        s = make_session()
        s.set_text(0, "-5도까지 내려갑니다")
        s.set_text(3, "=SUM(A1:A2)")
        rows = self.parse(D.build_csv(s, "edited"))
        self.assertEqual(rows[1][6], "'-5도까지 내려갑니다")
        self.assertEqual(rows[4][6], "'=SUM(A1:A2)")
        self.assertEqual(rows[2][6], "네 만나 뵙게 되어 영광입니다")  # 일반 문장은 그대로

    def test_filter_keeps_original_numbers(self):
        rows = self.parse(D.build_csv(make_session(), "edited", only_speakers=["기자"]))
        self.assertEqual([r[0] for r in rows[1:]], ["1", "4"])


class DocxTest(unittest.TestCase):
    def setUp(self):
        self.s = make_session()
        self.edited = D.build_docx(self.s, "edited", "sentence")
        self.original = D.build_docx(self.s, "original", "sentence")

    def test_valid_docx_zip(self):
        for data in (self.edited, self.original):
            self.assertTrue(zipfile.is_zipfile(io.BytesIO(data)))
            self.assertIsNone(zipfile.ZipFile(io.BytesIO(data)).testzip())

    def test_contains_timestamps_speakers_and_text(self):
        text = docx_text(self.edited)
        self.assertIn("[00:00:00 – 00:00:03]", text)
        self.assertIn("[00:00:20 – 00:00:22]", text)
        self.assertIn("기자", text)
        self.assertIn("홍길동 교수", text)
        self.assertIn("안녕하세요 반갑습니다", text)

    def test_edited_and_original_differ(self):
        self.assertIn("영광입니다", docx_text(self.edited))
        self.assertNotIn("영광입니다", docx_text(self.original))
        self.assertIn("만나서 반갑습니다", docx_text(self.original))
        self.assertNotIn("만나서 반갑습니다", docx_text(self.edited))
        self.assertIn("1개 문장 수정", docx_text(self.edited))
        self.assertNotIn("문장 수정", docx_text(self.original))

    def test_summary_table(self):
        doc = Document(io.BytesIO(self.edited))
        summary = [t for t in doc.tables if t.rows[0].cells[0].text == "화자"][0]
        rows = {r.cells[0].text: [c.text for c in r.cells] for r in summary.rows[1:]}
        self.assertEqual(rows["기자"], ["기자", "2회", "2개", "00:00:05", "55.6%"])
        self.assertEqual(rows["홍길동 교수"], ["홍길동 교수", "1회", "2개", "00:00:04", "44.4%"])

    def test_no_summary_when_not_diarized(self):
        s = EditSession.from_result(make_result(diarized=False))
        doc = Document(io.BytesIO(D.build_docx(s, "edited")))
        self.assertFalse([t for t in doc.tables if t.rows[0].cells[0].text == "화자"])

    def test_korean_font_and_page_number_and_properties(self):
        doc = Document(io.BytesIO(self.edited))
        rfonts = doc.styles["Normal"].element.rPr.rFonts
        self.assertEqual(rfonts.get(qn("w:eastAsia")), "맑은 고딕")
        footer_xml = doc.sections[0].footer._element.xml
        self.assertIn("PAGE", footer_xml)
        self.assertEqual(doc.core_properties.author, "Interview Studio")
        self.assertIn("녹취록", doc.core_properties.title)
        self.assertIsNone(doc.styles["Title"].element.pPr.find(qn("w:pBdr")))

    def test_special_characters_are_kept_as_text(self):
        s = make_session()
        s.set_text(0, "<b>굵게</b> & \"따옴표\" $100 {중괄호}")
        text = docx_text(D.build_docx(s, "edited", "sentence"))
        self.assertIn("<b>굵게</b> & \"따옴표\" $100 {중괄호}", text)

    def test_filter_and_empty(self):
        text = docx_text(D.build_docx(self.s, "edited", "sentence", only_speakers=["기자"]))
        self.assertIn("기자 의 발언만 포함", text)
        self.assertNotIn("오늘 주제는", text)
        empty = docx_text(D.build_docx(self.s, "edited", "sentence", only_speakers=["없는 화자"]))
        self.assertIn("표시할 발언이 없습니다", empty.replace("(", "").replace(")", ""))


class SrtAndMarkdownTest(unittest.TestCase):
    """기존 앱이 제공하던 SRT/Markdown 내보내기가 편집본·원본 구분과 함께 유지되는지 확인."""

    def test_srt_edited_vs_original(self):
        s = make_session()
        edited, original = D.build_srt(s, "edited"), D.build_srt(s, "original")
        self.assertTrue(edited.startswith("1\n00:00:00,000 --> 00:00:03,000\n기자: 안녕하세요 반갑습니다"))
        self.assertIn("홍길동 교수: 네 만나 뵙게 되어 영광입니다", edited)
        self.assertIn("홍길동 교수: 네 만나서 반갑습니다", original)
        self.assertEqual(edited.count("-->"), 4)

    def test_srt_filter(self):
        srt = D.build_srt(make_session(), "edited", only_speakers=["기자"])
        self.assertEqual(srt.count("-->"), 2)
        self.assertNotIn("홍길동", srt)

    def test_markdown(self):
        s = make_session()
        md = D.build_md(s, "edited", "turn")
        self.assertTrue(md.startswith("# interview 녹취록 (편집본)"))
        self.assertIn("**홍길동 교수** `00:00:03`", md)
        self.assertIn("영광입니다", md)
        self.assertNotIn("영광입니다", D.build_md(s, "original"))


class JsonAndBundleTest(unittest.TestCase):
    def test_json_contains_both_versions_and_raw_ids(self):
        data = json.loads(D.build_json(make_session()))
        self.assertEqual(data["original"]["segments"][1]["text"], "네 만나서 반갑습니다")
        self.assertEqual(data["edited"]["edited"][1]["text"], "네 만나 뵙게 되어 영광입니다")
        self.assertEqual(data["original"]["segments"][0]["speaker"], "SPEAKER_00")
        self.assertEqual(data["edited"]["speaker_names"]["SPEAKER_00"], "기자")

    def test_bundle(self):
        data = D.build_bundle(make_session(), "turn")
        z = zipfile.ZipFile(io.BytesIO(data))
        expected = [f"interview_{v}.{ext}" for v in ("편집본", "원본") for ext in ("docx", "txt", "csv", "srt", "md")]
        expected.append("interview_세션.json")
        self.assertEqual(sorted(z.namelist()), sorted(expected))
        self.assertIn("영광입니다", z.read("interview_편집본.txt").decode("utf-8"))
        self.assertNotIn("영광입니다", z.read("interview_원본.txt").decode("utf-8"))
        self.assertIn("영광입니다", docx_text(z.read("interview_편집본.docx")))

    def test_file_names_are_safe(self):
        s = make_session()
        s.result.source_name = 'b:c*"d".mp3'
        self.assertEqual(D.file_name(s, "edited", "docx"), "b_c__d__편집본.docx")
        s.result.source_name = "../../evil.mp3"  # 경로 부분은 버리고 파일 이름만 사용
        self.assertEqual(D.file_name(s, "edited", "txt"), "evil_편집본.txt")
        s.result.source_name = ""
        self.assertEqual(D.file_name(s, "original", "txt"), "interview_원본.txt")


if __name__ == "__main__":
    unittest.main()
