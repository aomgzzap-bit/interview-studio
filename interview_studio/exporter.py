"""결과 내보내기: TXT / Markdown / SRT / CSV / JSON."""
from __future__ import annotations

import csv
import io
import json
from dataclasses import asdict
from typing import Optional

from .models import Segment, format_srt_timestamp, format_timestamp


def _prefix(seg: Segment) -> str:
    return f"{seg.speaker}: " if seg.speaker else ""


def to_txt(segments: list[Segment]) -> str:
    """'[00:00:03 → 00:00:07] 화자: 문장' 형식."""
    return "\n".join(
        f"[{format_timestamp(s.start)} → {format_timestamp(s.end)}] {_prefix(s)}{s.text}" for s in segments
    ) + ("\n" if segments else "")


def to_markdown(segments: list[Segment], title: str = "인터뷰 녹취록") -> str:
    lines = [f"# {title}", ""]
    for s in segments:
        who = f"**{s.speaker}** " if s.speaker else ""
        lines += [f"{who}`{format_timestamp(s.start)}`", "", s.text, ""]
    return "\n".join(lines)


def to_srt(segments: list[Segment]) -> str:
    blocks = []
    for i, s in enumerate(segments, start=1):
        blocks.append(
            f"{i}\n{format_srt_timestamp(s.start)} --> {format_srt_timestamp(s.end)}\n{_prefix(s)}{s.text}\n"
        )
    return "\n".join(blocks)


def to_csv_bytes(segments: list[Segment]) -> bytes:
    """엑셀에서 한글이 깨지지 않도록 UTF-8 BOM 으로 인코딩."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["start", "end", "speaker", "text"])
    for s in segments:
        writer.writerow([f"{s.start:.3f}", f"{s.end:.3f}", s.speaker or "", s.text])
    return buf.getvalue().encode("utf-8-sig")


def to_json(segments: list[Segment], metadata: Optional[dict] = None) -> str:
    payload = {
        "metadata": metadata or {},
        "segments": [
            {
                "start": round(s.start, 3),
                "end": round(s.end, 3),
                "speaker": s.speaker,
                "text": s.text,
                "words": [asdict(w) for w in s.words],
            }
            for s in segments
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)
