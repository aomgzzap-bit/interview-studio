"""원본 전사문과 편집본을 디스크에 '따로' 보존한다.

workspace/<오디오 지문>/
    original.json   원본 전사문 — 녹취를 실행할 때 한 번 기록하고 이후 수정하지 않는다
    edited.json     편집본 + 화자 이름 — 편집할 때마다 갱신한다
    analysis.json   기자 메모·사실 확인 상태·직접 만든 주제 — 분석 결과(자동 추출)는 저장하지 않고 항상 다시 계산한다
    archive/<시각>/  같은 파일을 다시 녹취하면 이전 원본·편집본을 이곳으로 옮겨 보관한다

오디오 지문은 업로드한 음성 파일 내용의 SHA-256 앞부분이며, 파일 이름·경로와 무관하다.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from .editing import EditSession
from .models import TranscriptResult, result_from_dict, result_to_dict

if TYPE_CHECKING:
    from .notes import AnalysisState

logger = logging.getLogger(__name__)

ORIGINAL_FILE = "original.json"
EDITED_FILE = "edited.json"
ANALYSIS_FILE = "analysis.json"
ARCHIVE_DIR = "archive"
_FP_PATTERN = re.compile(r"^[0-9a-f]{8,64}$")


class StorageError(Exception):
    """저장/불러오기 오류."""


def audio_fingerprint(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _atomic_write_json(path: Path, payload: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)  # 취재원 보호: 본인만 읽도록
    except OSError:
        pass


class Workspace:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def _dir(self, fingerprint: str) -> Path:
        if not _FP_PATTERN.match(fingerprint or ""):
            raise StorageError("올바르지 않은 파일 지문입니다.")
        return self.root / fingerprint

    def exists(self, fingerprint: str) -> bool:
        return (self._dir(fingerprint) / ORIGINAL_FILE).is_file()

    # ----- 저장 -----
    def save_original(self, fingerprint: str, result: TranscriptResult) -> Path:
        """원본 전사문을 기록한다. 이미 저장본이 있으면 먼저 archive/ 로 옮겨 보관한다."""
        d = self._dir(fingerprint)
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        archived = self._archive_existing(d)
        payload = {"version": 1, "saved_at": _now_iso(), "result": result_to_dict(result)}
        path = d / ORIGINAL_FILE
        _atomic_write_json(path, payload)
        logger.info("원본 전사문 저장: %s%s", path, f" (이전 작업 보관: {archived})" if archived else "")
        return path

    def _archive_existing(self, d: Path) -> Optional[Path]:
        existing = [d / n for n in (ORIGINAL_FILE, EDITED_FILE, ANALYSIS_FILE) if (d / n).exists()]
        if not existing:
            return None
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = d / ARCHIVE_DIR / stamp
        n = 1
        while target.exists():
            n += 1
            target = d / ARCHIVE_DIR / f"{stamp}-{n}"
        target.mkdir(parents=True)
        for f in existing:
            shutil.move(str(f), str(target / f.name))
        return target

    def save_edited(self, fingerprint: str, session: EditSession) -> Path:
        """편집본(+화자 이름)을 기록한다. original.json 은 건드리지 않는다."""
        d = self._dir(fingerprint)
        original = d / ORIGINAL_FILE
        if not original.is_file():
            raise StorageError("원본 전사문이 저장되어 있지 않아 편집본을 저장할 수 없습니다.")
        payload = {
            "version": 1,
            "saved_at": _now_iso(),
            "original_sha256": _sha256_file(original),
            "session": session.to_dict(),
        }
        path = d / EDITED_FILE
        _atomic_write_json(path, payload)
        logger.info("편집본 저장: %s (수정 %d문장)", path, len(session.changed_indices()))
        return path

    def save_analysis(self, fingerprint: str, state: "AnalysisState") -> Path:
        """기자 메모·확인 상태를 기록한다. original.json/edited.json 은 건드리지 않는다."""
        d = self._dir(fingerprint)
        original = d / ORIGINAL_FILE
        if not original.is_file():
            raise StorageError("원본 전사문이 저장되어 있지 않아 분석 메모를 저장할 수 없습니다.")
        payload = {
            "version": 1,
            "saved_at": _now_iso(),
            "original_sha256": _sha256_file(original),
            "state": state.to_dict(),
        }
        path = d / ANALYSIS_FILE
        _atomic_write_json(path, payload)
        logger.info("분석 메모 저장: 메모 %d개, 확인 상태 %d개", len(state.memos), len(state.reviews))
        return path

    def load_analysis(self, fingerprint: str) -> "AnalysisState":
        """저장된 분석 메모를 불러온다. 없으면 빈 상태."""
        from .notes import AnalysisState, NoteError

        d = self._dir(fingerprint)
        path = d / ANALYSIS_FILE
        if not path.is_file():
            return AnalysisState()
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            original = d / ORIGINAL_FILE
            if original.is_file() and payload.get("original_sha256") not in (None, _sha256_file(original)):
                raise StorageError("분석 메모가 현재 원본 전사문과 일치하지 않습니다.")
            return AnalysisState.from_dict(payload["state"])
        except StorageError:
            raise
        except (OSError, ValueError, KeyError, TypeError, NoteError) as exc:
            raise StorageError(f"분석 메모를 읽을 수 없습니다: {exc}") from exc

    # ----- 불러오기 -----
    def load(self, fingerprint: str) -> EditSession:
        d = self._dir(fingerprint)
        original = d / ORIGINAL_FILE
        if not original.is_file():
            raise StorageError("저장된 작업이 없습니다.")
        try:
            result = result_from_dict(json.loads(original.read_text(encoding="utf-8"))["result"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise StorageError(f"원본 전사문을 읽을 수 없습니다: {exc}") from exc

        edited_path = d / EDITED_FILE
        if not edited_path.is_file():
            return EditSession.from_result(result)
        try:
            payload = json.loads(edited_path.read_text(encoding="utf-8"))
            if payload.get("original_sha256") not in (None, _sha256_file(original)):
                raise StorageError("편집본이 현재 원본 전사문과 일치하지 않습니다.")
            return EditSession.from_dict(result, payload["session"])
        except StorageError:
            raise
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise StorageError(f"편집본을 읽을 수 없습니다: {exc}") from exc

    def summary(self, fingerprint: str) -> Optional[dict]:
        """저장된 작업의 요약(없거나 읽을 수 없으면 None)."""
        try:
            if not self.exists(fingerprint):
                return None
            session = self.load(fingerprint)
            edited_path = self._dir(fingerprint) / EDITED_FILE
            saved_at = None
            if edited_path.is_file():
                saved_at = json.loads(edited_path.read_text(encoding="utf-8")).get("saved_at")
            return {
                "source_name": session.source_name,
                "segments": len(session),
                "modified": len(session.changed_indices()),
                "saved_at": saved_at,
            }
        except (StorageError, OSError, ValueError) as exc:
            logger.warning("저장된 작업 요약을 읽을 수 없습니다: %s", exc)
            return None
