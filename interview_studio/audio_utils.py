"""음성 파일 검증·저장·로딩 (ffmpeg 만 있으면 동작, WhisperX 불필요)."""
from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from .config import SUPPORTED_EXTENSIONS

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
_TEMP_PREFIX = "interview_studio_"


class AudioError(Exception):
    """오디오 업로드/디코딩 단계 오류."""


def validate_extension(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise AudioError(
            f"지원하지 않는 형식입니다: '{ext or filename}' "
            f"(지원: {', '.join(SUPPORTED_EXTENSIONS)})"
        )
    return ext


def check_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None


def save_upload(data: bytes, filename: str, dest_dir: Path | None = None) -> Path:
    """업로드된 바이트를 임시 폴더에 저장한다. 원본 파일명은 경로로 쓰지 않는다(경로 조작 방지)."""
    ext = validate_extension(filename)
    if not data:
        raise AudioError("업로드된 파일이 비어 있습니다.")
    folder = Path(dest_dir) if dest_dir else Path(tempfile.mkdtemp(prefix=_TEMP_PREFIX))
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"input{ext}"
    path.write_bytes(data)
    logger.info("업로드 저장: %s (%.1f MB)", path, len(data) / 1_048_576)
    return path


def cleanup_file(path: Path) -> None:
    """save_upload 가 만든 임시 폴더를 정리한다(다른 폴더는 건드리지 않음)."""
    folder = Path(path).parent
    if folder.name.startswith(_TEMP_PREFIX):
        shutil.rmtree(folder, ignore_errors=True)


def load_audio_16k(path: str | Path) -> np.ndarray:
    """ffmpeg 로 디코딩해 16kHz 모노 float32 배열(-1~1)로 반환한다."""
    if not check_ffmpeg():
        raise AudioError(
            "ffmpeg 를 찾을 수 없습니다. macOS: `brew install ffmpeg` 후 다시 실행하세요."
        )
    cmd = [
        "ffmpeg", "-nostdin", "-threads", "0", "-i", str(path),
        "-f", "s16le", "-ac", "1", "-acodec", "pcm_s16le", "-ar", str(SAMPLE_RATE), "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, check=True)
    except subprocess.CalledProcessError as exc:
        tail = exc.stderr.decode("utf-8", errors="replace").strip().splitlines()[-3:]
        logger.error("ffmpeg 디코딩 실패: %s", " | ".join(tail))
        raise AudioError("오디오를 읽을 수 없습니다. 손상된 파일이거나 지원하지 않는 코덱입니다.") from exc

    audio = np.frombuffer(proc.stdout, np.int16).astype(np.float32) / 32768.0
    if audio.size == 0:
        raise AudioError("오디오 길이가 0초입니다.")
    logger.info("오디오 로드 완료: %.1f초", audio.size / SAMPLE_RATE)
    return audio


def audio_duration(audio: np.ndarray) -> float:
    return float(audio.size) / SAMPLE_RATE


# 타임라인 플레이어는 음성을 화면(브라우저)에 직접 실어 보내므로 크기를 제한한다.
PLAYER_MAX_ORIGINAL_BYTES = 25 * 1024 * 1024  # 이 크기 이하면 원본 그대로 재생
PLAYER_MAX_PREVIEW_BYTES = 60 * 1024 * 1024  # 변환본이 이보다 크면(약 2시간 초과) 지원하지 않음


def prepare_player_audio(
    data: bytes,
    filename: str,
    max_original: int = PLAYER_MAX_ORIGINAL_BYTES,
    max_preview: int = PLAYER_MAX_PREVIEW_BYTES,
    bitrate: str = "64k",
) -> tuple[bytes, str]:
    """타임라인 재생용 (바이트, MIME) 을 준비한다.

    작은 파일은 원본 그대로, 큰 파일은 ffmpeg 로 모노 mp3(64kbps)로 줄인다(음성 확인용 품질).
    변환본도 너무 크면 AudioError.
    """
    from .config import MIME_TYPES

    ext = validate_extension(filename)
    if len(data) <= max_original:
        return data, MIME_TYPES[ext]
    if not check_ffmpeg():
        raise AudioError("ffmpeg 를 찾을 수 없어 재생용 음성을 만들 수 없습니다. `brew install ffmpeg`")

    src = save_upload(data, filename)
    try:
        out = src.with_name("player.mp3")
        cmd = [
            "ffmpeg", "-y", "-nostdin", "-i", str(src), "-vn",
            "-ac", "1", "-ar", "24000", "-b:a", bitrate, str(out),
        ]
        try:
            subprocess.run(cmd, capture_output=True, check=True)
        except subprocess.CalledProcessError as exc:
            tail = exc.stderr.decode("utf-8", errors="replace").strip().splitlines()[-3:]
            logger.error("재생용 음성 변환 실패: %s", " | ".join(tail))
            raise AudioError("재생용 음성으로 변환하지 못했습니다.") from exc
        preview = out.read_bytes()
    finally:
        cleanup_file(src)

    if len(preview) > max_preview:
        raise AudioError(
            f"녹음이 너무 길어(변환 후 {len(preview) / 1_048_576:.0f}MB) 타임라인 재생을 지원하지 않습니다. "
            "파일을 나눠서 사용해 주세요."
        )
    logger.info("재생용 음성 변환: %.1fMB → %.1fMB", len(data) / 1_048_576, len(preview) / 1_048_576)
    return preview, "audio/mpeg"
