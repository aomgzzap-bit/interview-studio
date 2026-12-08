import copy
import re
import unittest

from interview_studio import analysis as A
from interview_studio import analysis_rules as R
from interview_studio.korean_text import find_all, stem

from .fixture_interview import LINES, make_interview_session


class KoreanTextTest(unittest.TestCase):
    def test_stem(self):
        self.assertEqual(stem("물가가"), "물가")
        self.assertEqual(stem("소비자는"), "소비자")
        self.assertEqual(stem("투자했습니다"), "투자")
        self.assertEqual(stem("AI"), "ai")

    def test_find_all_ignores_spacing_and_returns_original_span(self):
        text = "물가 상승이 문제입니다"
        (a, b), = find_all(text, "물가상승")
        self.assertEqual(text[a:b], "물가 상승")

    def test_word_start_only_by_default(self):
        self.assertEqual(find_all("비소비 소비자는", "소비"), [(4, 6)])
        self.assertEqual(len(find_all("비소비 소비자는", "소비", anywhere=True)), 2)


class NumberTest(unittest.TestCase):
    def nums(self, text):
        s = make_interview_session()
        s.set_text(11, text)
        v = A.build_view(s)
        return [(A.quote(v, n.ref), n.category) for n in A.find_numbers(v) if n.ref.idx == 11]

    def test_common_forms(self):
        self.assertEqual(self.nums("실업률은 3.5% 였고 1,200명이 참여했습니다"), [("3.5%", "비율"), ("1,200명", "수량")])
        self.assertEqual(self.nums("약 3억 원 규모입니다"), [("3억 원", "금액")])
        self.assertEqual(self.nums("삼십 퍼센트 늘었습니다"), [("삼십 퍼센트", "비율")])
        self.assertEqual(self.nums("세 명이 참석했습니다"), [("세 명", "수량")])

    def test_false_positive_guards(self):
        # 일상 표현의 '이건', '사건', '일관성' 은 숫자로 보지 않는다
        self.assertEqual(self.nums("이건 중요한 사건입니다 일관성이 필요합니다"), [])
        # 단위 없는 한 자리 숫자도 통계로 보지 않는다
        self.assertEqual(self.nums("3번 문제입니다 제 의견은 2 입니다"), [])

    def test_approx_flag(self):
        s = make_interview_session()
        v = A.build_view(s)
        by_text = {A.quote(v, n.ref): n for n in A.find_numbers(v)}
        self.assertTrue(by_text["5.2%"].approx)       # '약 5.2%'
        self.assertFalse(by_text["두 배"].approx)


class RuleRegressionTest(unittest.TestCase):
    """실제 구어체에서 확인된 오탐(잘못 표시)·누락을 고정해 두는 테스트."""

    def codes(self, text):
        return {c for c, (_l, p) in R.FACTCHECK_RULES.items() if p.search(text)}

    def numbers(self, text):
        return [m.group().rstrip() for m in R.NUMBER_RE.finditer(text)]

    def test_everyday_words_are_not_flagged(self):
        for text in ("하늘 아래 새로운 건 없습니다", "최대한 빨리 하겠습니다", "최소한의 안전장치", "전무님이 오셨습니다",
                     "직원들 사기가 떨어졌습니다", "김철수라고 합니다", "부정적으로 봅니다"):
            self.assertEqual(self.codes(text), set(), text)

    def test_real_signals_are_still_flagged(self):
        self.assertIn("ALLEGATION", self.codes("대출 사기 혐의로 수사 중입니다"))
        self.assertIn("ABSOLUTE", self.codes("늘 그랬습니다"))
        self.assertIn("ABSOLUTE", self.codes("단 한 번도 없었습니다"))
        self.assertIn("HEARSAY", self.codes("그가 안 된다고 합니다"))
        self.assertIn("ABSOLUTE", self.codes("역대 최고 기록입니다"))

    def test_numbers_chained_and_spaced(self):
        self.assertEqual(self.numbers("올해 예산은 약 1조 2천억 원입니다"), ["1조 2천억 원"])
        self.assertEqual(self.numbers("구십 구 퍼센트입니다"), ["구십 구 퍼센트"])
        self.assertEqual(self.numbers("이십 삼 명이 참석"), ["이십 삼 명"])
        self.assertEqual(self.numbers("2023년 3월 15일"), ["2023년", "3월", "15일"])
        self.assertEqual(self.numbers("100미터 달리기"), ["100미터"])

    def test_numbers_do_not_match_everyday_phrases(self):
        for text in ("이 사건은 중요합니다", "이건 큰 사건입니다", "이 명단에는 없습니다", "일 년에 두 번"):
            self.assertEqual(self.numbers(text), [], text)

    def test_number_span_has_no_trailing_space(self):
        s = make_interview_session()
        s.set_text(11, "예산은 1조 2천억 원 규모입니다")
        v = A.build_view(s)
        vals = [A.quote(v, n.ref) for n in A.find_numbers(v) if n.ref.idx == 11]
        self.assertEqual(vals, ["1조 2천억 원"])


class FactCheckTest(unittest.TestCase):
    def setUp(self):
        self.s = make_interview_session()
        self.v = A.build_view(self.s)
        self.items = {f.ref.idx: f for f in A.fact_check_items(self.v)}

    def codes(self, idx):
        return {r.code for r in self.items[idx].reasons}

    def test_rules_fire(self):
        self.assertTrue({"HEARSAY", "ALLEGATION"} <= self.codes(7))
        self.assertTrue({"ABSOLUTE", "HEDGE", "LOWCONF"} <= self.codes(8))
        self.assertIn("ATTRIB", self.codes(5))
        self.assertIn("NUMERIC", self.codes(1))

    def test_plain_sentences_not_flagged(self):
        self.assertNotIn(11, self.items)  # 날씨 이야기
        self.assertNotIn(0, self.items)

    def test_trigger_spans_are_real_substrings(self):
        for f in self.items.values():
            text = self.v.segments[f.ref.idx].text
            for r in f.reasons:
                for a, b in r.spans:
                    self.assertTrue(text[a:b].strip())

    def test_labels_are_fixed_templates(self):
        known = {lab for lab, _ in R.FACTCHECK_RULES.values()} | {
            R.FC_NUMERIC_LABEL, R.FC_LOWCONF_LABEL, R.FC_UNKNOWN_SPEAKER_LABEL, R.FC_APPROX_LABEL}
        for f in self.items.values():
            for r in f.reasons:
                self.assertIn(r.label, known)

    def test_id_changes_when_text_is_edited(self):
        before = self.items[7].id
        self.s.set_text(7, "수정된 문장입니다 불법 의혹이 있습니다")
        after = {f.ref.idx: f.id for f in A.fact_check_items(A.build_view(self.s))}
        self.assertNotEqual(before, after[7])

    def test_unknown_speaker_flagged(self):
        s = make_interview_session()
        s.edited[11].speaker = "UNKNOWN"
        s.result.segments[11].speaker = "UNKNOWN"
        items = {f.ref.idx: f for f in A.fact_check_items(A.build_view(s))}
        self.assertIn("UNKNOWN_SPEAKER", {r.code for r in items[11].reasons})


class KeyStatementTest(unittest.TestCase):
    def setUp(self):
        self.v = A.build_view(make_interview_session())
        self.keys = A.key_statements(self.v, top_n=5)

    def test_questions_and_chitchat_excluded(self):
        idxs = {k.ref.idx for k in self.keys}
        self.assertFalse(idxs & {0, 3, 6, 11})
        self.assertIn(1, idxs)

    def test_quote_is_verbatim_transcript(self):
        for k in self.keys:
            self.assertEqual(A.quote(self.v, k.ref), LINES[k.ref.idx][3])

    def test_each_has_reason_and_original_time(self):
        for k in self.keys:
            self.assertTrue(k.reason_codes)
            seg = self.v.segments[k.ref.idx]
            self.assertEqual((seg.start, seg.end), (LINES[k.ref.idx][1], LINES[k.ref.idx][2]))

    def test_question_with_topic_words_is_penalised_out(self):
        # 3번 문장은 질문이지만 반복 주제어(정부·대책)를 포함한다 → 감점으로 빠져야 한다
        keys = A.key_statements(self.v, top_n=20)
        self.assertNotIn(3, {k.ref.idx for k in keys})
        self.assertNotIn(0, {k.ref.idx for k in keys})

    def test_speaker_filter_and_top_n(self):
        self.assertEqual(len(A.key_statements(self.v, top_n=2)), 2)
        self.assertEqual(A.key_statements(self.v, speakers=["기자"]), [])

    def test_terms_are_substrings_of_the_statement(self):
        for k in self.keys:
            text = A.quote(self.v, k.ref)
            for t in k.terms:
                self.assertIn(t, text)


class SearchTest(unittest.TestCase):
    def setUp(self):
        self.v = A.build_view(make_interview_session())

    def test_hits_and_time_ranges(self):
        r = A.search_keywords(self.v, ["물가"], merge_gap=30)
        self.assertEqual(r.counts["물가"], 5)
        self.assertEqual([(round(x.start), round(x.end), x.hit_count) for x in r.ranges], [(0, 12, 2), (50, 78, 3)])
        for h in r.hits:
            self.assertEqual(A.quote(self.v, h.ref), "물가")

    def test_hit_time_is_word_level_inside_segment(self):
        r = A.search_keywords(self.v, ["서민"])
        h = r.hits[0]
        seg = self.v.segments[h.ref.idx]
        self.assertTrue(h.precise)
        self.assertTrue(seg.start <= h.start < h.end <= seg.end)
        self.assertGreater(h.start, seg.start)  # 문장 시작이 아니라 단어 위치

    def test_require_all(self):
        both = A.search_keywords(self.v, ["물가", "임금"], require_all=True)
        self.assertEqual(len(both.ranges), 1)
        self.assertLessEqual(both.ranges[0].start, 70.0)
        none = A.search_keywords(self.v, ["물가", "날씨"], require_all=True, merge_gap=10)
        self.assertEqual(none.ranges, ())

    def test_speaker_filter_and_missing(self):
        self.assertEqual(A.search_keywords(self.v, ["물가"], speakers=["기자"]).counts["물가"], 1)
        self.assertEqual(A.search_keywords(self.v, ["존재하지않는말"]).hits, ())
        self.assertEqual(A.search_keywords(self.v, ["", "  "]).hits, ())


class TopicTest(unittest.TestCase):
    def setUp(self):
        self.v = A.build_view(make_interview_session())

    def test_lexicon_shows_evidence_words_and_skips_unmatched(self):
        topics = {t.label: t for t in A.classify(self.v, R.DEFAULT_TOPIC_LEXICON, "lexicon")}
        self.assertIn("경제·산업", topics)
        item = topics["경제·산업"].items[0]
        self.assertIn(item.matched[0], A.quote(self.v, item.ref))
        covered = A.unclassified(self.v, topics.values())
        self.assertIn(11, covered)  # 날씨 이야기는 어디에도 억지로 넣지 않는다

    def test_custom_topics_and_multi_label(self):
        t = A.classify(self.v, {"주거": ["월세", "전세"], "부담": ["부담", "월세"]})
        both = [i.ref.idx for x in t for i in x.items]
        self.assertEqual(both.count(2), 2)  # 두 주제에 모두 속함

    def test_auto_topics_use_words_from_the_interview(self):
        topics = A.auto_topics(self.v)
        self.assertTrue(topics)
        all_text = " ".join(s.text for s in self.v.segments)
        for t in topics:
            self.assertIn(t.label, all_text)
            for i in t.items:
                for m in i.matched:
                    self.assertIn(m, A.quote(self.v, i.ref))


class InvariantTest(unittest.TestCase):
    def test_analysis_does_not_mutate_session(self):
        s = make_interview_session()
        before = copy.deepcopy(s.to_dict()), copy.deepcopy(s.result)
        A.analyze(A.build_view(s))
        self.assertEqual(s.to_dict(), before[0])
        self.assertEqual(s.result, before[1])

    def test_view_is_frozen(self):
        v = A.build_view(make_interview_session())
        with self.assertRaises(Exception):
            v.segments[0].text = "변조"

    def test_every_reference_resolves_to_original_text(self):
        s = make_interview_session()
        v = A.build_view(s)
        res = A.analyze(v)
        A.verify(res, v)
        for r in A._refs(res):
            piece = A.quote(v, r)
            self.assertIn(piece, LINES[r.idx][3])

    def test_verify_detects_stale_result(self):
        s = make_interview_session()
        res = A.analyze(A.build_view(s))
        s.set_text(1, "완전히 다른 문장입니다 정말로")
        with self.assertRaises(A.AnalysisError):
            A.verify(res, A.build_view(s))

    def test_verify_checks_hash_even_when_findings_are_unaffected(self):
        s = make_interview_session()
        res = A.analyze(A.build_view(s))
        s.set_text(11, "그냥 날씨 이야기를 합니다 오늘은 맑습니다")  # 분석 항목에 영향이 없는 문장
        with self.assertRaises(A.AnalysisError) as cm:
            A.verify(res, A.build_view(s))
        self.assertIn("바뀌어", str(cm.exception))

    def test_original_vs_edited_versions(self):
        s = make_interview_session()
        s.set_text(1, "수정한 문장입니다 물가 이야기")
        ve, vo = A.build_view(s, "edited"), A.build_view(s, "original")
        self.assertEqual(ve.segments[1].text, "수정한 문장입니다 물가 이야기")
        self.assertEqual(vo.segments[1].text, LINES[1][3])
        self.assertNotEqual(ve.hash, vo.hash)

    def test_speaker_names_are_display_names(self):
        v = A.build_view(make_interview_session())
        self.assertEqual({s.speaker for s in v.segments}, {"기자", "김 교수"})

    def test_bad_ref(self):
        v = A.build_view(make_interview_session())
        with self.assertRaises(A.AnalysisError):
            A.quote(v, A.Ref(99, 0, 1))
        with self.assertRaises(A.AnalysisError):
            A.quote(v, A.Ref(0, 0, 999))


if __name__ == "__main__":
    unittest.main()
