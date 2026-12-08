import unittest

from interview_studio.diarizer import DiarizationError, diarize_audio, turns_from_annotation


class FakeSeg:
    def __init__(self, s, e): self.start, self.end = s, e


class FakeAnnotation:
    def itertracks(self, yield_label=False):
        yield FakeSeg(5, 8), "t1", "SPEAKER_01"
        yield FakeSeg(0, 4), "t0", "SPEAKER_00"


class DiarizerTest(unittest.TestCase):
    def test_annotation_conversion_sorted(self):
        turns = turns_from_annotation(FakeAnnotation())
        self.assertEqual([(t.start, t.speaker) for t in turns], [(0.0, "SPEAKER_00"), (5.0, "SPEAKER_01")])

    def test_pyannote4_style_output(self):
        class Out:  # pyannote 4.x: .speaker_diarization 속성
            speaker_diarization = FakeAnnotation()
        self.assertEqual(len(turns_from_annotation(Out())), 2)

    def test_requires_token(self):
        import numpy as np
        from interview_studio.diarizer import DiarizationOptions
        with self.assertRaises(DiarizationError):
            diarize_audio(np.zeros(10, dtype="float32"), "", DiarizationOptions())


if __name__ == "__main__":
    unittest.main()
