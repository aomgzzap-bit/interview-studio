"""내보내기 파일 생성: 편집본/원본 전사문 각각의 DOCX · TXT · CSV, 전체 JSON, 묶음 ZIP.

- which='edited'   : 사용자가 수정한 편집본
- which='original' : 자동 인식 결과 그대로의 원본 전사문 (편집해도 바뀌지 않음)
두 버전 모두 타임스탬프와 화자 이름(사용자가 지정한 이름)을 포함하며, 서로 다른 파일로 저장된다.
화자 이름은 '표시용 이름'이라 원본에도 적용되고, 원래 화자 ID(SPEAKER_00 등)는 JSON 에 보존된다.
"""
from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

from . import exporter
from .docx_export import build_docx_bytes
from .editing import EditSession, filter_by_speakers, speaker_summary
from .merge import group_turns
from .models import Segment, format_timestamp, result_to_dict

LABELS = {"edited": "편집본", "original": "원본"}
GRANULARITIES = ("turn", "sentence")
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_CSV_FORMULA_CHARS = ("=", "+", "-", "@", "\t", "\r")


def safe_stem(source_name: str) -> str:
    stem = Path(source_name or "interview").stem or "interview"
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", stem).strip() or "interview"


def file_name(session: EditSession, which: str, ext: str) -> str:
    return f"{safe_stem(session.source_name)}_{LABELS[which]}.{ext}"


def _check(which: str, granularity: str) -> None:
    if which not in LABELS:
        raise ValueError(f"which: {which}")
    if granularity not in GRANULARITIES:
        raise ValueError(f"granularity: {granularity}")


def _entries(
    session: EditSession, which: str, granularity: str, gap: float, only: Optional[Iterable[str]]
) -> list[Segment]:
    segments = session.named_segments(which)
    items = group_turns(segments, max_gap=gap) if granularity == "turn" else segments
    return filter_by_speakers(items, only)  # 묶은 뒤에 거르므로 다른 화자를 건너뛰어 합쳐지지 않는다


def _meta(session: EditSession, which: str, granularity: str, only: Optional[Iterable[str]]) -> list[tuple[str, str]]:
    r = session.result
    kind = "편집본" if which == "edited" else "원본 전사문 (자동 인식 결과 그대로)"
    meta = [
        ("원본 음성 파일", session.source_name),
        ("구분", kind),
        ("녹음 길이", format_timestamp(r.duration)),
        ("화자", ", ".join(session.speaker_choices()) or "구분 없음"),
        ("언어", "한국어" if r.language == "ko" else r.language),
        ("작성 일시", datetime.now().strftime("%Y-%m-%d %H:%M")),
    ]
    if which == "edited":
        meta.append(("수정 내용", f"{len(session.changed_indices())}개 문장 수정"))
    only = [o for o in (only or [])]
    if only:
        meta.append(("화자 필터", ", ".join(only) + " 의 발언만 포함"))
    unit = "같은 화자의 연속 발언을 묶음" if granularity == "turn" else "문장별"
    meta.append(("표기", f"[시:분:초 – 시:분:초] 는 녹음 시작 기준 · {unit}"))
    return meta


def build_txt(
    session: EditSession, which: str, granularity: str = "turn", gap: float = 2.0,
    only_speakers: Optional[Iterable[str]] = None,
) -> str:
    _check(which, granularity)
    header = [
        f"# {safe_stem(session.source_name)} — {LABELS[which]}",
        f"# 원본 음성 파일: {session.source_name} · 녹음 길이 {format_timestamp(session.result.duration)}",
        f"# 화자: {', '.join(session.speaker_choices()) or '구분 없음'}",
        f"# 작성: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "",
    ]
    body = exporter.to_txt(_entries(session, which, granularity, gap, only_speakers))
    return "\n".join(header) + body


def _csv_safe(value: str) -> str:
    """엑셀이 '=…', '-…' 등으로 시작하는 셀을 수식으로 해석하지 않도록 작은따옴표를 붙인다."""
    return "'" + value if value.startswith(_CSV_FORMULA_CHARS) else value


def build_csv(
    session: EditSession, which: str, only_speakers: Optional[Iterable[str]] = None
) -> bytes:
    """문장 단위 표. '번호'는 원본·편집본에서 같은 문장이 같은 번호다. UTF-8 BOM(엑셀 한글 호환)."""
    _check(which, "sentence")
    wanted = set(only_speakers or [])
    segments = session.named_segments(which)
    buf = io.StringIO()
    writer = csv.writer(buf)
    head = ["번호", "시작", "종료", "시작(초)", "종료(초)", "화자", "문장"]
    if which == "edited":
        head.append("수정됨")
    writer.writerow(head)
    for i, s in enumerate(segments):
        if wanted and s.speaker is not None and s.speaker not in wanted:
            continue
        row = [
            i + 1, format_timestamp(s.start), format_timestamp(s.end),
            f"{s.start:.3f}", f"{s.end:.3f}", _csv_safe(s.speaker or ""), _csv_safe(s.text),
        ]
        if which == "edited":
            row.append("Y" if session.is_modified(i) else "")
        writer.writerow(row)
    return buf.getvalue().encode("utf-8-sig")


def build_srt(
    session: EditSession, which: str, only_speakers: Optional[Iterable[str]] = None
) -> str:
    """자막 파일(문장 단위, 화자 이름 포함)."""
    _check(which, "sentence")
    return exporter.to_srt(_entries(session, which, "sentence", 0.0, only_speakers))


def build_md(
    session: EditSession, which: str, granularity: str = "turn", gap: float = 2.0,
    only_speakers: Optional[Iterable[str]] = None,
) -> str:
    _check(which, granularity)
    title = f"{safe_stem(session.source_name)} 녹취록 ({LABELS[which]})"
    return exporter.to_markdown(_entries(session, which, granularity, gap, only_speakers), title=title)


def build_docx(
    session: EditSession, which: str, granularity: str = "turn", gap: float = 2.0,
    only_speakers: Optional[Iterable[str]] = None,
) -> bytes:
    _check(which, granularity)
    rows = None
    if session.diarized:
        rows = speaker_summary(session.named_segments(which), gap=gap)
    return build_docx_bytes(
        entries=_entries(session, which, granularity, gap, only_speakers),
        title=f"{safe_stem(session.source_name)} 녹취록 ({LABELS[which]})",
        meta=_meta(session, which, granularity, only_speakers),
        summary_rows=rows,
    )


def build_json(session: EditSession) -> str:
    """원본·편집본·화자 이름을 한 파일에 담은 보관용 JSON (원래 화자 ID 포함)."""
    payload = {
        "app": "Interview Studio",
        "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "original": result_to_dict(session.result),
        "edited": session.to_dict(),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def json_file_name(session: EditSession) -> str:
    return f"{safe_stem(session.source_name)}_세션.json"


def build_all(
    session: EditSession, granularity: str = "turn", gap: float = 2.0,
    only_speakers: Optional[Iterable[str]] = None, include_docx: bool = True,
) -> dict[str, bytes]:
    """편집본·원본 각각의 DOCX/TXT/CSV/SRT/MD 와 세션 JSON 을 {파일명: 내용} 으로 만든다.

    include_docx=False 이면 python-docx 없이도 만들 수 있는 파일만 만든다.
    """
    only = list(only_speakers or [])
    files: dict[str, bytes] = {}
    for which in ("edited", "original"):
        if include_docx:
            files[file_name(session, which, "docx")] = build_docx(session, which, granularity, gap, only)
        files[file_name(session, which, "txt")] = build_txt(session, which, granularity, gap, only).encode("utf-8")
        files[file_name(session, which, "csv")] = build_csv(session, which, only)
        files[file_name(session, which, "srt")] = build_srt(session, which, only).encode("utf-8")
        files[file_name(session, which, "md")] = build_md(session, which, granularity, gap, only).encode("utf-8")
    files[json_file_name(session)] = build_json(session).encode("utf-8")
    return files


def zip_files(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def build_bundle(
    session: EditSession, granularity: str = "turn", gap: float = 2.0,
    only_speakers: Optional[Iterable[str]] = None,
) -> bytes:
    """편집본·원본 각각의 DOCX/TXT/CSV/SRT/MD + 세션 JSON 을 하나의 ZIP 으로 묶는다."""
    return zip_files(build_all(session, granularity, gap, only_speakers))
