"""WhisperX 기반 음성 인식 + 문장별 타임스탬프(forced alignment).

whisperx 는 함수 안에서 import 한다 → 설치 전에도 다른 모듈/테스트가 동작한다.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Optional

import numpy as np

from .models import Segment, Word

logger = logging.getLogger(__name__)


class TranscriptionError(Exception):
    """음성 인식/정렬 단계 오류."""


@dataclass(frozen=True)
class AsrOptions:
    model_name: str = "small"
    device: str = "cpu"
    compute_type: str = "int8"
    language: str = "ko"
    batch_size: int = 4


def _import_whisperx():
    try:
        import whisperx  # noqa: WPS433

        return whisperx
    except ImportError as exc:
        raise TranscriptionError(
            "whisperx 가 설치되어 있지 않습니다. `pip install -r requirements.txt` 를 실행하세요."
        ) from exc


@lru_cache(maxsize=2)
def _load_asr_model(model_name: str, device: str, compute_type: str, language: str):
    whisperx = _import_whisperx()
    logger.info("Whisper 모델 로딩: %s (device=%s, compute=%s)", model_name, device, compute_type)
    try:
        return whisperx.load_model(model_name, device, compute_type=compute_type, language=language)
    except Exception as exc:
        raise TranscriptionError(
            f"Whisper 모델 '{model_name}' 을 불러오지 못했습니다: {exc}\n"
            "첫 실행에는 모델 다운로드를 위해 인터넷 연결이 필요합니다."
        ) from exc


@lru_cache(maxsize=2)
def _load_align_model(language: str, device: str):
    whisperx = _import_whisperx()
    logger.info("정렬(alignment) 모델 로딩: language=%s", language)
    return whisperx.load_align_model(language_code=language, device=device)


def transcribe_audio(audio: np.ndarray, opts: AsrOptions) -> dict[str, Any]:
    """WhisperX 로 음성 인식. 반환: {'segments': [...], 'language': 'ko'}"""
    model = _load_asr_model(opts.model_name, opts.device, opts.compute_type, opts.language)
    try:
        result = model.transcribe(audio, batch_size=opts.batch_size, language=opts.language)
    except Exception as exc:
        raise TranscriptionError(f"음성 인식 중 오류가 발생했습니다: {exc}") from exc
    logger.info("음성 인식 완료: %d개 구간", len(result.get("segments", [])))
    return result


def align_segments(raw_segments: list[dict], audio: np.ndarray, opts: AsrOptions) -> list[dict]:
    """wav2vec2 정렬로 문장·단어 단위 타임스탬프를 정밀화한다."""
    whisperx = _import_whisperx()
    try:
        model_a, metadata = _load_align_model(opts.language, opts.device)
        aligned = whisperx.align(
            raw_segments, model_a, metadata, audio, opts.device, return_char_alignments=False
        )
    except Exception as exc:
        raise TranscriptionError(f"타임스탬프 정렬 중 오류가 발생했습니다: {exc}") from exc
    logger.info("정렬 완료: %d개 문장", len(aligned.get("segments", [])))
    return aligned["segments"]


def _to_float(value: Any) -> Optional[float]:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def segments_from_whisperx(raw_segments: list[dict]) -> list[Segment]:
    """WhisperX 가 돌려준 dict 목록 → Segment 목록 (빈 문장 제거, 누락된 시간 보정)."""
    out: list[Segment] = []
    for raw in raw_segments:
        text = (raw.get("text") or "").strip()
        if not text:
            continue
        words = [
            Word(
                word=str(w.get("word", "")).strip(),
                start=_to_float(w.get("start")),
                end=_to_float(w.get("end")),
                score=_to_float(w.get("score")),
            )
            for w in (raw.get("words") or [])
            if str(w.get("word", "")).strip()
        ]
        start, end = _to_float(raw.get("start")), _to_float(raw.get("end"))
        w_starts = [w.start for w in words if w.start is not None]
        w_ends = [w.end for w in words if w.end is not None]
        if start is None:
            start = min(w_starts) if w_starts else (out[-1].end if out else 0.0)
        if end is None:
            end = max(w_ends) if w_ends else start
        out.append(Segment(start=start, end=max(end, start), text=text, words=words))
    return out
