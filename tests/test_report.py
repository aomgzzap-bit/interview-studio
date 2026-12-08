import io
import re
import unittest
import zipfile

from docx import Document
from docx.oxml.ns import qn

from interview_studio import analysis as A
from interview_studio import report as RP
from interview_studio.notes import AnalysisState

from .fixture_interview import LINES, make_interview_session

TEXTS = [l[3] for l in LINES]


def build(session=None, memo=True, review=True, search=True, **kw):
    s = session or make_interview_session()
    v = A.build_view(s, kw.pop("which", "edited"))
    r = A.analyze(v)
    st = AnalysisState()
    if memo:
        st.add_memo(v, "업체 측에 확인 전화 필요 <b>&</b>", idx=7, time=43.5)
        st.set_custom_topic("주거", ["월세", "전세"])
    if review:
        fid = [f for f in r.fact_checks if f.ref.idx == 7][0].id
        st.set_review(fid, "확인 완료", "업체 해명 확보")
    sr = [A.search_keywords(v, ["물가"]), A.search_keywords(v, ["없는말"])] if search else []
    return s, v, r, st, sr


def paragraphs_with_fill(doc, fill):
    out = []
    for p in doc.element.body.iter(qn("w:p")):
        shd = p.find(qn("w:pPr") + "/" + qn("w:shd"))
        if shd is not None and shd.get(qn("w:fill")) == fill:
            out.append("".join(t.text or "" for t in p.iter(qn("w:t"))))
    return out


def cells_with_fill(doc, fill):
    out = []
    for tc in doc.element.body.iter(qn("w:tc")):
        shd = tc.find(qn("w:tcPr") + "/" + qn("w:shd"))
        if shd is not None and shd.get(qn("w:fill")) == fill:
            out.append("".join(t.text or "" for t in tc.iter(qn("w:t"))))
    return out


class MarkdownReportTest(unittest.TestCase):
    def setUp(self):
        s, v, r, st, sr = build()
        self.md = RP.build_report_md(s, v, r, st, sr)

    def test_quotes_are_verbatim(self):
        quotes = [RP.md_unescape(l[2:]) for l in self.md.splitlines() if l.startswith("> ") and not l.startswith("> -")
                  and "이 보고서를 읽는 법" not in l]
        quotes = [q for q in quotes if q.strip()]
        self.assertGreater(len(quotes), 10)
        for q in quotes:
            self.assertIn(q, TEXTS)

    def test_sections_and_distinction_markers(self):
        for h in ("1. 한눈에 보기", "2. 핵심 발언 후보", "3. 추가 사실 확인이 필요한 부분", "4. 숫자·통계 언급",
                  "5. 주제별 발언", "6. 키워드 검색", "7. 기자 메모", "8. 분석 방법과 한계"):
            self.assertIn(h, RP.md_unescape(self.md))
        self.assertIn("생성형 AI를 사용하지 않았", self.md)
        self.assertIn("\\[분석\\]", self.md)
        self.assertIn("\\[기자 메모\\]", self.md)

    def test_every_key_statement_has_original_timestamp(self):
        s, v, r, st, sr = build()
        for k in r.key_statements:
            seg = v.segments[k.ref.idx]
            self.assertIn(RP.md_escape(RP._stamp(v, k.ref.idx)), self.md)
            self.assertTrue(re.search(r"\d\d:\d\d:\d\d", RP._stamp(v, k.ref.idx)))

    def test_memo_is_separate_and_marked(self):
        text = RP.md_unescape(self.md)
        self.assertIn("**[기자 메모] ▶ 00:00:43** — 업체 측에 확인 전화 필요 <b>&</b>", text)
        # 메모 내용은 인용(>) 줄에 들어가지 않는다
        self.assertFalse([l for l in text.splitlines() if l.startswith(">") and "확인 전화" in l])

    def test_review_status_shown(self):
        self.assertIn("업체 해명 확보", self.md)
        self.assertIn("☑ 확인 완료", RP.md_unescape(self.md))
        self.assertIn("☐ 확인 필요", RP.md_unescape(self.md))


class DocxReportTest(unittest.TestCase):
    def setUp(self):
        self.s, self.v, self.r, self.st, self.sr = build()
        self.st.add_memo(self.v, "핵심 발언에 단 메모", idx=1)
        self.data = RP.build_report_docx(self.s, self.v, self.r, self.st, self.sr)
        self.doc = Document(io.BytesIO(self.data))

    def test_valid_zip_and_fonts(self):
        z = zipfile.ZipFile(io.BytesIO(self.data))
        self.assertIsNone(z.testzip())
        self.assertEqual(self.doc.styles["Normal"].element.rPr.rFonts.get(qn("w:eastAsia")), "맑은 고딕")
        self.assertIn("PAGE", self.doc.sections[0].footer._element.xml)
        self.assertIn("규칙 기반", self.doc.core_properties.comments)

    def test_quote_blocks_are_verbatim(self):
        quotes = [q for q in paragraphs_with_fill(self.doc, RP.QUOTE_FILL)]
        self.assertGreater(len(quotes), 10)
        for q in quotes:
            self.assertIn(q, TEXTS)  # 굵게 표시를 위해 run 이 나뉘어도 이어 붙이면 원문과 정확히 같다
        for c in cells_with_fill(self.doc, RP.QUOTE_FILL):
            self.assertTrue(any(c in t for t in TEXTS), c)  # 표의 원문 칸: 문장 전체 또는 숫자 조각

    def test_tool_text_uses_analysis_label_and_never_quotes(self):
        for p in self.doc.paragraphs:
            if p.runs and p.runs[0].text.startswith("[분석]"):
                for t in TEXTS:
                    self.assertNotIn(t, p.text)

    def test_memo_paragraphs(self):
        memos = paragraphs_with_fill(self.doc, RP.MEMO_FILL)
        # 7장에 2개 + 핵심 발언(#2) 아래에 1개
        self.assertEqual(len(memos), 3)
        for m in memos:
            self.assertTrue(m.startswith("[기자 메모] ▶ "))
        self.assertEqual(sum("업체 측에 확인 전화 필요 <b>&</b>" in m for m in memos), 1)
        self.assertEqual(sum("핵심 발언에 단 메모" in m for m in memos), 2)
        self.assertIn("업체 해명 확보", cells_with_fill(self.doc, RP.MEMO_FILL))

    def test_ppr_child_order_is_schema_valid(self):
        order = ["pStyle", "keepNext", "pBdr", "shd", "spacing", "ind", "jc", "rPr"]
        for ppr in self.doc.element.body.iter(qn("w:pPr")):
            tags = [c.tag.split("}")[1] for c in ppr]
            known = [t for t in tags if t in order]
            self.assertEqual(known, sorted(known, key=order.index), tags)

    def test_timestamps_and_numbers_present(self):
        text = "\n".join(p.text for p in self.doc.paragraphs)
        self.assertIn("#5 [00:00:23 – 00:00:31]", text)
        tables = "\n".join(c.text for t in self.doc.tables for row in t.rows for c in row.cells)
        self.assertIn("5.2%", tables)
        self.assertIn("삼십 퍼센트", tables)
        self.assertIn("1,200만 가구", tables)

    def test_header_rows_repeat(self):
        self.assertIn("tblHeader", self.data and zipfile.ZipFile(io.BytesIO(self.data)).read("word/document.xml").decode())


class ReportBehaviorTest(unittest.TestCase):
    def test_stale_analysis_is_refused_even_if_findings_unchanged(self):
        s, v, r, st, sr = build()
        s.set_text(11, "그냥 날씨 이야기를 합니다 오늘은 맑습니다")
        with self.assertRaises(A.AnalysisError):
            RP.build_report_model(s, A.build_view(s), r, st, sr)

    def test_raw_markdown_escapes_formatting_characters(self):
        s = make_interview_session()
        s.set_text(1, "물가가 약 5.2% 올랐고 <script>x</script> *별표* _밑줄_ [링크](x) 가장 큰 문제입니다")
        v = A.build_view(s)
        raw = RP.build_report_md(s, v, A.analyze(v))
        self.assertNotIn("<script>", raw)
        self.assertIn("\\<script\\>x\\</script\\>", raw)
        self.assertIn("\\*별표\\*", raw)
        self.assertIn("\\[링크\\]", raw)

    def test_stale_analysis_is_refused(self):
        s, v, r, st, sr = build()
        s.set_text(1, "바뀐 문장입니다 물가 이야기")
        with self.assertRaises(A.AnalysisError):
            RP.build_report_model(s, A.build_view(s), r, st, sr)

    def test_edited_sentence_is_disclosed_and_original_version_available(self):
        s = make_interview_session()
        s.set_text(1, "물가가 지난해보다 약 5.2% 올랐고 서민 부담이 가장 큰 문제 입니다.")
        _, v, r, st, sr = build(s, memo=False, review=False, search=False)
        md = RP.build_report_md(s, v, r, st, sr)
        self.assertIn("편집본: 이 문장은 자동 인식 원문과 다르게 수정되었습니다", md)
        self.assertIn("수정 1개", md)
        vo = A.build_view(s, "original")
        mo = RP.build_report_md(s, vo, A.analyze(vo), AnalysisState())
        self.assertIn("원본(자동 인식 그대로)", mo)
        self.assertNotIn("수정되었습니다", mo)

    def test_empty_state_report(self):
        _, v, r, st, sr = build(memo=False, review=False, search=False)
        s = make_interview_session()
        md = RP.build_report_md(s, v, r, st, sr)
        self.assertIn("입력된 메모가 없습니다", md)
        self.assertIn("실행한 검색이 없습니다", md)
        RP.build_report_docx(s, v, r, st, sr)  # 예외 없이 생성

    def test_no_findings_transcript(self):
        s = make_interview_session()
        for i in range(len(s)):
            s.set_text(i, "그냥 날씨 이야기를 하는 문장입니다")
        v = A.build_view(s)
        r = A.analyze(v)
        md = RP.build_report_md(s, v, r, AnalysisState())
        self.assertIn("선정된 핵심 발언이 없습니다", md)
        self.assertIn("발견된 숫자 표현이 없습니다", md)
        RP.build_report_docx(s, v, r, AnalysisState())

    def test_special_characters_stay_text(self):
        s = make_interview_session()
        s.set_text(1, "물가가 약 5.2% 올랐고 <script>x</script> & \"인용\" $100 {중괄호} 가장 큰 문제입니다")
        v = A.build_view(s)
        r = A.analyze(v)
        doc = Document(io.BytesIO(RP.build_report_docx(s, v, r)))
        self.assertIn("물가가 약 5.2% 올랐고 <script>x</script> & \"인용\" $100 {중괄호} 가장 큰 문제입니다",
                      "\n".join(paragraphs_with_fill(doc, RP.QUOTE_FILL)))
        md = RP.md_unescape(RP.build_report_md(s, v, r))
        self.assertIn("> 물가가 약 5.2% 올랐고 <script>x</script> & \"인용\" $100 {중괄호} 가장 큰 문제입니다", md)

    def test_search_section_has_time_ranges_and_hits(self):
        s, v, r, st, sr = build()
        md = RP.md_unescape(RP.build_report_md(s, v, r, st, sr))
        self.assertIn("검색어: 물가", md)
        self.assertIn("00:00:00 – 00:00:12", md)
        self.assertIn("언급된 곳이 없습니다", md)

    def test_large_topics_list_only_positions_beyond_the_cap(self):
        from interview_studio.editing import EditSession
        from interview_studio.models import Segment, TranscriptResult

        segs = [Segment(i * 5.0, i * 5.0 + 4.0, f"물가 이야기를 계속 하는 문장 번호 {i + 100} 입니다", "SPEAKER_00")
                for i in range(40)]
        s = EditSession.from_result(TranscriptResult("long.wav", segs, [], 200.0, "ko", True, True))
        v = A.build_view(s)
        r = A.analyze(v)
        md = RP.build_report_md(s, v, r)
        topic = md.split("## 5. 주제별 발언")[1].split("## 6.")[0]
        quotes = [l for l in topic.splitlines() if l.startswith("> ")]
        self.assertLessEqual(len(quotes), topic.count("■") * RP.MAX_QUOTES_PER_GROUP)
        self.assertIn("원문을 싣지 않은 나머지 25건", topic)
        self.assertIn("#16 00:01:15", topic)  # 싣지 않은 발언도 위치(번호·시각)는 남는다
        self.assertIn("#40 00:03:15", topic)
        RP.build_report_docx(s, v, r)

    def test_topics_can_be_excluded(self):
        s, v, r, st, sr = build()
        md = RP.build_report_md(s, v, r, st, sr, include_topics=False)
        self.assertNotIn("5. 주제별 발언", RP.md_unescape(md))


if __name__ == "__main__":
    unittest.main()
