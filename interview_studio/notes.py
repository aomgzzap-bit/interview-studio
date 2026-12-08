"""기자 메모와 사실 확인 진행 상태 (순수 파이썬).

분석 결과(자동 추출)와 기자가 직접 입력한 내용은 이 모듈의 AnalysisState 에만 담긴다.
- 메모는 기자가 쓴 글이며 발언·분석 결과와 섞이지 않는다(항상 '기자 메모'로 따로 표시).
- 메모는 문장 번호(idx)에 연결되고, 재생 위치(time)를 따로 가질 수 있다. 문장을 수정해도 연결은 유지된다.
- 사실 확인 상태는 '문장 번호 + 문장 내용' 해시로 저장하므로, 문장이 수정되면 상태가 자동으로 초기화된다.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from .analysis import AnalysisResult, FactCheckItem, KeyStatement, NumberMention, Topic, TranscriptView
from .analysis_rules import DEFAULT_STATUS, REVIEW_STATUSES
from .models import format_timestamp
from .timeline import Annotation

STATE_VERSION = 1
MAX_MEMO_CHARS = 5000
MAX_NOTE_CHARS = 1000
MAX_CUSTOM_TOPICS = 30


class NoteError(ValueError):
    """잘못된 메모/상태 입력."""


def parse_timestamp(text: str) -> float:
    """'83', '1:23', '01:02:03', '1:23.5' → 초. 올바르지 않으면 NoteError."""
    t = (text or "").strip()
    if not re.fullmatch(r"\d+(?::\d{1,2}){0,2}(?:\.\d+)?", t):
        raise NoteError("시간은 '1:23' 또는 '01:02:03' 형식으로 입력하세요.")
    parts = [float(p) for p in t.split(":")]
    sec = 0.0
    for p in parts:
        sec = sec * 60 + p
    return sec


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@dataclass
class Memo:
    id: str
    idx: int  # 연결된 문장 번호
    time: float  # 메모가 가리키는 재생 위치(초)
    text: str
    created_at: str = ""
    updated_at: str = ""


@dataclass
class Review:
    status: str = DEFAULT_STATUS
    note: str = ""


@dataclass
class AnalysisState:
    memos: list[Memo] = field(default_factory=list)
    reviews: dict[str, Review] = field(default_factory=dict)
    custom_topics: dict[str, list[str]] = field(default_factory=dict)
    revision: int = 0  # 변경 시 증가(캐시 무효화용)

    # ----- 메모 -----
    def add_memo(self, view: TranscriptView, text: str, idx: Optional[int] = None, time: Optional[float] = None) -> Memo:
        """메모를 추가한다. idx(문장 번호) 또는 time(초) 중 하나는 필요하다.
        time 만 주면 그 시간을 포함하거나 바로 앞선 문장에 연결한다."""
        text = (text or "").strip()
        if not text:
            raise NoteError("메모 내용이 비어 있습니다.")
        if len(text) > MAX_MEMO_CHARS:
            raise NoteError(f"메모는 {MAX_MEMO_CHARS}자까지 입력할 수 있습니다.")
        if not view.segments:
            raise NoteError("메모를 연결할 발언이 없습니다.")
        if idx is None and time is None:
            raise NoteError("연결할 발언 번호 또는 시간이 필요합니다.")
        if idx is None:
            idx = self._segment_at(view, float(time))
        if not 0 <= idx < len(view.segments):
            raise NoteError("존재하지 않는 발언 번호입니다.")
        seg = view.segments[idx]
        t = seg.start if time is None else float(time)
        if t < 0:
            raise NoteError("시간은 0 이상이어야 합니다.")
        now = _now()
        memo = Memo(uuid.uuid4().hex[:10], idx, t, text, now, now)
        self.memos.append(memo)
        self.revision += 1
        return memo

    @staticmethod
    def _segment_at(view: TranscriptView, t: float) -> int:
        best = 0
        for s in view.segments:
            if s.start <= t:
                best = s.idx
            else:
                break
        return best

    def update_memo(self, memo_id: str, text: str) -> bool:
        text = (text or "").strip()
        if not text:
            raise NoteError("메모 내용이 비어 있습니다.")
        if len(text) > MAX_MEMO_CHARS:
            raise NoteError(f"메모는 {MAX_MEMO_CHARS}자까지 입력할 수 있습니다.")
        for m in self.memos:
            if m.id == memo_id:
                if m.text == text:
                    return False
                m.text, m.updated_at = text, _now()
                self.revision += 1
                return True
        return False

    def delete_memo(self, memo_id: str) -> bool:
        n = len(self.memos)
        self.memos = [m for m in self.memos if m.id != memo_id]
        changed = len(self.memos) != n
        self.revision += changed
        return changed

    def memos_sorted(self) -> list[Memo]:
        return sorted(self.memos, key=lambda m: (m.time, m.created_at))

    # ----- 사실 확인 상태 -----
    def review(self, item_id: str) -> Review:
        return self.reviews.get(item_id, Review())

    def set_review(self, item_id: str, status: str, note: str = "") -> None:
        if status not in REVIEW_STATUSES:
            raise NoteError(f"알 수 없는 상태: {status}")
        note = (note or "").strip()
        if len(note) > MAX_NOTE_CHARS:
            raise NoteError(f"확인 메모는 {MAX_NOTE_CHARS}자까지 입력할 수 있습니다.")
        if status == DEFAULT_STATUS and not note:
            self.reviews.pop(item_id, None)  # 기본값이면 저장하지 않는다
        else:
            self.reviews[item_id] = Review(status, note)
        self.revision += 1

    def prune_reviews(self, valid_ids: set[str]) -> int:
        """현재 문장에 해당하지 않는 상태(문장이 수정되어 id 가 바뀐 경우)를 정리한다."""
        stale = [k for k in self.reviews if k not in valid_ids]
        for k in stale:
            del self.reviews[k]
        self.revision += bool(stale)
        return len(stale)

    # ----- 직접 정의한 주제 -----
    def set_custom_topic(self, label: str, keywords: list[str]) -> None:
        label = " ".join((label or "").split())
        kws = [k.strip() for k in keywords if k and k.strip()]
        if not label or not kws:
            raise NoteError("주제 이름과 키워드를 모두 입력하세요.")
        if label not in self.custom_topics and len(self.custom_topics) >= MAX_CUSTOM_TOPICS:
            raise NoteError(f"주제는 {MAX_CUSTOM_TOPICS}개까지 만들 수 있습니다.")
        self.custom_topics[label] = list(dict.fromkeys(kws))
        self.revision += 1

    def delete_custom_topic(self, label: str) -> bool:
        if label in self.custom_topics:
            del self.custom_topics[label]
            self.revision += 1
            return True
        return False

    # ----- 저장/복원 -----
    def to_dict(self) -> dict:
        return {
            "version": STATE_VERSION,
            "memos": [vars(m).copy() for m in self.memos],
            "reviews": {k: vars(v).copy() for k, v in self.reviews.items()},
            "custom_topics": {k: list(v) for k, v in self.custom_topics.items()},
        }

    @classmethod
    def from_dict(cls, data: dict) -> "AnalysisState":
        try:
            memos = [
                Memo(str(m["id"]), int(m["idx"]), float(m["time"]), str(m["text"]),
                     str(m.get("created_at", "")), str(m.get("updated_at", "")))
                for m in data.get("memos", [])
            ]
            reviews = {}
            for k, v in data.get("reviews", {}).items():
                status = v.get("status", DEFAULT_STATUS)
                reviews[str(k)] = Review(status if status in REVIEW_STATUSES else DEFAULT_STATUS, str(v.get("note", "")))
            topics = {str(k): [str(x) for x in v] for k, v in data.get("custom_topics", {}).items()}
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise NoteError(f"분석 메모 파일을 읽을 수 없습니다: {exc}") from exc
        return cls(memos, reviews, topics)


# ───────────────────────────── 타임라인 연결 ─────────────────────────────
def build_annotations(
    view: TranscriptView,
    result: Optional[AnalysisResult],
    state: Optional[AnalysisState],
    show_key: bool = True,
    show_fact: bool = True,
    show_number: bool = True,
    show_topic: bool = False,
    show_memo: bool = True,
) -> list[Annotation]:
    """분석 칩과 메모를 타임라인용 Annotation 으로 바꾼다. 원문은 한 글자도 넣지 않는다(라벨은 고정 문구)."""
    out: list[Annotation] = []

    def at(idx: int) -> tuple[float, float]:
        s = view.segments[idx]
        return s.start, s.end

    if result is not None and result.view_hash == view.hash:
        if show_key:
            for k in result.key_statements:
                a, b = at(k.ref.idx)
                out.append(Annotation(a, b, "key", f"★ 핵심 발언 #{k.rank}", "핵심 발언 후보 (자동 선별, 기자 판단 필요)"))
        if show_fact:
            for f in result.fact_checks:
                a, b = at(f.ref.idx)
                st = (state.review(f.id).status if state else DEFAULT_STATUS)
                label = "⚠ 확인 필요" if st == DEFAULT_STATUS else f"✔ {st}"
                out.append(Annotation(a, b, "fact" if st == DEFAULT_STATUS else "fact_done", label,
                                      " / ".join(r.label for r in f.reasons)))
        if show_number:
            seen: dict[int, list[str]] = {}
            for n in result.numbers:
                seen.setdefault(n.ref.idx, []).append(n.category)
            for idx, cats in seen.items():
                a, b = at(idx)
                out.append(Annotation(a, b, "number", f"# 수치 {len(cats)}건", "·".join(dict.fromkeys(cats))))
        if show_topic:
            for t in result.lexicon_topics + result.auto_topics:
                for it in t.items:
                    a, b = at(it.ref.idx)
                    out.append(Annotation(a, b, "topic", f"🏷 {t.label}", f"분류 근거 단어: {', '.join(it.matched)}"))
    if show_memo and state is not None:
        for m in state.memos_sorted():
            if 0 <= m.idx < len(view.segments):
                a, b = at(m.idx)
                out.append(Annotation(a, b, "memo", m.text, f"{format_timestamp(m.time)}", t=m.time))
    return out
