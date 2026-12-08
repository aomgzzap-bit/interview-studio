"""환경 점검: python scripts/check_env.py [--check-hf]

설치 상태·ffmpeg·HF_TOKEN 을 확인한다. --check-hf 를 주면 pyannote 모델 접근 권한까지 실제로 확인한다(인터넷 필요).
"""
from __future__ import annotations

import argparse
import importlib.metadata as md
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from interview_studio.config import Settings  # noqa: E402  (.env 로딩 포함)

OK, NG = "✅", "❌"


def version(pkg: str) -> str | None:
    try:
        return md.version(pkg)
    except md.PackageNotFoundError:
        return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check-hf", action="store_true")
    args = parser.parse_args()
    s = Settings.from_env()
    problems = 0

    print(f"Python {sys.version.split()[0]}", OK if (3, 10) <= sys.version_info[:2] <= (3, 12) else "⚠️ 3.10~3.12 권장")
    print("ffmpeg", OK if shutil.which("ffmpeg") else f"{NG} (brew install ffmpeg)")
    problems += shutil.which("ffmpeg") is None
    for pkg in ("streamlit", "whisperx", "pyannote.audio", "torch", "faster-whisper", "python-dotenv", "python-docx"):
        v = version(pkg)
        print(f"{pkg:16s}", f"{OK} {v}" if v else f"{NG} 미설치")
        problems += v is None
    print("HF_TOKEN", OK if s.hf_token else "⚠️ 미설정 (화자 분리 불가)")
    print(f"device={s.device} compute={s.compute_type} model={s.whisper_model}")

    if args.check_hf:
        if not s.hf_token:
            print(f"{NG} HF_TOKEN 이 없어 접근 확인을 건너뜁니다.")
            return 1
        try:
            from huggingface_hub import hf_hub_download

            hf_hub_download(s.diarization_model, "config.yaml", token=s.hf_token)
            print(f"{OK} {s.diarization_model} 접근 가능")
        except Exception as exc:  # noqa: BLE001
            print(f"{NG} {s.diarization_model} 접근 실패: {type(exc).__name__}: {str(exc)[:200]}")
            print("   → 모델 페이지에서 약관 동의 + 토큰 권한(Read) 확인")
            problems += 1
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
