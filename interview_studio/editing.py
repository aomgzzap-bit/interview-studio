"""편집 세션: 원본 전사문을 그대로 보존한 채 편집본·화자 이름을 관리한다. (순수 파이썬)

- 원본(result.segments)은 어떤 편집 동작으로도 바뀌지 않는다.
- 편집본(edited)은 문장 수가 원본과 항상 같다(문장 i 는 원본 문장 i 에 대응).
- 화자 이름은 '원본 화자 ID → 표시 이름' 매핑 하나로 관리하므로, 이름을 바꾸면
  해당 화자의 모든 발언(타임라인·대화록·내보내기)에 일괄 적용된다.
"""
from __future__ import annotations

import copy
import logging
import uuid
from dataclasses import replace
from difflib import SequenceMatcher
from typing import Iterable, Optional

from .merge import default_speaker_labels, group_turns
from .models import Segment, TranscriptResult, Word, segment_from_dict, segment_to_dict

logger = logging.getLogger(__name__)

SESSION_VERSION = 1
NO_SPEAKER_LABEL = "(화자 미구분)"


# ───────────────────────────── 단어 시간 유틸 ─────────────────────────────
def interpolate_gaps(
    spans: list[Optional[tuple[float, float]]], lo: float, hi: float
) -> list[tuple[float, float, bool]]:
    """시간이 없는(None) 항목을 앞뒤 확정 시간 사이에 균등 배분한다.

    spans 의 각 항목은 (start, end) 또는 None. 반환: [(start, end, 추정여부)].
    앞에 확정 항목이 없으면 lo, 뒤에 없으면 hi 를 경계로 쓴다.
    """
    n = len(spans)
    out: list[Optional[tuple[float, float, bool]]] = [None] * n
    i = 0
    while i < n:
        span = spans[i]
        if span is not None:
            s, e = span
            out[i] = (s, max(e, s), False)
            i += 1
            continue
        j = i
        while j < n and spans[j] is None:
            j += 1
        prev = out[i - 1] if i > 0 else None
        left = prev[1] if prev else lo
        nxt = spans[j] if j < n else None
        right = nxt[0] if nxt else hi
        right = max(right, left)
        step = (right - left) / (j - i)
        for k in range(i, j):
            out[k] = (left + step * (k - i), left + step * (k - i + 1), True)
        i = j
    return [x for x in out if x is not None]


def timed_words(seg: Segment) -> list[tuple[str, float, float, bool]]:
    """문장의 단어를 (단어, 시작, 종료, 추정여부) 로 반환. 시간이 빠진 단어는 보간한다."""
    if not seg.words:
        return []
    spans = [
        (w.start, w.end) if (w.start is not None and w.end is not None) else None for w in seg.words
    ]
    filled = interpolate_gaps(spans, seg.start, seg.end)
    return [(w.word, s, e, w.estimated or est) for w, (s, e, est) in zip(seg.words, filled)]


def remap_words(old: list[Word], new_text: str, seg_start: float, seg_end: float) -> list[Word]:
    """문장 텍스트가 수정됐을 때 단어 시간을 옮겨 붙인다.

    - 그대로인 단어는 원래 시간 유지
    - 바뀌거나 추가된 단어는 앞뒤 단어 사이를 균등 배분한 '추정' 시간(estimated=True)
    """
    new_tokens = new_text.split()
    if not new_tokens or not old:
        return []
    old_tokens = [w.word for w in old]
    if old_tokens == new_tokens:
        return [replace(w) for w in old]

    matched: list[Optional[Word]] = [None] * len(new_tokens)
    matcher = SequenceMatcher(a=old_tokens, b=new_tokens, autojunk=False)
    for tag, i1, i2, j1, _j2 in matcher.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                matched[j1 + k] = old[i1 + k]

    spans: list[Optional[tuple[float, float]]] = []
    for m in matched:
        if m is not None and m.start is not None and m.end is not None:
            spans.append((m.start, m.end))
        else:
            spans.append(None)
    filled = interpolate_gaps(spans, seg_start, seg_end)
    out: list[Word] = []
    for token, m, (s, e, est) in zip(new_tokens, matched, filled):
        out.append(
            Word(
                word=token, start=s, end=e,
                estimated=est or (m is not None and m.estimated),
                score=(m.score if m is not None else None),
            )
        )
    return out


# ───────────────────────────── 집계 / 필터 ─────────────────────────────
def speaker_summary(segments: list[Segment], gap: float = 2.0) -> list[dict]:
    """화자별 발언 횟수·발언 시간 집계 (화자 이름이 적용된 문장 목록을 넣는다).

    - turns   : 같은 화자가 이어서 말한 '발언 묶음' 수 (gap 초 이내 간격은 한 묶음)
    - sentences: 문장 수
    - seconds : 문장 길이의 합(문장 사이 침묵 제외)
    - share   : 전체 발언 시간 대비 비율(%)
    첫 등장 순서대로 반환한다.
    """
    rows: dict[str, dict] = {}
    for s in segments:
        key = s.speaker or NO_SPEAKER_LABEL
        r = rows.setdefault(
            key, {"speaker": key, "turns": 0, "sentences": 0, "seconds": 0.0, "chars": 0}
        )
        r["sentences"] += 1
        r["seconds"] += s.duration
        r["chars"] += len("".join(s.text.split()))
    for t in group_turns(segments, max_gap=gap):
        rows[t.speaker or NO_SPEAKER_LABEL]["turns"] += 1
    total = sum(r["seconds"] for r in rows.values())
    for r in rows.values():
        r["share"] = (r["seconds"] / total * 100.0) if total > 0 else 0.0
    return list(rows.values())


def filter_by_speakers(items: Iterable[Segment], speakers: Optional[Iterable[str]]) -> list[Segment]:
    """선택한 화자의 항목만 남긴다. speakers 가 비어 있으면 전체. 화자 없는(None) 항목은 유지."""
    wanted = set(speakers or [])
    if not wanted:
        return list(items)
    return [x for x in items if x.speaker is None or x.speaker in wanted]


# ───────────────────────────── 편집 세션 ─────────────────────────────
class EditSession:
    def __init__(
        self,
        result: TranscriptResult,
        edited: Optional[list[Segment]] = None,
        speaker_names: Optional[dict[str, str]] = None,
    ) -> None:
        self.result = copy.deepcopy(result)  # 원본 — 이후 절대 수정하지 않는다
        self.edited: list[Segment] = (
            copy.deepcopy(edited) if edited is not None else copy.deepcopy(result.segments)
        )
        if len(self.edited) != len(self.result.segments):
            raise ValueError("편집본과 원본의 문장 수가 다릅니다.")
        self._defaults = default_speaker_labels(self.result.segments)
        self.speaker_names: dict[str, str] = {**self._defaults, **(speaker_names or {})}
        self.uid = uuid.uuid4().hex[:8]  # 위젯 key 충돌 방지용
        self.revision = 0  # 변경될 때마다 증가(캐시 무효화용)

    # ----- 기본 정보 -----
    @classmethod
    def from_result(cls, result: TranscriptResult) -> "EditSession":
        return cls(result)

    @property
    def original(self) -> list[Segment]:
        return self.result.segments

    @property
    def source_name(self) -> str:
        return self.result.source_name

    @property
    def diarized(self) -> bool:
        return self.result.diarized

    def __len__(self) -> int:
        return len(self.edited)

    # ----- 화자 이름 -----
    def speaker_ids(self) -> list[str]:
        """원본 화자 ID 목록. 편집본에서 먼저 등장한 순서, 그 뒤에 원본에만 있는 ID."""
        seen: dict[str, None] = {}
        for seg in list(self.edited) + list(self.original):
            if seg.speaker is not None:
                seen.setdefault(seg.speaker, None)
        return list(seen)

    def display_name(self, raw: str) -> str:
        return self.speaker_names.get(raw) or self._defaults.get(raw, raw)

    def default_name(self, raw: str) -> str:
        return self._defaults.get(raw, raw)

    def raw_for_display(self, name: str) -> Optional[str]:
        for raw in self.speaker_ids():
            if self.display_name(raw) == name:
                return raw
        return None

    def speaker_choices(self) -> list[str]:
        """표시 이름 목록(중복 제거, 순서 유지)."""
        return list(dict.fromkeys(self.display_name(r) for r in self.speaker_ids()))

    def rename_speaker(self, raw: str, name: str) -> bool:
        """화자 이름을 바꾼다. 해당 화자의 모든 발언에 일괄 적용된다. 빈 이름은 기본 이름으로 복원."""
        if raw not in self.speaker_ids():
            return False
        clean = " ".join((name or "").split()) or self.default_name(raw)
        if self.display_name(raw) == clean:
            return False
        self.speaker_names[raw] = clean
        self.revision += 1
        logger.info("화자 이름 변경: %s", raw)  # 이름 자체는 개인정보일 수 있어 기록하지 않는다
        return True

    # ----- 보기용 문장 목록 -----
    def named_segments(self, which: str = "edited") -> list[Segment]:
        """화자 이름이 적용된 문장 목록의 복사본. which: 'edited' | 'original'."""
        if which not in ("edited", "original"):
            raise ValueError(which)
        source = self.edited if which == "edited" else self.original
        return [
            replace(
                s,
                speaker=self.display_name(s.speaker) if s.speaker is not None else None,
                words=[replace(w) for w in s.words],
            )
            for s in source
        ]

    def speaker_order(self) -> dict[str, int]:
        """표시 이름 → 색상/아바타 순번(첫 등장 순서)."""
        names = [s.speaker for s in self.named_segments("edited") if s.speaker]
        return {n: i for i, n in enumerate(dict.fromkeys(names))}

    # ----- 편집 -----
    def is_modified(self, i: int) -> bool:
        a, b = self.edited[i], self.original[i]
        return a.text != b.text or a.speaker != b.speaker

    def changed_indices(self) -> list[int]:
        return [i for i in range(len(self.edited)) if self.is_modified(i)]

    def set_text(self, i: int, text: str) -> bool:
        text = (text or "").strip()
        if not text:  # 빈 문장은 허용하지 않는다
            return False
        cur = self.edited[i]
        if text == cur.text:
            return False
        orig = self.original[i]
        # 원본 단어 시간을 기준으로 옮겨 붙이므로, 원문으로 되돌리면 원본 단어 시간이 그대로 복원된다
        words = remap_words(orig.words, text, cur.start, cur.end)
        self.edited[i] = replace(cur, text=text, words=words)
        self.revision += 1
        logger.info("편집: 문장 %d 텍스트 수정", i)
        return True

    def set_speaker(self, i: int, raw: str) -> bool:
        cur = self.edited[i]
        if cur.speaker is None or raw not in self.speaker_ids() or cur.speaker == raw:
            return False
        self.edited[i] = replace(cur, speaker=raw)
        self.revision += 1
        logger.info("편집: 문장 %d 화자 재배정", i)
        return True

    def apply_edits(self, changes: dict[int, tuple[Optional[str], Optional[str]]]) -> dict[str, int]:
        """표에서 편집한 내용을 일괄 반영한다.

        changes[i] = (새 문장 또는 None, 새 화자 '표시 이름' 또는 None)
        반환: {'text': 수정 수, 'speaker': 재배정 수, 'rejected': 무시된 항목 수(빈 문장 등)}
        """
        counts = {"text": 0, "speaker": 0, "rejected": 0}
        for i, (new_text, new_speaker) in changes.items():
            if not 0 <= i < len(self.edited):
                counts["rejected"] += 1
                continue
            if new_text is not None:
                if not new_text.strip():
                    counts["rejected"] += 1
                elif self.set_text(i, new_text):
                    counts["text"] += 1
            if new_speaker is not None and new_speaker != "":
                cur = self.edited[i].speaker
                if cur is not None and self.display_name(cur) == new_speaker:
                    continue  # 표시 이름이 같으면(이름 병합 포함) 그대로 둔다
                raw = self.raw_for_display(new_speaker)
                if raw is not None and self.set_speaker(i, raw):
                    counts["speaker"] += 1
        return counts

    def reset_segment(self, i: int) -> bool:
        if not self.is_modified(i):
            return False
        self.edited[i] = copy.deepcopy(self.original[i])
        self.revision += 1
        return True

    def reset_all(self) -> int:
        """모든 문장·화자 배정 수정을 취소한다(화자 이름 설정은 유지). 반환: 되돌린 문장 수."""
        n = 0
        for i in range(len(self.edited)):
            if self.reset_segment(i):
                n += 1
        return n

    # ----- 저장/복원 -----
    def to_dict(self) -> dict:
        return {
            "version": SESSION_VERSION,
            "source_name": self.source_name,
            "speaker_names": dict(self.speaker_names),
            "edited": [segment_to_dict(s) for s in self.edited],
        }

    @classmethod
    def from_dict(cls, result: TranscriptResult, data: dict) -> "EditSession":
        edited = [segment_from_dict(d) for d in data["edited"]]
        if len(edited) != len(result.segments):
            raise ValueError("저장된 편집본과 원본의 문장 수가 맞지 않습니다.")
        return cls(result, edited=edited, speaker_names=dict(data.get("speaker_names", {})))
