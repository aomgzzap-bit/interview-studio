import dataclasses
import unittest

from interview_studio import qa
from interview_studio.analysis import build_view, quote
from interview_studio.editing import EditSession
from interview_studio.models import Segment, SpeakerTurn, TranscriptResult
from tests.fixture_interview import make_interview_session


def session_from(lines, names=None):
    segs = [Segment(s, e, t, "SPEAKER_0" + str(spk)) for spk, s, e, t in lines]
    turns = [SpeakerTurn(x.start, x.end, x.speaker) for x in segs]
    es = EditSession.from_result(TranscriptResult("x.wav", segs, turns, 900.0, "ko", True, True))
    for k, v in (names or {}).items():
        es.rename_speaker(k, v)
    return es


BUDGET = [
    (0, 800.0, 805.0, "이번 추가경정 예산은 어떻게 편성하셨습니까?"),
    (1, 807.0, 820.0, "이번 추경 예산으로 환경 분야에 139억 4500만원을 편성했습니다."),
    (1, 821.0, 826.0, "작년 환경 분야 예산은 100억 원이었습니다."),
    (0, 830.0, 833.0, "날씨 이야기는 그만하죠."),
]


class QATest(unittest.TestCase):
    def setUp(self):
        self.view = build_view(make_interview_session())

    def test_number_value_is_verbatim_substring(self):
        r = qa.answer(self.view, "물가가 몇 퍼센트 올랐다고 했지?")
        self.assertEqual(r.status, qa.FOUND)
        vals = [quote(self.view, v.ref) for v in r.values]
        self.assertEqual(vals, ["5.2%"])
        for v in r.values:
            seg = self.view.segments[v.ref.idx].text
            self.assertIn(quote(self.view, v.ref), seg)
        qa.verify(r, self.view)

    def test_evidence_quote_equals_transcript_text(self):
        r = qa.answer(self.view, "정부가 예산을 어떻게 한다고 했어?")
        for e in r.evidences:
            self.assertEqual(quote(self.view, e.ref), self.view.segments[e.ref.idx].text)

    def test_no_evidence_says_none_and_no_values(self):
        r = qa.answer(self.view, "화성 탐사 예산은 얼마?")
        self.assertEqual(r.status, qa.NONE)
        self.assertEqual((r.evidences, r.values), ([], []))

    def test_empty_and_stopword_only_question(self):
        with self.assertRaises(qa.QAError):
            qa.answer(self.view, "   ")
        r = qa.answer(self.view, "뭐라고 했지?")
        self.assertEqual(r.status, qa.NONE)

    def test_partial_match_is_weak_not_found(self):
        r = qa.answer(self.view, "물가와 화성 탐사에 대해 뭐라고 했나")
        self.assertNotEqual(r.status, qa.FOUND)

    def test_yes_no_not_judged(self):
        r = qa.answer(self.view, "정부가 예산을 확대한다고 했지?")
        self.assertIn(qa.NOTE_YESNO, r.notes)
        self.assertEqual(r.values, [])

    def test_session_not_mutated(self):
        es = make_interview_session()
        before = [(s.start, s.end, s.text, s.speaker) for s in es.named_segments("edited")]
        qa.answer(build_view(es), "물가가 몇 퍼센트 올랐다고 했지?")
        after = [(s.start, s.end, s.text, s.speaker) for s in es.named_segments("edited")]
        self.assertEqual(before, after)

    def test_verify_detects_changed_transcript_and_bad_ref(self):
        r = qa.answer(self.view, "물가가 몇 퍼센트 올랐다고 했지?")
        es = make_interview_session()
        es.set_text(1, "물가가 지난해보다 약 6.0% 올랐고 서민 부담이 가장 큰 문제입니다.")
        with self.assertRaises(qa.QAError):
            qa.verify(r, build_view(es))
        bad = dataclasses.replace(r, values=[dataclasses.replace(r.values[0], ref=dataclasses.replace(r.values[0].ref, end=9999))])
        with self.assertRaises(Exception):
            qa.verify(bad, self.view)

    def test_edited_vs_original_use_their_own_text(self):
        es = make_interview_session()
        es.set_text(1, "물가가 지난해보다 약 6.0% 올랐고 서민 부담이 가장 큰 문제입니다.")
        ed = qa.answer(build_view(es, "edited"), "물가가 몇 퍼센트 올랐다고 했지?")
        og = qa.answer(build_view(es, "original"), "물가가 몇 퍼센트 올랐다고 했지?")
        self.assertEqual([quote(build_view(es, "edited"), v.ref) for v in ed.values], ["6.0%"])
        self.assertEqual([quote(build_view(es, "original"), v.ref) for v in og.values], ["5.2%"])


class BudgetTest(unittest.TestCase):
    def setUp(self):
        self.view = build_view(session_from(BUDGET, {"SPEAKER_00": "기자", "SPEAKER_01": "환경부 차관"}))

    def test_user_example_amount_and_timestamp(self):
        r = qa.answer(self.view, "환경부 차관이 이번에 예산 얼마 추경했다고 했지?")
        self.assertEqual(r.status, qa.FOUND)
        top = r.evidences[0]
        self.assertEqual(top.ref.idx, 1)
        self.assertEqual(quote(self.view, r.values[0].ref), "139억 4500만원")
        self.assertEqual(top.speaker_terms, ("환경부", "차관"))
        self.assertGreaterEqual(top.start, 807.0)
        self.assertLessEqual(top.end, 820.0)

    def test_synonym_matches_other_spelling(self):
        r = qa.answer(self.view, "추가경정 얼마 편성했어?")
        self.assertIn(1, [e.ref.idx for e in r.evidences])

    def test_speaker_name_boost_needs_text_match(self):
        r = qa.answer(self.view, "환경부 차관이 날씨에 대해 뭐라고 했나")
        for e in r.evidences:
            self.assertTrue(e.matched_terms)  # 화자명만으로 근거가 되지 않는다

    def test_conflicting_values_flagged_not_chosen(self):
        r = qa.answer(self.view, "환경 분야 예산은 얼마였나")
        self.assertTrue(r.conflict)
        self.assertEqual(r.distinct_values, 2)
        self.assertIn(qa.NOTE_CONFLICT, r.notes)
        self.assertEqual(len(r.values), 2)

    def test_same_value_different_spacing_not_conflict(self):
        v = build_view(session_from([
            (1, 1.0, 5.0, "예산은 139억 4500만 원이었습니다."),
            (1, 6.0, 9.0, "정리하면 예산은 139억4500만원입니다."),
        ]))
        r = qa.answer(v, "예산은 얼마였어?")
        self.assertFalse(r.conflict)
        self.assertEqual(r.distinct_values, 1)

    def test_answer_missing_a_term_is_weak(self):
        v = build_view(session_from([
            (0, 1.0, 4.0, "추경 예산은 얼마입니까?"),
            (1, 5.0, 9.0, "이번 추경으로 139억 원을 편성했습니다."),
        ]))
        r = qa.answer(v, "추경 예산 얼마야?")
        self.assertIn(r.status, (qa.WEAK, qa.FOUND))
        self.assertEqual(r.evidences[0].ref.idx, 1)  # 값이 있는 답변이 앞
        self.assertEqual(quote(v, r.values[0].ref), "139억 원")

    def test_answer_in_next_sentence_is_weak_with_context(self):
        v = build_view(session_from([
            (0, 1.0, 4.0, "추경 규모가 얼마입니까?"),
            (1, 5.0, 8.0, "139억 원입니다."),
        ]))
        r = qa.answer(v, "추경 규모는 얼마야?")
        self.assertNotEqual(r.status, qa.FOUND)  # 문맥에 기댄 값은 '확인 필요'

    def test_question_sentence_ranked_below_answer(self):
        r = qa.answer(self.view, "추경 예산은 얼마?")
        self.assertEqual(r.evidences[0].ref.idx, 1)


if __name__ == "__main__":
    unittest.main()


class CoverageTest(unittest.TestCase):
    def test_low_coverage_evidence_is_not_listed(self):
        view = build_view(make_interview_session())
        r = qa.answer(view, "교수가 가구 수를 얼마라고 했나요")
        self.assertTrue(r.evidences)
        for e in r.evidences:
            self.assertGreaterEqual(e.coverage, qa.MIN_COVERAGE)
        self.assertEqual([e.ref.idx for e in r.evidences], [5])


class RankingTest(unittest.TestCase):
    def test_partial_term_match_is_exactly_weak(self):
        view = build_view(make_interview_session())
        r = qa.answer(view, "물가 대책 화성")
        self.assertEqual(r.status, qa.WEAK)
        self.assertIn(qa.NOTE_WEAK, r.notes)

    def test_answer_outranks_equally_matching_question(self):
        view = build_view(session_from([
            (0, 1.0, 4.0, "추경 예산 100억 원이 맞습니까?"),
            (1, 5.0, 8.0, "추경 예산은 139억 원입니다."),
        ]))
        r = qa.answer(view, "추경 예산은 얼마야?")
        self.assertEqual(r.evidences[0].ref.idx, 1)
