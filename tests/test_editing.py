import unittest

from interview_studio.editing import (
    EditSession, filter_by_speakers, interpolate_gaps, remap_words, speaker_summary, timed_words,
)
from interview_studio.models import Segment, Word, result_to_dict

from .helpers import make_result, w


class OriginalPreservedTest(unittest.TestCase):
    def test_original_never_changes(self):
        result = make_result()
        before = result_to_dict(result)
        s = EditSession.from_result(result)
        s.set_text(0, "완전히 다른 문장")
        s.set_speaker(1, "SPEAKER_00")
        s.rename_speaker("SPEAKER_00", "기자")
        s.apply_edits({2: ("수정", "기자")})
        self.assertEqual(result_to_dict(s.result), before)      # 세션 안의 원본
        self.assertEqual(result_to_dict(result), before)        # 넘겨준 객체도 그대로
        s.reset_all()
        self.assertEqual(result_to_dict(s.result), before)

    def test_edited_is_independent_copy(self):
        s = EditSession.from_result(make_result())
        s.edited[0].text = "직접 수정"
        self.assertEqual(s.original[0].text, "안녕하세요 반갑습니다")

    def test_length_mismatch_rejected(self):
        with self.assertRaises(ValueError):
            EditSession(make_result(), edited=[])


class SpeakerNamesTest(unittest.TestCase):
    def setUp(self):
        self.s = EditSession.from_result(make_result())

    def test_default_names(self):
        self.assertEqual(self.s.display_name("SPEAKER_00"), "화자 1")
        self.assertEqual(self.s.display_name("SPEAKER_01"), "화자 2")
        self.assertEqual(self.s.speaker_choices(), ["화자 1", "화자 2"])

    def test_rename_applies_to_every_utterance_of_that_speaker(self):
        self.assertTrue(self.s.rename_speaker("SPEAKER_01", "  홍길동   교수 "))
        for which in ("edited", "original"):
            names = [x.speaker for x in self.s.named_segments(which)]
            self.assertEqual(names, ["화자 1", "홍길동 교수", "홍길동 교수", "화자 1"])

    def test_rename_follows_reassigned_segments(self):
        self.s.set_speaker(0, "SPEAKER_01")
        self.s.rename_speaker("SPEAKER_01", "답변자")
        self.assertEqual(self.s.named_segments()[0].speaker, "답변자")
        self.assertEqual(self.s.named_segments("original")[0].speaker, "화자 1")

    def test_blank_restores_default_and_unknown_id(self):
        self.s.rename_speaker("SPEAKER_00", "기자")
        self.assertTrue(self.s.rename_speaker("SPEAKER_00", "   "))
        self.assertEqual(self.s.display_name("SPEAKER_00"), "화자 1")
        self.assertFalse(self.s.rename_speaker("SPEAKER_99", "누구"))

    def test_same_name_is_noop_and_revision_stable(self):
        rev = self.s.revision
        self.assertFalse(self.s.rename_speaker("SPEAKER_00", "화자 1"))
        self.assertEqual(self.s.revision, rev)
        self.s.rename_speaker("SPEAKER_00", "기자")
        self.assertEqual(self.s.revision, rev + 1)

    def test_speaker_order_is_by_first_appearance(self):
        self.s.rename_speaker("SPEAKER_01", "교수")
        self.assertEqual(self.s.speaker_order(), {"화자 1": 0, "교수": 1})


class EditingTest(unittest.TestCase):
    def setUp(self):
        self.s = EditSession.from_result(make_result())

    def test_set_text_and_changed_indices(self):
        self.assertTrue(self.s.set_text(1, "네 만나 뵙게 되어 반갑습니다"))
        self.assertFalse(self.s.set_text(1, "네 만나 뵙게 되어 반갑습니다"))  # 같은 값
        self.assertFalse(self.s.set_text(1, "   "))                          # 빈 문장 거부
        self.assertEqual(self.s.changed_indices(), [1])
        self.assertTrue(self.s.is_modified(1))
        self.assertEqual(self.s.original[1].text, "네 만나서 반갑습니다")

    def test_set_speaker(self):
        self.assertTrue(self.s.set_speaker(0, "SPEAKER_01"))
        self.assertFalse(self.s.set_speaker(0, "SPEAKER_01"))
        self.assertFalse(self.s.set_speaker(0, "SPEAKER_99"))
        self.assertEqual(self.s.changed_indices(), [0])

    def test_set_speaker_ignored_without_diarization(self):
        s = EditSession.from_result(make_result(diarized=False))
        self.assertFalse(s.set_speaker(0, "SPEAKER_00"))
        self.assertEqual(s.speaker_ids(), [])

    def test_apply_edits_counts(self):
        counts = self.s.apply_edits({
            0: ("안녕하세요 반갑습니다!", None),
            1: (None, "화자 1"),       # 표시 이름으로 화자 재배정
            2: ("   ", None),          # 빈 문장 → 거부
            3: (None, "화자 1"),       # 이미 화자 1 → 변화 없음
            99: ("범위 밖", None),     # 잘못된 인덱스 → 거부
        })
        self.assertEqual(counts, {"text": 1, "speaker": 1, "rejected": 2})
        self.assertEqual(self.s.edited[1].speaker, "SPEAKER_00")

    def test_apply_edits_with_merged_names_keeps_raw_id(self):
        self.s.rename_speaker("SPEAKER_01", "화자 1")        # 두 화자의 표시 이름이 같아짐
        counts = self.s.apply_edits({0: (None, "화자 1"), 1: (None, "화자 1")})
        self.assertEqual(counts["speaker"], 0)
        self.assertEqual(self.s.edited[1].speaker, "SPEAKER_01")

    def test_reset(self):
        self.s.set_text(0, "바꿈")
        self.s.set_speaker(2, "SPEAKER_00")
        self.s.rename_speaker("SPEAKER_00", "기자")
        self.assertTrue(self.s.reset_segment(0))
        self.assertFalse(self.s.reset_segment(0))
        self.assertEqual(self.s.reset_all(), 1)
        self.assertEqual(self.s.changed_indices(), [])
        self.assertEqual(self.s.display_name("SPEAKER_00"), "기자")  # 이름은 유지

    def test_state_roundtrip(self):
        self.s.set_text(1, "네 만나 뵙게 되어 반갑습니다")
        self.s.set_speaker(3, "SPEAKER_01")
        self.s.rename_speaker("SPEAKER_00", "기자")
        restored = EditSession.from_dict(make_result(), self.s.to_dict())
        self.assertEqual(restored.to_dict(), self.s.to_dict())
        self.assertEqual(restored.changed_indices(), [1, 3])
        self.assertEqual(restored.display_name("SPEAKER_00"), "기자")
        self.assertEqual([x.estimated for x in restored.edited[1].words], [False, True, True, True, False])
        bad = self.s.to_dict()
        bad["edited"] = bad["edited"][:2]
        with self.assertRaises(ValueError):
            EditSession.from_dict(make_result(), bad)


class WordRemapTest(unittest.TestCase):
    OLD = [w("네", 3.5, 3.9), w("만나서", 4.0, 4.8), w("반갑습니다", 5.0, 5.9)]

    def test_unchanged_text_keeps_times(self):
        out = remap_words(self.OLD, "네 만나서 반갑습니다", 3.5, 6.0)
        self.assertEqual([(x.word, x.start, x.end, x.estimated) for x in out],
                         [("네", 3.5, 3.9, False), ("만나서", 4.0, 4.8, False), ("반갑습니다", 5.0, 5.9, False)])

    def test_changed_words_get_estimated_times_between_neighbours(self):
        out = remap_words(self.OLD, "네 만나 뵙게 되어 반갑습니다", 3.5, 6.0)
        self.assertEqual([x.word for x in out], ["네", "만나", "뵙게", "되어", "반갑습니다"])
        self.assertEqual([x.estimated for x in out], [False, True, True, True, False])
        mid = out[1:4]
        self.assertAlmostEqual(mid[0].start, 3.9)
        self.assertAlmostEqual(mid[-1].end, 5.0)
        for a, b in zip(mid, mid[1:]):
            self.assertLessEqual(a.end, b.start + 1e-9)

    def test_deleted_words_and_edge_cases(self):
        out = remap_words(self.OLD, "네 반갑습니다", 3.5, 6.0)
        self.assertEqual([(x.word, x.estimated) for x in out], [("네", False), ("반갑습니다", False)])
        self.assertEqual(remap_words(self.OLD, "   ", 3.5, 6.0), [])
        self.assertEqual(remap_words([], "새 문장", 0, 1), [])

    def test_all_new_text_spreads_over_segment(self):
        out = remap_words(self.OLD, "전혀 다른 말", 3.5, 6.0)
        self.assertTrue(all(x.estimated for x in out))
        self.assertAlmostEqual(out[0].start, 3.5)
        self.assertAlmostEqual(out[-1].end, 6.0)

    def test_reverting_text_restores_original_words(self):
        s = EditSession.from_result(make_result())
        s.set_text(1, "네 만나 뵙게 되어 반갑습니다")
        s.set_text(1, "네 만나서 반갑습니다")
        self.assertEqual(s.edited[1].words, s.original[1].words)
        self.assertEqual(s.changed_indices(), [])


class GapInterpolationTest(unittest.TestCase):
    def test_interpolate(self):
        out = interpolate_gaps([None, (1.0, 2.0), None, None, (5.0, 6.0), None], lo=0.0, hi=8.0)
        self.assertEqual(out[0], (0.0, 1.0, True))
        self.assertEqual(out[1], (1.0, 2.0, False))
        self.assertEqual(out[2], (2.0, 3.5, True))
        self.assertEqual(out[3], (3.5, 5.0, True))
        self.assertEqual(out[5], (6.0, 8.0, True))

    def test_timed_words_fills_untimed_numbers(self):
        seg = Segment(1.0, 4.0, "총 3 명", "A", [Word("총", 1.0, 1.5), Word("3"), Word("명", 3.0, 4.0)])
        got = timed_words(seg)
        self.assertEqual([(g[0], g[3]) for g in got], [("총", False), ("3", True), ("명", False)])
        self.assertAlmostEqual(got[1][1], 1.5)
        self.assertAlmostEqual(got[1][2], 3.0)

    def test_timed_words_empty(self):
        self.assertEqual(timed_words(Segment(0, 1, "x")), [])


class SummaryAndFilterTest(unittest.TestCase):
    def setUp(self):
        s = EditSession.from_result(make_result())
        s.rename_speaker("SPEAKER_01", "교수")
        self.named = s.named_segments()

    def test_summary_numbers(self):
        rows = {r["speaker"]: r for r in speaker_summary(self.named, gap=2.0)}
        self.assertEqual(list(rows), ["화자 1", "교수"])  # 첫 등장 순서
        self.assertEqual((rows["화자 1"]["turns"], rows["화자 1"]["sentences"]), (2, 2))
        self.assertAlmostEqual(rows["화자 1"]["seconds"], 5.0)
        self.assertEqual((rows["교수"]["turns"], rows["교수"]["sentences"]), (1, 2))  # 0.5초 간격 → 한 묶음
        self.assertAlmostEqual(rows["교수"]["seconds"], 4.0)
        self.assertAlmostEqual(rows["화자 1"]["share"] + rows["교수"]["share"], 100.0)
        self.assertAlmostEqual(rows["화자 1"]["share"], 5 / 9 * 100)

    def test_summary_gap_splits_turns(self):
        rows = {r["speaker"]: r for r in speaker_summary(self.named, gap=0.1)}
        self.assertEqual(rows["교수"]["turns"], 2)

    def test_summary_without_speakers(self):
        segs = EditSession.from_result(make_result(diarized=False)).named_segments()
        rows = speaker_summary(segs)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["sentences"], 4)

    def test_summary_empty(self):
        self.assertEqual(speaker_summary([]), [])

    def test_filter(self):
        only = filter_by_speakers(self.named, {"교수"})
        self.assertEqual([x.speaker for x in only], ["교수", "교수"])
        self.assertEqual(len(filter_by_speakers(self.named, set())), 4)
        self.assertEqual(len(filter_by_speakers(self.named, None)), 4)


if __name__ == "__main__":
    unittest.main()
