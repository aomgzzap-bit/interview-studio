"""분석 테스트용 가상 인터뷰(실제 인물·기관과 무관)."""
from interview_studio.editing import EditSession
from interview_studio.models import Segment, SpeakerTurn, TranscriptResult, Word

LINES = [
    # (화자, 시작, 끝, 문장)
    ("A", 0.0, 4.0, "먼저 최근 물가 상승에 대해 어떻게 생각하십니까?"),
    ("B", 5.0, 12.0, "물가가 지난해보다 약 5.2% 올랐고 서민 부담이 가장 큰 문제입니다."),
    ("B", 12.5, 18.0, "특히 월세는 3억 원이 넘는 전세 보증금 때문에 더 심각합니다."),
    ("A", 19.0, 22.0, "정부 대책은 충분하다고 보시나요?"),
    ("B", 23.0, 31.0, "정부가 내년에 예산을 두 배로 확대하겠다고 약속했지만 저는 반드시 검증이 필요하다고 봅니다."),
    ("B", 31.5, 37.0, "통계청 보고서에 따르면 가구 수는 2024년에 1,200만 가구였습니다."),
    ("A", 38.0, 41.0, "현장에서는 어떤가요?"),
    ("B", 42.0, 50.0, "제가 듣기로는 어떤 업체가 불법 하도급으로 비리를 저질렀다고 하더라고요."),
    ("B", 50.5, 56.0, "아마 정확히는 모르겠지만 물가 때문에 폐업이 역대 최고라고 합니다."),
    ("B", 70.0, 78.0, "물가 대책에서 가장 중요한 것은 임금과 물가의 균형이라고 생각합니다."),
    ("B", 78.5, 82.0, "삼십 퍼센트 정도는 줄일 수 있다고 봅니다."),
    ("B", 100.0, 104.0, "그냥 날씨가 좋네요 오늘은."),
]


def make_interview_result(scores=True) -> TranscriptResult:
    segs = []
    for spk, s, e, text in LINES:
        toks = text.split()
        n = len(toks)
        step = (e - s) / n
        words = [
            Word(t, s + step * i, s + step * (i + 1), score=(0.9 if scores else None))
            for i, t in enumerate(toks)
        ]
        segs.append(Segment(s, e, text, "SPEAKER_00" if spk == "A" else "SPEAKER_01", words))
    # 정렬 신뢰도가 낮은 단어 하나
    segs[8].words[2].score = 0.2
    turns = [SpeakerTurn(s.start, s.end, s.speaker) for s in segs]
    return TranscriptResult("interview.wav", segs, turns, 110.0, "ko", True, True)


def make_interview_session() -> EditSession:
    s = EditSession.from_result(make_interview_result())
    s.rename_speaker("SPEAKER_00", "기자")
    s.rename_speaker("SPEAKER_01", "김 교수")
    return s
