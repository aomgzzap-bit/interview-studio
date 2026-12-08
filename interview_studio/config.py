"""환경변수 기반 설정.

API 키·토큰은 코드나 UI 에 넣지 않고 환경변수(또는 .env 파일)로만 관리한다.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

try:  # .env 파일 지원 (python-dotenv 가 없어도 동작)
    from dotenv import load_dotenv

    load_dotenv(override=False)
except ImportError:  # pragma: no cover
    pass

SUPPORTED_EXTENSIONS = (".mp3", ".wav", ".m4a")
MIME_TYPES = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4"}
WHISPER_MODELS = ["tiny", "base", "small", "medium", "large-v3"]
VALID_COMPUTE_TYPES = {"int8", "int8_float32", "int8_float16", "float32", "float16"}
VALID_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR"}


def _clean(value: str | None) -> str | None:
    value = (value or "").strip()
    return value or None


def _int_env(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, "").strip() or default))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    hf_token: str | None
    device: str
    compute_type: str
    whisper_model: str
    language: str
    diarization_model: str
    batch_size: int
    log_dir: Path
    log_level: str
    # 원본 전사문/편집본을 자동 보존하는 폴더와 사용 여부
    workspace_dir: Path = Path("workspace")
    autosave: bool = True

    @classmethod
    def from_env(cls) -> "Settings":
        log_level = (_clean(os.getenv("LOG_LEVEL")) or "INFO").upper()
        if log_level not in VALID_LOG_LEVELS:
            log_level = "INFO"
        return cls(
            hf_token=_clean(os.getenv("HF_TOKEN")),
            device=(_clean(os.getenv("INTERVIEW_STUDIO_DEVICE")) or "cpu").lower(),
            compute_type=(_clean(os.getenv("COMPUTE_TYPE")) or "int8").lower(),
            whisper_model=_clean(os.getenv("WHISPER_MODEL")) or "small",
            language=_clean(os.getenv("LANGUAGE")) or "ko",
            diarization_model=_clean(os.getenv("DIARIZATION_MODEL"))
            or "pyannote/speaker-diarization-3.1",
            batch_size=_int_env("BATCH_SIZE", 4),
            log_dir=Path(_clean(os.getenv("LOG_DIR")) or "logs"),
            log_level=log_level,
            workspace_dir=Path(_clean(os.getenv("WORKSPACE_DIR")) or "workspace"),
            autosave=(_clean(os.getenv("AUTOSAVE")) or "1").lower() not in {"0", "false", "no", "off"},
        )


def resolve_runtime(device: str, compute_type: str) -> tuple[str, str, list[str]]:
    """실행 장치/연산 정밀도를 안전한 조합으로 보정한다.

    - faster-whisper(CTranslate2)는 Apple GPU(MPS)를 지원하지 않으므로 CPU 로 대체
    - CPU 에서는 float16 을 쓸 수 없으므로 int8 로 대체
    반환: (device, compute_type, 안내 메시지 목록)
    """
    notes: list[str] = []
    device = (device or "cpu").lower()
    compute_type = (compute_type or "int8").lower()

    if device not in {"cpu", "cuda"}:
        notes.append(f"장치 '{device}' 는 지원되지 않아 CPU 로 실행합니다.")
        device = "cpu"
    if compute_type not in VALID_COMPUTE_TYPES:
        notes.append(f"알 수 없는 compute_type '{compute_type}' → int8 사용")
        compute_type = "int8"
    if device == "cpu" and compute_type in {"float16", "int8_float16"}:
        notes.append(f"CPU 에서는 {compute_type} 을 쓸 수 없어 int8 로 실행합니다.")
        compute_type = "int8"
    return device, compute_type, notes
