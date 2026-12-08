"""pyannote.audio 화자 분리 (HF 토큰 필요, 모델 약관 동의 필요)."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Optional

import numpy as np

from .audio_utils import SAMPLE_RATE
from .models import SpeakerTurn

logger = logging.getLogger(__name__)


class DiarizationError(Exception):
    """화자 분리 단계 오류."""


@dataclass(frozen=True)
class DiarizationOptions:
    model_id: str = "pyannote/speaker-diarization-3.1"
    device: str = "cpu"
    num_speakers: Optional[int] = None
    min_speakers: Optional[int] = None
    max_speakers: Optional[int] = None


_ACCESS_HELP = (
    "Hugging Face 모델 접근 권한을 확인하세요:\n"
    "  1) https://hf.co/pyannote/speaker-diarization-3.1 및 https://hf.co/pyannote/segmentation-3.0 "
    "에서 이용 약관에 동의\n"
    "  2) HF_TOKEN 환경변수에 'Read' 권한 토큰이 올바르게 설정되었는지 확인"
)


@lru_cache(maxsize=1)
def _load_pipeline(model_id: str, token: str, device: str):
    try:
        import torch
        from pyannote.audio import Pipeline
    except ImportError as exc:
        raise DiarizationError(
            "pyannote.audio 또는 torch 가 설치되어 있지 않습니다. `pip install -r requirements.txt`"
        ) from exc

    logger.info("화자 분리 모델 로딩: %s", model_id)
    try:
        try:
            pipeline = Pipeline.from_pretrained(model_id, use_auth_token=token)  # pyannote 3.x
        except TypeError:
            pipeline = Pipeline.from_pretrained(model_id, token=token)  # pyannote 4.x
    except Exception as exc:
        raise DiarizationError(f"화자 분리 모델을 불러오지 못했습니다: {exc}\n{_ACCESS_HELP}") from exc

    if pipeline is None:  # 3.x 는 접근 거부 시 None 을 돌려주기도 한다
        raise DiarizationError(f"화자 분리 모델에 접근할 수 없습니다.\n{_ACCESS_HELP}")
    pipeline.to(torch.device(device))
    return pipeline


def turns_from_annotation(output: Any) -> list[SpeakerTurn]:
    """pyannote 결과(Annotation 또는 .speaker_diarization 를 가진 객체) → SpeakerTurn 목록."""
    annotation = getattr(output, "speaker_diarization", output)
    turns = [
        SpeakerTurn(start=float(seg.start), end=float(seg.end), speaker=str(label))
        for seg, _track, label in annotation.itertracks(yield_label=True)
    ]
    turns.sort(key=lambda t: (t.start, t.end))
    return turns


def diarize_audio(audio: np.ndarray, token: str, opts: DiarizationOptions) -> list[SpeakerTurn]:
    if not token:
        raise DiarizationError("HF_TOKEN 이 설정되지 않았습니다.")
    pipeline = _load_pipeline(opts.model_id, token, opts.device)

    try:
        import torch

        # 파일 경로 대신 메모리의 파형을 직접 전달 → 별도 오디오 백엔드 의존성 회피
        waveform = torch.from_numpy(audio).float().unsqueeze(0)
        kwargs: dict[str, int] = {}
        if opts.num_speakers:
            kwargs["num_speakers"] = opts.num_speakers
        else:
            if opts.min_speakers:
                kwargs["min_speakers"] = opts.min_speakers
            if opts.max_speakers:
                kwargs["max_speakers"] = opts.max_speakers
        output = pipeline({"waveform": waveform, "sample_rate": SAMPLE_RATE}, **kwargs)
        turns = turns_from_annotation(output)
    except DiarizationError:
        raise
    except Exception as exc:
        raise DiarizationError(f"화자 분리 중 오류가 발생했습니다: {exc}") from exc

    speakers = sorted({t.speaker for t in turns})
    logger.info("화자 분리 완료: %d개 구간, 화자 %d명 %s", len(turns), len(speakers), speakers)
    return turns
