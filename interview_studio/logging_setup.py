"""로깅 설정: 콘솔 + 회전 파일 + 화면 표시용 메모리 버퍼. HF 토큰은 자동 마스킹."""
from __future__ import annotations

import logging
import re
from collections import deque
from logging.handlers import RotatingFileHandler

from .config import Settings

LOGGER_NAME = "interview_studio"
LOG_FILE_NAME = "interview_studio.log"
_TOKEN_PATTERN = re.compile(r"hf_[A-Za-z0-9]{8,}")
_FORMAT = "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"


class RedactingFormatter(logging.Formatter):
    """최종 출력 문자열(트레이스백 포함)에서 HF 토큰을 가린다."""

    def format(self, record: logging.LogRecord) -> str:
        return _TOKEN_PATTERN.sub("hf_***", super().format(record))


class MemoryLogHandler(logging.Handler):
    """최근 로그를 메모리에 보관해 Streamlit 화면에서 보여주기 위한 핸들러."""

    def __init__(self, capacity: int = 500) -> None:
        super().__init__()
        self._buffer: deque[str] = deque(maxlen=capacity)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._buffer.append(self.format(record))
        except Exception:  # pragma: no cover
            self.handleError(record)

    def lines(self) -> list[str]:
        return list(self._buffer)

    def clear(self) -> None:
        self._buffer.clear()


MEMORY_HANDLER = MemoryLogHandler()
_configured = False


def setup_logging(settings: Settings) -> logging.Logger:
    """로깅을 한 번만 초기화한다(Streamlit 재실행에도 안전)."""
    global _configured
    logger = logging.getLogger(LOGGER_NAME)
    if _configured:
        return logger

    formatter = RedactingFormatter(_FORMAT)
    handlers: list[logging.Handler] = []

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    handlers.append(console)

    MEMORY_HANDLER.setFormatter(formatter)
    handlers.append(MEMORY_HANDLER)

    file_error: str | None = None
    try:
        settings.log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            settings.log_dir / LOG_FILE_NAME,
            maxBytes=2_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        handlers.append(file_handler)
    except OSError as exc:  # 로그 폴더를 못 만들어도 앱은 계속 동작
        file_error = str(exc)

    logger.setLevel(getattr(logging, settings.log_level))
    logger.propagate = False
    for h in handlers:
        logger.addHandler(h)

    # 외부 라이브러리의 경고·오류도 같은 곳에 모은다
    for name in ("whisperx", "pyannote", "faster_whisper", "speechbrain"):
        lib = logging.getLogger(name)
        lib.setLevel(logging.WARNING)
        for h in handlers:
            lib.addHandler(h)

    _configured = True
    if file_error:
        logger.warning("로그 파일을 만들 수 없어 콘솔/화면에만 기록합니다: %s", file_error)
    logger.info("로깅 초기화 완료 (level=%s, dir=%s)", settings.log_level, settings.log_dir)
    return logger
