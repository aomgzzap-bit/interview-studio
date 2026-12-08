"""인터뷰 분석 엔진 (순수 파이썬, 규칙 기반).

설계 원칙 — 기자가 인터뷰에 없는 내용을 만들어 내지 않도록:
  1. 분석은 **추출**만 한다. 문장을 새로 쓰거나 요약·바꿔 쓰지 않는다. (LLM 을 쓰지 않는다)
  2. 모든 결과는 원문 위치 참조(Ref: 문장 번호 + 글자 범위)만 가진다. 인용문은 항상 전사문을
     잘라서(quote) 얻으므로, 결과에 저장된 발언은 원문과 한 글자도 다를 수 없다.
  3. 분석 입력(TranscriptView)은 불변이고 EditSession 을 수정하지 않는다.
  4. 분석 결과는 전사문 해시를 가지며, 전사문이 바뀌면 verify() 가 실패해 낡은 결과를 쓰지 못하게 한다.
  5. 도구가 쓰는 문구(근거·라벨)는 analysis_rules 의 고정 템플릿뿐이다.
"""
from __future__ import annotations

import hashlib
import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable, Optional

from . import analysis_rules as R
from .editing import EditSession, interpolate_gaps
from .korean_text import content_terms, find_all
from .models import UNKNOWN_SPEAKER

ANALYSIS_VERSION = "rules-1"
NO_SPEAKER = "(화자 미구분)"


class AnalysisError(Exception):
    pass


# ───────────────────────────── 입력 뷰 (불변) ─────────────────────────────
@dataclass(frozen=True)
class WordView:
    text: str
    start: Optional[float]
    end: Optional[float]
    score: Optional[float]
    estimated: bool


@dataclass(frozen=True)
class SegView:
    idx: int
    start: float
    end: float
    speaker: str  # 표시 이름
    speaker_known: bool
    text: str
    words: tuple[WordView, ...] = ()


@dataclass(frozen=True)
class TranscriptView:
    segments: tuple[SegView, ...]
    version: str  # 'edited' | 'original'
    source_name: str
    duration: float
    hash: str


def transcript_hash(segs: Iterable[SegView]) -> str:
    h = hashlib.sha256()
    for s in segs:
        h.update(f"{s.idx}\t{s.start:.3f}\t{s.end:.3f}\t{s.speaker}\t{s.text}\n".encode("utf-8"))
    return h.hexdigest()[:16]


def build_view(session: EditSession, which: str = "edited") -> TranscriptView:
    """EditSession → 분석용 불변 뷰. 세션은 읽기만 한다."""
    if which not in ("edited", "original"):
        raise AnalysisError(f"알 수 없는 전사문 버전: {which}")
    named = session.named_segments(which)
    raw = session.edited if which == "edited" else session.original
    segs = []
    for i, (s, r) in enumerate(zip(named, raw)):
        segs.append(
            SegView(
                idx=i,
                start=s.start,
                end=s.end,
                speaker=s.speaker or NO_SPEAKER,
                speaker_known=(r.speaker is not None and r.speaker != UNKNOWN_SPEAKER)
                if session.diarized else True,
                text=s.text,
                words=tuple(WordView(w.word, w.start, w.end, w.score, w.estimated) for w in s.words),
            )
        )
    return TranscriptView(
        segments=tuple(segs),
        version=which,
        source_name=session.source_name,
        duration=session.result.duration,
        hash=transcript_hash(segs),
    )


# ───────────────────────────── 원문 참조 ─────────────────────────────
@dataclass(frozen=True)
class Ref:
    """문장 번호(0부터)와 그 문장 안의 글자 범위."""

    idx: int
    start: int
    end: int


def quote(view: TranscriptView, ref: Ref) -> str:
    """원문 조각. 분석 결과가 보여 주는 모든 발언은 이 함수로만 얻는다."""
    try:
        text = view.segments[ref.idx].text
    except IndexError as exc:
        raise AnalysisError(f"존재하지 않는 문장 번호: {ref.idx}") from exc
    if not (0 <= ref.start <= ref.end <= len(text)):
        raise AnalysisError(f"문장 {ref.idx} 의 글자 범위가 올바르지 않습니다: {ref.start}-{ref.end}")
    return text[ref.start:ref.end]


def full_ref(view: TranscriptView, idx: int) -> Ref:
    return Ref(idx, 0, len(view.segments[idx].text))


def _word_spans(seg: SegView) -> Optional[list[tuple[int, int]]]:
    """각 단어가 문장 텍스트에서 차지하는 (시작, 끝). 맞추지 못하면 None."""
    out, cur = [], 0
    for w in seg.words:
        k = seg.text.find(w.text, cur)
        if k < 0:
            return None
        out.append((k, k + len(w.text)))
        cur = k + len(w.text)
    return out


def span_time(seg: SegView, a: int, b: int) -> tuple[float, float, bool]:
    """문장 안 글자 범위의 재생 시간 (시작, 끝, 정밀 여부). 단어 시간이 없거나 맞지 않으면 문장 전체."""
    spans = _word_spans(seg) if seg.words else None
    if not spans:
        return seg.start, seg.end, False
    picked = [i for i, (wa, wb) in enumerate(spans) if wb > a and wa < b]
    if not picked:
        return seg.start, seg.end, False
    raw = [(w.start, w.end) if (w.start is not None and w.end is not None) else None for w in seg.words]
    filled = interpolate_gaps(raw, seg.start, seg.end)
    precise = not any(filled[i][2] or seg.words[i].estimated for i in picked)
    return min(filled[i][0] for i in picked), max(filled[i][1] for i in picked), precise


def _chars(text: str) -> int:
    return len("".join(text.split()))


def is_question(text: str) -> bool:
    return bool(R.QUESTION.search(text))


# ───────────────────────────── 숫자·통계 추출 ─────────────────────────────
@dataclass(frozen=True)
class NumberMention:
    ref: Ref  # 숫자 표현 자체의 글자 범위 (예: '3.5%')
    category: str
    approx: bool  # 근처에 '약·대략·정도' 같은 근사 표현이 있음
    start: float
    end: float
    precise: bool


def find_numbers(view: TranscriptView) -> list[NumberMention]:
    out: list[NumberMention] = []
    for seg in view.segments:
        for m in R.NUMBER_RE.finditer(seg.text):
            a = m.start()
            b = a + len(m.group().rstrip())  # 뒤에 붙은 공백은 값에 넣지 않는다
            unit = m.group("aunit") or m.group("sunit") or m.group("nunit")
            if m.group("arabic") is not None:
                if unit is None:
                    digits = "".join(ch for ch in m.group() if ch.isdigit())  # 단위 없는 숫자
                    if len(digits) < 2 and not any(c in m.group() for c in ",."):
                        continue  # 단위 없는 한 자리 숫자는 통계로 보지 않는다
                    cat = "기타 숫자"
                else:
                    cat = R.UNIT_TO_CATEGORY[unit]
            elif m.group("native") is not None:
                cat = R.UNIT_TO_CATEGORY.get(unit, "수량")
            else:
                cat = R.UNIT_TO_CATEGORY[unit]
            around = seg.text[max(0, a - 8):a] + " " + seg.text[b:b + 8]
            ts, te, precise = span_time(seg, a, b)
            out.append(
                NumberMention(Ref(seg.idx, a, b), cat, bool(R.APPROX_WORDS.search(around)), ts, te, precise)
            )
    return out


# ───────────────────────────── 사실 확인 필요 ─────────────────────────────
@dataclass(frozen=True)
class Reason:
    code: str
    label: str  # 고정 템플릿 문구
    spans: tuple[tuple[int, int], ...]  # 근거가 된 원문 조각의 위치


@dataclass(frozen=True)
class FactCheckItem:
    id: str  # 문장 번호 + 문장 내용의 해시 → 문장이 수정되면 id 가 바뀌어 확인 상태가 초기화된다
    ref: Ref
    reasons: tuple[Reason, ...]
    priority: int


def item_id(idx: int, text: str) -> str:
    return hashlib.sha1(f"{idx}|{text}".encode("utf-8")).hexdigest()[:12]


def fact_check_items(
    view: TranscriptView, numbers: Optional[list[NumberMention]] = None, low_score: float = 0.5
) -> list[FactCheckItem]:
    numbers = find_numbers(view) if numbers is None else numbers
    by_seg: dict[int, list[NumberMention]] = {}
    for n in numbers:
        by_seg.setdefault(n.ref.idx, []).append(n)

    items: list[FactCheckItem] = []
    for seg in view.segments:
        reasons: list[Reason] = []
        for code, (label, pat) in R.FACTCHECK_RULES.items():
            spans = tuple(m.span() for m in pat.finditer(seg.text))
            if spans:
                reasons.append(Reason(code, label, spans))
        nums = by_seg.get(seg.idx, [])
        stat = tuple((n.ref.start, n.ref.end) for n in nums if n.category in R.STAT_CATEGORIES)
        if stat:
            reasons.append(Reason("NUMERIC", R.FC_NUMERIC_LABEL, stat))
        approx = tuple((n.ref.start, n.ref.end) for n in nums if n.approx and n.category in R.STAT_CATEGORIES)
        if approx:
            reasons.append(Reason("APPROX", R.FC_APPROX_LABEL, approx))
        spans_ = _word_spans(seg) if seg.words else None
        if spans_:
            low = tuple(sp for w, sp in zip(seg.words, spans_) if w.score is not None and w.score < low_score)
            if low:
                reasons.append(Reason("LOWCONF", R.FC_LOWCONF_LABEL, low))
        if not seg.speaker_known:
            reasons.append(Reason("UNKNOWN_SPEAKER", R.FC_UNKNOWN_SPEAKER_LABEL, ()))
        if reasons:
            items.append(
                FactCheckItem(
                    id=item_id(seg.idx, seg.text),
                    ref=full_ref(view, seg.idx),
                    reasons=tuple(reasons),
                    priority=sum(R.FC_WEIGHT[r.code] for r in reasons),
                )
            )
    return items


# ───────────────────────────── 핵심 발언 ─────────────────────────────
@dataclass(frozen=True)
class KeyStatement:
    ref: Ref  # 문장 전체
    rank: int
    score: float
    reason_codes: tuple[str, ...]
    terms: tuple[str, ...]  # 근거가 된 반복 주제어(원문 표기)


def _term_occurrences(seg: SegView) -> dict[str, tuple[int, int]]:
    """어간 → 문장 안 첫 위치(원문에서 어간 길이만큼)."""
    occ: dict[str, tuple[int, int]] = {}
    for stem, a, _b in content_terms(seg.text):
        occ.setdefault(stem, (a, a + len(stem)))
    return occ


def key_statements(
    view: TranscriptView,
    top_n: int = 10,
    speakers: Optional[Iterable[str]] = None,
    min_chars: int = 15,
    numbers: Optional[list[NumberMention]] = None,
) -> list[KeyStatement]:
    """핵심 발언 후보를 점수 순으로 고른다. 문장을 고르기만 하며 내용은 건드리지 않는다.

    점수 = 반복 주제어 + 수치 + 강조 + 계획·약속 + 주장 표현 (질문은 감점). 기자가 직접 판단할 수 있도록
    각 발언에 '왜 골랐는지'(reason_codes)를 함께 돌려준다.
    """
    wanted = set(speakers or [])
    pool = [s for s in view.segments if (not wanted or s.speaker in wanted)]
    occs = {s.idx: _term_occurrences(s) for s in pool}
    df = Counter(t for o in occs.values() for t in o)
    n = max(1, len(pool))
    recurring = {t for t, c in df.items() if c >= 2 and c <= max(2, 0.5 * n)}
    stat_idx = {m.ref.idx for m in (find_numbers(view) if numbers is None else numbers)
                if m.category in R.STAT_CATEGORIES}

    scored = []
    for seg in pool:
        if _chars(seg.text) < min_chars:
            continue
        hit_terms = [t for t in occs[seg.idx] if t in recurring]
        topic = min(3.0, sum(min(df[t], 6) / 6 for t in hit_terms))
        codes, score = [], 0.0
        if topic >= 0.5:
            codes.append("TOPIC")
            score += topic
        if seg.idx in stat_idx:
            codes.append("NUMBER")
            score += 1.5
        for code, pat, w in (("EMPHASIS", R.EMPHASIS, 1.5), ("COMMIT", R.COMMIT, 1.0), ("CLAIM", R.CLAIM, 1.0)):
            if pat.search(seg.text):
                codes.append(code)
                score += w
        if not codes:
            continue
        if is_question(seg.text):
            score -= 3.0
        score += min(1.0, _chars(seg.text) / 80) * 0.5
        if score <= 0:
            continue
        terms = tuple(seg.text[a:b] for t, (a, b) in occs[seg.idx].items() if t in recurring)
        scored.append((score, seg, tuple(codes), terms, {t for t in occs[seg.idx]}))

    scored.sort(key=lambda x: (-x[0], x[1].idx))
    picked: list[tuple] = []
    for item in scored:
        if len(picked) >= top_n:
            break
        terms_i = item[4]
        if any(terms_i and len(terms_i & p[4]) / len(terms_i | p[4]) >= 0.6 for p in picked):
            continue  # 이미 고른 발언과 사실상 같은 내용
        picked.append(item)
    return [
        KeyStatement(full_ref(view, seg.idx), rank, round(score, 2), codes, terms)
        for rank, (score, seg, codes, terms, _t) in enumerate(picked, 1)
    ]


# ───────────────────────────── 키워드 검색 ─────────────────────────────
@dataclass(frozen=True)
class Hit:
    query: str
    ref: Ref  # 일치한 글자 조각
    start: float
    end: float
    precise: bool  # True: 단어 시간으로 좁힘 / False: 문장 전체 시간


@dataclass(frozen=True)
class TimeRange:
    start: float
    end: float
    hit_count: int
    queries: tuple[str, ...]
    idxs: tuple[int, ...]


@dataclass(frozen=True)
class SearchResult:
    queries: tuple[str, ...]
    hits: tuple[Hit, ...]
    ranges: tuple[TimeRange, ...]
    counts: dict


def search_keywords(
    view: TranscriptView,
    queries: Iterable[str],
    anywhere: bool = False,
    merge_gap: float = 30.0,
    require_all: bool = False,
    speakers: Optional[Iterable[str]] = None,
) -> SearchResult:
    """키워드가 언급된 위치와 시간대. 띄어쓰기 차이는 무시한다.

    ranges: 가까운(merge_gap 초 이내) 언급을 하나의 시간대로 묶음. require_all=True 이면 모든 키워드가
    함께 나타난 시간대만 남긴다.
    """
    qs = tuple(dict.fromkeys(q.strip() for q in queries if q and q.strip()))
    wanted = set(speakers or [])
    hits: list[Hit] = []
    for seg in view.segments:
        if wanted and seg.speaker not in wanted:
            continue
        for q in qs:
            for a, b in find_all(seg.text, q, anywhere=anywhere):
                ts, te, precise = span_time(seg, a, b)
                hits.append(Hit(q, Ref(seg.idx, a, b), ts, te, precise))
    hits.sort(key=lambda h: (h.ref.idx, h.ref.start))

    ranges: list[TimeRange] = []
    group: list[Hit] = []

    def flush() -> None:
        if not group:
            return
        idxs = tuple(sorted({h.ref.idx for h in group}))
        segs = [view.segments[i] for i in idxs]
        ranges.append(
            TimeRange(
                start=min(s.start for s in segs),
                end=max(s.end for s in segs),
                hit_count=len(group),
                queries=tuple(dict.fromkeys(h.query for h in group)),
                idxs=idxs,
            )
        )

    last_end = None
    for h in hits:
        seg = view.segments[h.ref.idx]
        if group and last_end is not None and seg.start - last_end > merge_gap:
            flush()
            group = []
        group.append(h)
        last_end = max(last_end or 0.0, seg.end)
    flush()
    if require_all and len(qs) > 1:
        ranges = [r for r in ranges if set(r.queries) == set(qs)]
    counts = Counter(h.query for h in hits)
    return SearchResult(qs, tuple(hits), tuple(ranges), {q: counts.get(q, 0) for q in qs})


# ───────────────────────────── 주제별 분류 ─────────────────────────────
@dataclass(frozen=True)
class TopicItem:
    ref: Ref  # 문장 전체
    matched: tuple[str, ...]  # 분류 근거가 된 원문 단어(원문 표기)


@dataclass(frozen=True)
class Topic:
    label: str
    kind: str  # 'lexicon' | 'custom' | 'auto'
    keywords: tuple[str, ...]
    items: tuple[TopicItem, ...]
    start: float
    end: float


def classify(
    view: TranscriptView,
    topics: dict[str, list[str]],
    kind: str = "custom",
    speakers: Optional[Iterable[str]] = None,
) -> list[Topic]:
    """키워드 사전으로 발언을 분류한다. 한 발언이 여러 주제에 속할 수 있으며, 근거가 된 단어를 함께 돌려준다.
    사전 단어가 하나도 없는 발언은 어느 주제에도 넣지 않는다(억지로 분류하지 않음)."""
    wanted = set(speakers or [])
    out: list[Topic] = []
    for label, kws in topics.items():
        clean = [k.strip() for k in kws if k and k.strip()]
        items = []
        for seg in view.segments:
            if wanted and seg.speaker not in wanted:
                continue
            matched: list[str] = []
            for kw in clean:
                for a, b in find_all(seg.text, kw):
                    s = seg.text[a:b]
                    if s not in matched:
                        matched.append(s)
            if matched:
                items.append(TopicItem(full_ref(view, seg.idx), tuple(matched)))
        if items:
            segs = [view.segments[i.ref.idx] for i in items]
            out.append(
                Topic(label, kind, tuple(clean), tuple(items), min(s.start for s in segs), max(s.end for s in segs))
            )
    return out


def auto_topics(
    view: TranscriptView,
    max_topics: int = 8,
    min_count: int = 2,
    speakers: Optional[Iterable[str]] = None,
) -> list[Topic]:
    """인터뷰에서 반복해서 등장하는 단어를 주제어로 삼아 묶는다. 라벨은 원문에 나온 단어 그대로다."""
    wanted = set(speakers or [])
    pool = [s for s in view.segments if (not wanted or s.speaker in wanted)]
    occ: dict[str, dict[int, tuple[int, int]]] = {}
    for seg in pool:
        for stem, (a, b) in _term_occurrences(seg).items():
            occ.setdefault(stem, {})[seg.idx] = (a, b)
    n = max(1, len(pool))
    cands = [t for t, d in occ.items() if len(d) >= min_count and len(d) <= max(min_count, 0.6 * n)]
    cands.sort(key=lambda t: (-len(occ[t]), min(occ[t])))
    used: set[str] = set()
    out: list[Topic] = []
    for t in cands:
        if t in used:
            continue
        base = set(occ[t])
        group = [t]
        for u in cands:
            if u == t or u in used:
                continue
            su = set(occ[u])
            if len(base & su) / len(base | su) >= 0.5:
                group.append(u)
        used.update(group)
        idxs = sorted({i for g in group for i in occ[g]})
        items = []
        for i in idxs:
            seg = view.segments[i]
            matched = []
            for g in group:
                if i in occ[g]:
                    a, b = occ[g][i]
                    s = seg.text[a:b]
                    if s not in matched:
                        matched.append(s)
            items.append(TopicItem(full_ref(view, i), tuple(matched)))
        first = min(occ[t])
        a, b = occ[t][first]
        label = view.segments[first].text[a:b]
        segs = [view.segments[i] for i in idxs]
        kws = tuple(dict.fromkeys(view.segments[min(occ[g])].text[slice(*occ[g][min(occ[g])])] for g in group))
        out.append(Topic(label, "auto", kws, tuple(items), min(s.start for s in segs), max(s.end for s in segs)))
        if len(out) >= max_topics:
            break
    return out


def unclassified(view: TranscriptView, topics: Iterable[Topic]) -> list[int]:
    covered = {i.ref.idx for t in topics for i in t.items}
    return [s.idx for s in view.segments if s.idx not in covered]


# ───────────────────────────── 전체 분석 ─────────────────────────────
@dataclass
class AnalysisResult:
    view_hash: str
    version: str
    method: str
    key_statements: list[KeyStatement]
    numbers: list[NumberMention]
    fact_checks: list[FactCheckItem]
    lexicon_topics: list[Topic]
    auto_topics: list[Topic]
    params: dict = field(default_factory=dict)


def analyze(
    view: TranscriptView,
    top_n: int = 10,
    speakers: Optional[Iterable[str]] = None,
    low_score: float = 0.5,
) -> AnalysisResult:
    sp = sorted(set(speakers or []))
    numbers = find_numbers(view)
    return AnalysisResult(
        view_hash=view.hash,
        version=view.version,
        method=ANALYSIS_VERSION,
        key_statements=key_statements(view, top_n, sp, numbers=numbers),
        numbers=numbers,
        fact_checks=fact_check_items(view, numbers, low_score),
        lexicon_topics=classify(view, R.DEFAULT_TOPIC_LEXICON, "lexicon", sp),
        auto_topics=auto_topics(view, speakers=sp),
        params={"top_n": top_n, "speakers": sp, "low_score": low_score},
    )


def _refs(result: AnalysisResult) -> list[Ref]:
    refs = [k.ref for k in result.key_statements] + [n.ref for n in result.numbers]
    refs += [f.ref for f in result.fact_checks]
    for t in result.lexicon_topics + result.auto_topics:
        refs += [i.ref for i in t.items]
    return refs


def verify(result: AnalysisResult, view: TranscriptView) -> None:
    """분석 결과가 현재 전사문과 일치하는지 확인한다. 다르면 AnalysisError."""
    if result.view_hash != view.hash:
        raise AnalysisError("전사문이 바뀌어 분석 결과가 더 이상 맞지 않습니다. 분석을 다시 실행하세요.")
    for r in _refs(result):
        quote(view, r)  # 범위 검증
    for f in result.fact_checks:
        if f.id != item_id(f.ref.idx, view.segments[f.ref.idx].text):
            raise AnalysisError("사실 확인 항목이 현재 문장과 맞지 않습니다.")
