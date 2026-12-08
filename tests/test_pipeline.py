"""WhisperX/pyannote 를 가짜로 바꿔서 파이프라인의 흐름·오류 처리를 검증한다."""
import unittest
from unittest import mock

import numpy as np

from interview_studio import pipeline as P
from interview_studio.diarizer import DiarizationError
from interview_studio.models import SpeakerTurn
from interview_studio.transcriber import TranscriptionError, segments_from_whisperx

RAW = {"language": "ko", "segments": [{"start": 0.0, "end": 6.0, "text": "하나 둘 셋 넷 다섯 여섯"}]}
ALIGNED = [{
    "start": 0.5, "end": 5.8, "text": "하나 둘 셋 넷 다섯 여섯",
    "words": [{"word": w, "start": s, "end": e} for w, s, e in
              [("하나", .5, 1.0), ("둘", 1.1, 1.8), ("셋", 2.0, 2.8), ("넷", 3.1, 3.8), ("다섯", 4.0, 4.8), ("여섯", 5.0, 5.8)]],
}]
TURNS = [SpeakerTurn(0, 3, "SPEAKER_00"), SpeakerTurn(3, 6, "SPEAKER_01")]


def patched(asr=RAW, align=ALIGNED, diar=TURNS):
    audio = np.zeros(16000 * 10, dtype=np.float32)
    ctx = [
        mock.patch.object(P, "load_audio_16k", return_value=audio),
        mock.patch.object(P, "transcribe_audio", side_effect=asr if isinstance(asr, Exception) else None, return_value=asr),
        mock.patch.object(P, "align_segments", side_effect=align if isinstance(align, Exception) else None, return_value=align),
        mock.patch.object(P, "diarize_audio", side_effect=diar if isinstance(diar, Exception) else None, return_value=diar),
    ]
    return ctx


class PipelineTest(unittest.TestCase):
    def run_with(self, options, **kw):
        ctx = patched(**kw)
        for c in ctx: c.start()
        self.addCleanup(lambda: [c.stop() for c in ctx])
        return P.run_pipeline("dummy.wav", options, source_name="dummy.wav")

    def test_full_flow(self):
        calls = []
        ctx = patched()
        for c in ctx: c.start()
        self.addCleanup(lambda: [c.stop() for c in ctx])
        res = P.run_pipeline("dummy.wav", P.PipelineOptions(hf_token="hf_x" * 5),
                             progress=lambda s, f, m: calls.append((s, f)))
        self.assertTrue(res.aligned and res.diarized)
        self.assertEqual([s.speaker for s in res.segments], ["SPEAKER_00", "SPEAKER_01"])
        self.assertEqual(res.segments[0].text, "하나 둘 셋")
        self.assertEqual(set(res.timings), {"audio", "asr", "align", "diarize", "assign"})
        self.assertEqual(calls[-1], ("assign", 1.0))
        self.assertEqual(res.warnings, [])

    def test_missing_token_skips_diarization(self):
        res = self.run_with(P.PipelineOptions(hf_token=None))
        self.assertFalse(res.diarized)
        self.assertTrue(any("HF_TOKEN" in w for w in res.warnings))
        self.assertTrue(all(s.speaker is None for s in res.segments))

    def test_diarization_failure_keeps_transcript(self):
        res = self.run_with(P.PipelineOptions(hf_token="hf_abcdefghij"), diar=DiarizationError("접근 거부"))
        self.assertFalse(res.diarized)
        self.assertTrue(res.segments)
        self.assertTrue(any("화자 분리에 실패" in w for w in res.warnings))

    def test_align_failure_falls_back(self):
        res = self.run_with(P.PipelineOptions(diarize=False), align=TranscriptionError("align boom"))
        self.assertFalse(res.aligned)
        self.assertEqual(res.segments[0].text, "하나 둘 셋 넷 다섯 여섯")
        self.assertTrue(any("정렬에 실패" in w for w in res.warnings))

    def test_asr_failure_raises_with_stage(self):
        ctx = patched(asr=TranscriptionError("모델 로딩 실패"))
        for c in ctx: c.start()
        self.addCleanup(lambda: [c.stop() for c in ctx])
        with self.assertRaises(P.PipelineError) as cm:
            P.run_pipeline("dummy.wav", P.PipelineOptions(diarize=False))
        self.assertEqual(cm.exception.stage, "asr")

    def test_empty_asr_result(self):
        ctx = patched(asr={"language": "ko", "segments": []})
        for c in ctx: c.start()
        self.addCleanup(lambda: [c.stop() for c in ctx])
        with self.assertRaises(P.PipelineError):
            P.run_pipeline("dummy.wav", P.PipelineOptions(diarize=False))


class WhisperxConversionTest(unittest.TestCase):
    def test_conversion(self):
        segs = segments_from_whisperx([
            {"text": "  ", "start": 0, "end": 1},
            {"text": "안녕", "words": [{"word": "안녕", "start": 1.0, "end": 1.5}]},
            {"text": "숫자 3", "start": 2, "end": 3, "words": [{"word": "숫자", "start": 2, "end": 2.4}, {"word": "3"}]},
        ])
        self.assertEqual(len(segs), 2)
        self.assertEqual((segs[0].start, segs[0].end), (1.0, 1.5))
        self.assertIsNone(segs[1].words[1].start)


if __name__ == "__main__":
    unittest.main()
