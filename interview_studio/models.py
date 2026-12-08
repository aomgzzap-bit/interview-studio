"""파이프라인 전체에서 공유하는 데이터 모델과 시간 포맷 함수.

이 모듈은 무거운 라이브러리(torch, whisperx 등)에 의존하지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

# 화자 분리는 성공했지만 해당 구간에 어떤 화자도 배정하지 못했을 때 사용
UNKNOWN_SPEAKER = "UNKNOWN"


@dataclass
class Word:
    word: str
    start: Optional[float] = None
    end: Optional[float] = None
    # True 이면 모델이 측정한 시간이 아니라 편집/보간으로 추정한 시간
    estimated: bool = False
    # 정렬 모델의 신뢰도(0~1). 없으면 None. 낮으면 인식이 불확실하다는 신호
    score: Optional[float] = None


@dataclass
class Segment:
    """문장(또는 화자 발언) 단위 구간."""

    start: float
    end: float
    text: str
    speaker: Optional[str] = None  # None = 화자 분리를 수행하지 않음
    words: list[Word] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass
class SpeakerTurn:
    """pyannote 가 반환한 '누가 언제 말했는가' 구간."""

    start: float
    end: float
    speaker: str


@dataclass
class TranscriptResult:
    source_name: str
    segments: list[Segment]
    speaker_turns: list[SpeakerTurn]
    duration: float
    language: str
    aligned: bool
    diarized: bool
    timings: dict[str, float] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def segment_to_dict(seg: Segment) -> dict:
    return {
        "start": seg.start,
        "end": seg.end,
        "text": seg.text,
        "speaker": seg.speaker,
        "words": [
            {"word": w.word, "start": w.start, "end": w.end, "estimated": w.estimated, "score": w.score}
            for w in seg.words
        ],
    }


def segment_from_dict(data: dict) -> Segment:
    return Segment(
        start=float(data["start"]),
        end=float(data["end"]),
        text=str(data["text"]),
        speaker=data.get("speaker"),
        words=[
            Word(
                word=str(w["word"]),
                start=w.get("start"),
                end=w.get("end"),
                estimated=bool(w.get("estimated", False)),
                score=(None if w.get("score") is None else float(w["score"])),
            )
            for w in data.get("words", [])
        ],
    )


def result_to_dict(result: TranscriptResult) -> dict:
    return {
        "source_name": result.source_name,
        "segments": [segment_to_dict(s) for s in result.segments],
        "speaker_turns": [
            {"start": t.start, "end": t.end, "speaker": t.speaker} for t in result.speaker_turns
        ],
        "duration": result.duration,
        "language": result.language,
        "aligned": result.aligned,
        "diarized": result.diarized,
        "timings": dict(result.timings),
        "warnings": list(result.warnings),
    }


def result_from_dict(data: dict) -> TranscriptResult:
    return TranscriptResult(
        source_name=str(data.get("source_name", "")),
        segments=[segment_from_dict(s) for s in data["segments"]],
        speaker_turns=[
            SpeakerTurn(float(t["start"]), float(t["end"]), str(t["speaker"]))
            for t in data.get("speaker_turns", [])
        ],
        duration=float(data.get("duration", 0.0)),
        language=str(data.get("language", "ko")),
        aligned=bool(data.get("aligned", False)),
        diarized=bool(data.get("diarized", False)),
        timings={str(k): float(v) for k, v in data.get("timings", {}).items()},
        warnings=[str(w) for w in data.get("warnings", [])],
    )


def format_timestamp(seconds: float, with_ms: bool = False) -> str:
    """초 → 'HH:MM:SS' (with_ms=True 이면 'HH:MM:SS.mmm')."""
    total_ms = max(0, round(float(seconds) * 1000))
    h, rem = divmod(total_ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    base = f"{h:02d}:{m:02d}:{s:02d}"
    return f"{base}.{ms:03d}" if with_ms else base


def format_srt_timestamp(seconds: float) -> str:
    """초 → SRT 형식 'HH:MM:SS,mmm'."""
    return format_timestamp(seconds, with_ms=True).replace(".", ",")
