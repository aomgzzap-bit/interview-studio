"""명령줄 실행기 — Streamlit 없이 파이프라인을 단독 테스트할 때 사용.

예) python -m interview_studio.cli sample.mp3 --model small --out out/ --formats txt srt json
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import exporter
from .config import WHISPER_MODELS, Settings
from .logging_setup import setup_logging
from .merge import apply_names, default_speaker_labels, group_turns
from .pipeline import PipelineError, PipelineOptions, run_pipeline


def main(argv: list[str] | None = None) -> int:
    settings = Settings.from_env()
    parser = argparse.ArgumentParser(description="Interview Studio CLI")
    parser.add_argument("audio", type=Path)
    parser.add_argument("--model", default=settings.whisper_model, choices=WHISPER_MODELS)
    parser.add_argument("--batch-size", type=int, default=settings.batch_size)
    parser.add_argument("--no-align", action="store_true", help="타임스탬프 정렬 생략")
    parser.add_argument("--no-diarize", action="store_true", help="화자 분리 생략")
    parser.add_argument("--num-speakers", type=int, default=None)
    parser.add_argument("--out", type=Path, default=Path("output"))
    parser.add_argument("--formats", nargs="+", default=["txt"], choices=["txt", "md", "srt", "csv", "json"])
    args = parser.parse_args(argv)

    setup_logging(settings)
    if not args.audio.exists():
        print(f"파일이 없습니다: {args.audio}", file=sys.stderr)
        return 2

    options = PipelineOptions(
        model_name=args.model, language=settings.language, device=settings.device,
        compute_type=settings.compute_type, batch_size=args.batch_size,
        align=not args.no_align, diarize=not args.no_diarize, hf_token=settings.hf_token,
        diarization_model=settings.diarization_model, num_speakers=args.num_speakers,
    )
    try:
        result = run_pipeline(args.audio, options, progress=lambda s, f, m: print(f"[{f:4.0%}] {m}"))
    except PipelineError as exc:
        print(f"\n오류: {exc}\n(자세한 내용: {settings.log_dir / 'interview_studio.log'})", file=sys.stderr)
        return 1

    names = default_speaker_labels(result.segments)
    named = apply_names(result.segments, names)
    args.out.mkdir(parents=True, exist_ok=True)
    stem = args.audio.stem
    meta = {"source": result.source_name, "duration": result.duration, "language": result.language,
            "aligned": result.aligned, "diarized": result.diarized, "timings": result.timings}
    writers = {
        "txt": ("txt", lambda: exporter.to_txt(group_turns(named))),
        "md": ("md", lambda: exporter.to_markdown(group_turns(named), title=stem)),
        "srt": ("srt", lambda: exporter.to_srt(named)),
        "csv": ("csv", lambda: exporter.to_csv_bytes(named)),
        "json": ("json", lambda: exporter.to_json(named, meta)),
    }
    for fmt in args.formats:
        ext, make = writers[fmt]
        data = make()
        path = args.out / f"{stem}.{ext}"
        path.write_bytes(data) if isinstance(data, bytes) else path.write_text(data, encoding="utf-8")
        print(f"저장: {path}")
    for w in result.warnings:
        print(f"⚠ {w}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
