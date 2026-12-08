import json
import tempfile
import unittest
from pathlib import Path

from interview_studio import analysis as A
from interview_studio.notes import AnalysisState, NoteError, build_annotations, parse_timestamp
from interview_studio.storage import ANALYSIS_FILE, ORIGINAL_FILE, EDITED_FILE, StorageError, Workspace
from interview_studio.timeline import build_timeline_html

from .fixture_interview import LINES, make_interview_session

FP = "0123456789abcdef"


class ParseTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_timestamp("83"), 83)
        self.assertEqual(parse_timestamp("1:23"), 83)
        self.assertEqual(parse_timestamp("01:02:03"), 3723)
        self.assertEqual(parse_timestamp("1:23.5"), 83.5)
        for bad in ("", "abc", "1:2:3:4", "-5", "1::2"):
            with self.assertRaises(NoteError):
                parse_timestamp(bad)


class MemoTest(unittest.TestCase):
    def setUp(self):
        self.s = make_interview_session()
        self.v = A.build_view(self.s)
        self.st = AnalysisState()

    def test_add_by_index_and_by_time(self):
        m1 = self.st.add_memo(self.v, "  후속 취재 필요 ", idx=4)
        self.assertEqual((m1.idx, m1.time, m1.text), (4, LINES[4][1], "후속 취재 필요"))
        m2 = self.st.add_memo(self.v, "여기서 표정이 달라짐", time=51.2)  # 8번 문장(50.5~56) 안
        self.assertEqual(m2.idx, 8)
        self.assertEqual(m2.time, 51.2)
        m3 = self.st.add_memo(self.v, "침묵 구간", time=90.0)   # 문장 사이 → 바로 앞 문장
        self.assertEqual(m3.idx, 10)

    def test_validation(self):
        for kw in ({"text": "", "idx": 0}, {"text": "x", "idx": 99}, {"text": "x"}, {"text": "x" * 6000, "idx": 0},
                   {"text": "x", "idx": 0, "time": -1}):
            with self.assertRaises(NoteError):
                self.st.add_memo(self.v, **kw)

    def test_update_delete_and_order(self):
        a = self.st.add_memo(self.v, "b", idx=5)
        b = self.st.add_memo(self.v, "a", idx=1)
        self.assertEqual([m.text for m in self.st.memos_sorted()], ["a", "b"])
        self.assertTrue(self.st.update_memo(a.id, "수정"))
        self.assertFalse(self.st.update_memo(a.id, "수정"))
        self.assertTrue(self.st.delete_memo(b.id))
        self.assertFalse(self.st.delete_memo(b.id))

    def test_memo_never_changes_transcript(self):
        before = self.s.to_dict()
        self.st.add_memo(self.v, "메모", idx=1)
        self.assertEqual(self.s.to_dict(), before)

    def test_review_status_roundtrip_and_reset_on_edit(self):
        items = {f.ref.idx: f for f in A.fact_check_items(self.v)}
        self.st.set_review(items[7].id, "확인 완료", "업체 측 확인")
        self.assertEqual(self.st.review(items[7].id).status, "확인 완료")
        with self.assertRaises(NoteError):
            self.st.set_review(items[7].id, "임의상태")
        self.s.set_text(7, "수정한 문장 입니다 불법 의혹")
        new_items = {f.ref.idx: f for f in A.fact_check_items(A.build_view(self.s))}
        self.assertEqual(self.st.review(new_items[7].id).status, "확인 필요")  # 초기화
        self.assertEqual(self.st.prune_reviews({f.id for f in new_items.values()}), 1)

    def test_custom_topics(self):
        self.st.set_custom_topic(" 주거  비용 ", ["월세", " 전세 ", ""])
        self.assertEqual(self.st.custom_topics, {"주거 비용": ["월세", "전세"]})
        with self.assertRaises(NoteError):
            self.st.set_custom_topic("", ["a"])
        self.assertTrue(self.st.delete_custom_topic("주거 비용"))

    def test_dict_roundtrip_and_corrupt(self):
        self.st.add_memo(self.v, "메모", idx=2)
        self.st.set_review("abc", "보류", "x")
        self.st.set_custom_topic("t", ["k"])
        again = AnalysisState.from_dict(json.loads(json.dumps(self.st.to_dict())))
        self.assertEqual(again.to_dict(), self.st.to_dict())
        with self.assertRaises(NoteError):
            AnalysisState.from_dict({"memos": [{"id": 1}]})
        # 알 수 없는 상태 값은 기본값으로
        self.assertEqual(AnalysisState.from_dict({"reviews": {"k": {"status": "???"}}}).review("k").status, "확인 필요")


class StorageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Workspace(self.tmp.name)
        self.s = make_interview_session()
        self.ws.save_original(FP, self.s.result)
        self.v = A.build_view(self.s)

    def test_save_load_keeps_originals_untouched(self):
        d = Path(self.tmp.name) / FP
        before = (d / ORIGINAL_FILE).read_bytes()
        st = AnalysisState()
        st.add_memo(self.v, "메모", idx=1)
        self.ws.save_analysis(FP, st)
        self.assertEqual((d / ORIGINAL_FILE).read_bytes(), before)
        self.assertFalse((d / EDITED_FILE).exists())
        self.assertEqual(self.ws.load_analysis(FP).memos[0].text, "메모")
        self.assertEqual(oct((d / ANALYSIS_FILE).stat().st_mode & 0o777), "0o600")

    def test_missing_is_empty_and_requires_original(self):
        self.assertEqual(self.ws.load_analysis(FP).memos, [])
        with self.assertRaises(StorageError):
            self.ws.save_analysis("fedcba9876543210", AnalysisState())

    def test_corrupt_and_mismatch(self):
        d = Path(self.tmp.name) / FP
        (d / ANALYSIS_FILE).write_text("{not json", encoding="utf-8")
        with self.assertRaises(StorageError):
            self.ws.load_analysis(FP)
        self.ws.save_analysis(FP, AnalysisState())
        payload = json.loads((d / ANALYSIS_FILE).read_text())
        payload["original_sha256"] = "0" * 64
        (d / ANALYSIS_FILE).write_text(json.dumps(payload))
        with self.assertRaises(StorageError):
            self.ws.load_analysis(FP)

    def test_rerun_archives_analysis_too(self):
        st = AnalysisState()
        st.add_memo(self.v, "옛 메모", idx=1)
        self.ws.save_analysis(FP, st)
        self.ws.save_original(FP, self.s.result)  # 같은 파일 재녹취
        d = Path(self.tmp.name) / FP
        self.assertFalse((d / ANALYSIS_FILE).exists())
        self.assertEqual(len(list((d / "archive").glob(f"*/{ANALYSIS_FILE}"))), 1)
        self.assertEqual(self.ws.load_analysis(FP).memos, [])


class AnnotationTest(unittest.TestCase):
    def setUp(self):
        self.s = make_interview_session()
        self.v = A.build_view(self.s)
        self.res = A.analyze(self.v)
        self.st = AnalysisState()
        self.st.add_memo(self.v, "<script>alert(1)</script> 메모", idx=7, time=43.0)

    def test_kinds_and_fixed_labels(self):
        anns = build_annotations(self.v, self.res, self.st, show_topic=True)
        kinds = {a.kind for a in anns}
        self.assertEqual(kinds, {"key", "fact", "number", "topic", "memo"})
        for a in anns:
            if a.kind != "memo":  # 도구 문구에는 발언 원문이 들어가지 않는다
                for line in (x[3] for x in LINES):
                    self.assertNotIn(line, a.label + a.detail)

    def test_reviewed_item_gets_done_style(self):
        fid = [f for f in self.res.fact_checks if f.ref.idx == 5][0].id
        self.st.set_review(fid, "확인 완료")
        anns = build_annotations(self.v, self.res, self.st)
        done = [a for a in anns if a.kind == "fact_done"]
        self.assertEqual([a.label for a in done], ["✔ 확인 완료"])
        html_ = build_timeline_html(self.s.named_segments("edited"), None, self.s.speaker_order(), anns)
        self.assertIn("chip chip-done", html_)

    def test_stale_result_is_not_shown(self):
        self.s.set_text(1, "바뀐 문장입니다 물가 이야기")
        anns = build_annotations(A.build_view(self.s), self.res, self.st)
        self.assertEqual({a.kind for a in anns}, {"memo"})

    def test_toggle_flags(self):
        anns = build_annotations(self.v, self.res, self.st, show_key=False, show_fact=False, show_number=False, show_memo=False)
        self.assertEqual(anns, [])

    def test_timeline_renders_annotations_escaped_and_separate(self):
        anns = build_annotations(self.v, self.res, self.st)
        segs = self.s.named_segments("edited")
        html_ = build_timeline_html(segs, None, self.s.speaker_order(), anns)
        self.assertIn("📝 기자 메모", html_)
        self.assertIn("도구 분석", html_)
        self.assertIn("⚠ 확인 필요", html_)
        self.assertNotIn("<script>alert(1)</script>", html_)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_)
        self.assertIn('data-t="43.000"', html_)
        self.assertIn('id="chkAnn"', html_)

    def test_timeline_unchanged_without_annotations(self):
        segs = self.s.named_segments("edited")
        plain = build_timeline_html(segs, None, self.s.speaker_order())
        self.assertNotIn('id="chkAnn"', plain)   # 컨트롤 요소가 없다(스크립트는 있어도 무방)
        self.assertNotIn('class="memo"', plain)
        self.assertNotIn('class="chips"', plain)

    def test_annotation_follows_filtered_segments(self):
        anns = build_annotations(self.v, self.res, self.st)
        only = [s for s in self.s.named_segments("edited") if s.speaker == "기자"]
        html_ = build_timeline_html(only, None, self.s.speaker_order(), anns)
        self.assertNotIn("기자 메모", html_)  # 필터로 빠진 발언의 메모는 표시되지 않는다


if __name__ == "__main__":
    unittest.main()
