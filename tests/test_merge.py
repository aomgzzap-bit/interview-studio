import unittest

from interview_studio.merge import (
    apply_names, assign_speakers, default_speaker_labels, group_turns, speaker_for_span, speaker_stats,
)
from interview_studio.models import UNKNOWN_SPEAKER, Segment, SpeakerTurn, Word


def words(items):
    return [Word(w, s, e) for w, s, e in items]


TURNS = [SpeakerTurn(0.0, 3.0, "SPEAKER_00"), SpeakerTurn(3.0, 6.0, "SPEAKER_01")]


class SpeakerForSpanTest(unittest.TestCase):
    def test_inside_single_turn(self):
        self.assertEqual(speaker_for_span(0.5, 2.5, TURNS), "SPEAKER_00")

    def test_majority_overlap_wins(self):
        self.assertEqual(speaker_for_span(2.5, 5.0, TURNS), "SPEAKER_01")

    def test_nearest_within_gap(self):
        turns = [SpeakerTurn(0, 1, "A")]
        self.assertEqual(speaker_for_span(1.5, 1.8, turns, max_gap=1.0), "A")

    def test_unknown_when_far(self):
        turns = [SpeakerTurn(0, 1, "A")]
        self.assertEqual(speaker_for_span(10, 11, turns, max_gap=1.0), UNKNOWN_SPEAKER)


class AssignSpeakersTest(unittest.TestCase):
    def test_segment_level(self):
        segs = [Segment(0.2, 2.8, "안녕하세요"), Segment(3.2, 5.5, "네 반갑습니다")]
        out = assign_speakers(segs, TURNS, split_by_words=False)
        self.assertEqual([s.speaker for s in out], ["SPEAKER_00", "SPEAKER_01"])

    def test_split_when_speaker_changes_mid_sentence(self):
        w = words([("하나", 0.5, 1.0), ("둘", 1.1, 1.8), ("셋", 2.0, 2.8),
                   ("넷", 3.1, 3.8), ("다섯", 4.0, 4.8), ("여섯", 5.0, 5.8)])
        seg = Segment(0.5, 5.8, "하나 둘 셋 넷 다섯 여섯", words=w)
        out = assign_speakers([seg], TURNS)
        self.assertEqual(len(out), 2)
        self.assertEqual((out[0].speaker, out[0].text, out[0].start, out[0].end), ("SPEAKER_00", "하나 둘 셋", 0.5, 2.8))
        self.assertEqual((out[1].speaker, out[1].text, out[1].start, out[1].end), ("SPEAKER_01", "넷 다섯 여섯", 3.1, 5.8))

    def test_single_word_blip_is_absorbed(self):
        turns = [SpeakerTurn(0, 1.9, "A"), SpeakerTurn(1.9, 2.3, "B"), SpeakerTurn(2.3, 6, "A")]
        w = words([("a1", 0.1, 0.6), ("a2", 0.7, 1.2), ("blip", 2.0, 2.2), ("a3", 2.4, 3.0), ("a4", 3.1, 3.8)])
        out = assign_speakers([Segment(0.1, 3.8, "a1 a2 blip a3 a4", words=w)], turns)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].speaker, "A")
        self.assertEqual(out[0].text, "a1 a2 blip a3 a4")

    def test_untimed_word_inherits_speaker(self):
        w = words([("하나", 0.5, 1.0), ("2024", None, None), ("셋", 2.0, 2.8),
                   ("넷", 3.1, 3.8), ("다섯", 4.0, 4.8)])
        out = assign_speakers([Segment(0.5, 4.8, "x", words=w)], TURNS)
        self.assertEqual(out[0].text, "하나 2024 셋")
        self.assertEqual(out[0].speaker, "SPEAKER_00")


class GroupAndLabelTest(unittest.TestCase):
    def setUp(self):
        self.segs = [
            Segment(0, 2, "질문입니다.", "SPEAKER_01"),
            Segment(2.5, 4, "추가 질문.", "SPEAKER_01"),
            Segment(4.5, 8, "답변입니다.", "SPEAKER_00"),
            Segment(20, 22, "한참 뒤 답변.", "SPEAKER_00"),
        ]

    def test_group_turns(self):
        turns = group_turns(self.segs, max_gap=2.0)
        self.assertEqual(len(turns), 3)
        self.assertEqual(turns[0].text, "질문입니다. 추가 질문.")
        self.assertEqual((turns[0].start, turns[0].end), (0, 4))

    def test_default_labels_follow_first_appearance(self):
        self.assertEqual(default_speaker_labels(self.segs), {"SPEAKER_01": "화자 1", "SPEAKER_00": "화자 2"})

    def test_apply_names_and_none(self):
        named = apply_names(self.segs + [Segment(0, 1, "x", None)], {"SPEAKER_01": "기자"})
        self.assertEqual(named[0].speaker, "기자")
        self.assertEqual(named[2].speaker, "SPEAKER_00")
        self.assertIsNone(named[-1].speaker)

    def test_stats(self):
        st = speaker_stats(self.segs)
        self.assertEqual(st["SPEAKER_01"]["sentences"], 2)
        self.assertAlmostEqual(st["SPEAKER_00"]["seconds"], 5.5)


if __name__ == "__main__":
    unittest.main()
