"""테스트 공용 픽스처."""
from interview_studio.models import Segment, SpeakerTurn, TranscriptResult, Word


def w(word, s, e):
    return Word(word, s, e)


def make_result(diarized: bool = True) -> TranscriptResult:
    spk = (lambda x: x) if diarized else (lambda x: None)
    segments = [
        Segment(0.0, 3.0, "안녕하세요 반갑습니다", spk("SPEAKER_00"),
                [w("안녕하세요", 0.0, 1.2), w("반갑습니다", 1.4, 2.8)]),
        Segment(3.5, 6.0, "네 만나서 반갑습니다", spk("SPEAKER_01"),
                [w("네", 3.5, 3.9), w("만나서", 4.0, 4.8), w("반갑습니다", 5.0, 5.9)]),
        Segment(6.5, 8.0, "오늘 주제는 무엇인가요", spk("SPEAKER_01"),
                [w("오늘", 6.5, 6.9), w("주제는", 7.0, 7.4), w("무엇인가요", 7.5, 8.0)]),
        Segment(20.0, 22.0, "AI 입니다", spk("SPEAKER_00"), []),
    ]
    turns = (
        [SpeakerTurn(0, 3, "SPEAKER_00"), SpeakerTurn(3.5, 8, "SPEAKER_01"), SpeakerTurn(20, 22, "SPEAKER_00")]
        if diarized else []
    )
    return TranscriptResult(
        source_name="interview.mp3", segments=segments, speaker_turns=turns, duration=25.0,
        language="ko", aligned=True, diarized=diarized, timings={"asr": 1.5}, warnings=["테스트 경고"],
    )
