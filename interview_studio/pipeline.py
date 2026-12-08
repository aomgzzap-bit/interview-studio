"""전체 파이프라인: 오디오 로드 → 음성인식 → 정렬 → 화자분리 → 화자 배정.

단계별로 로그를 남기고, 오류는 어느 단계에서 났는지 알 수 있는 PipelineError 로 변환한다.
화자 분리·정렬이 실패해도 이미 끝난 음성 인식 결과는 버리지 않고 경고와 함께 돌려준다.
"""
from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from .audio_utils import AudioError, audio_duration, load_audio_16k
from .config import resolve_runtime
from .diarizer import DiarizationError, DiarizationOptions, diarize_audio
from .merge import assign_speakers
from .models import UNKNOWN_SPEAKER, TranscriptResult
from .transcriber import (
    AsrOptions,
    TranscriptionError,
    align_segments,
    segments_from_whisperx,
    transcribe_audio,
)

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[str, float, str], None]

STAGE_LABELS = {
    "audio": "오디오 불러오기",
    "asr": "음성 인식(WhisperX)",
    "align": "타임스탬프 정렬",
    "diarize": "화자 분리(pyannote)",
    "assign": "화자별 발언 분류",
}


class PipelineError(Exception):
    def __init__(self, stage: str, message: str) -> None:
        super().__init__(f"[{STAGE_LABELS.get(stage, stage)}] {message}")
        self.stage = stage
        self.message = message


@dataclass
class PipelineOptions:
    model_name: str = "small"
    language: str = "ko"
    device: str = "cpu"
    compute_type: str = "int8"
    batch_size: int = 4
    align: bool = True
    diarize: bool = True
    hf_token: Optional[str] = None
    diarization_model: str = "pyannote/speaker-diarization-3.1"
    num_speakers: Optional[int] = None
    min_speakers: Optional[int] = None
    max_speakers: Optional[int] = None
    split_by_words: bool = True


@contextmanager
def _stage(name: str, timings: dict[str, float]):
    logger.info("[%s] 시작", name)
    t0 = time.perf_counter()
    try:
        yield
    except PipelineError:
        raise
    except (AudioError, TranscriptionError, DiarizationError) as exc:
        logger.error("[%s] 실패: %s", name, exc)
        raise PipelineError(name, str(exc)) from exc
    except Exception as exc:  # 예상치 못한 오류는 트레이스백까지 로그에 남긴다
        logger.exception("[%s] 예상치 못한 오류", name)
        raise PipelineError(name, f"예상치 못한 오류: {exc}") from exc
    finally:
        timings[name] = time.perf_counter() - t0
        logger.info("[%s] 종료 (%.1f초)", name, timings[name])


def run_pipeline(
    audio_path: str | Path,
    options: PipelineOptions,
    progress: Optional[ProgressCallback] = None,
    source_name: Optional[str] = None,
) -> TranscriptResult:
    notify = progress or (lambda stage, fraction, message: None)
    timings: dict[str, float] = {}
    warnings: list[str] = []
    source_name = source_name or Path(audio_path).name

    device, compute_type, notes = resolve_runtime(options.device, options.compute_type)
    for note in notes:
        logger.warning(note)
        warnings.append(note)

    # 1) 오디오 로드
    notify("audio", 0.02, "오디오를 불러오는 중…")
    with _stage("audio", timings):
        audio = load_audio_16k(audio_path)
    duration = audio_duration(audio)

    # 2) 음성 인식
    asr_opts = AsrOptions(options.model_name, device, compute_type, options.language, options.batch_size)
    notify("asr", 0.10, f"음성 인식 중… (모델: {options.model_name}, CPU에서는 시간이 걸릴 수 있습니다)")
    with _stage("asr", timings):
        raw = transcribe_audio(audio, asr_opts)
    raw_segments = raw.get("segments", [])
    if not raw_segments:
        raise PipelineError("asr", "인식된 음성이 없습니다. 파일 내용과 언어 설정을 확인하세요.")

    # 3) 정렬(문장·단어 타임스탬프) — 실패해도 원본 구간으로 계속 진행
    final_raw, aligned = raw_segments, False
    if options.align:
        notify("align", 0.55, "문장별 타임스탬프 정렬 중…")
        try:
            with _stage("align", timings):
                final_raw = align_segments(raw_segments, audio, asr_opts)
            aligned = True
        except PipelineError as exc:
            msg = f"타임스탬프 정렬에 실패해 기본 구간 시간을 사용합니다. ({exc.message})"
            logger.warning(msg)
            warnings.append(msg)
    segments = segments_from_whisperx(final_raw)

    # 4) 화자 분리 — 실패해도 전사 결과는 보존
    speaker_turns, diarized = [], False
    if options.diarize and not options.hf_token:
        msg = "HF_TOKEN 이 설정되지 않아 화자 분리를 건너뜁니다."
        logger.warning(msg)
        warnings.append(msg)
    elif options.diarize:
        notify("diarize", 0.70, "화자 분리 중…")
        d_opts = DiarizationOptions(
            options.diarization_model, device, options.num_speakers, options.min_speakers, options.max_speakers
        )
        try:
            with _stage("diarize", timings):
                speaker_turns = diarize_audio(audio, options.hf_token or "", d_opts)
            diarized = True
        except PipelineError as exc:
            msg = f"화자 분리에 실패해 화자 구분 없이 결과를 제공합니다. ({exc.message})"
            logger.warning(msg)
            warnings.append(msg)

    # 5) 화자 배정
    notify("assign", 0.95, "화자별 발언 분류 중…")
    with _stage("assign", timings):
        if diarized:
            segments = assign_speakers(segments, speaker_turns, split_by_words=options.split_by_words)
            if speaker_turns and all(s.speaker == UNKNOWN_SPEAKER for s in segments):
                warnings.append("화자를 한 명도 배정하지 못했습니다. 화자 수 설정을 확인하세요.")
        segments.sort(key=lambda s: (s.start, s.end))

    notify("assign", 1.0, "완료")
    logger.info(
        "파이프라인 완료: %d개 문장, 정렬=%s, 화자분리=%s, 총 %.1f초",
        len(segments), aligned, diarized, sum(timings.values()),
    )
    return TranscriptResult(
        source_name=source_name,
        segments=segments,
        speaker_turns=speaker_turns,
        duration=duration,
        language=raw.get("language", options.language),
        aligned=aligned,
        diarized=diarized,
        timings=timings,
        warnings=warnings,
    )
