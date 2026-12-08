"""녹취록 질의응답 (순수 파이썬, 규칙 기반, 추출식).

설계 원칙 — 인터뷰에 없는 내용을 만들어 내지 않는다:
  1. '답변'은 새로 쓴 문장이 아니다. 질문과 맞는 **원문 발언(근거)** 과, 수치 질문이면 그 발언 안에서
     **글자 그대로 잘라 낸 값**만 보여 준다. 값은 항상 quote(view, ref) 로만 얻는다.
  2. 질문의 모든 핵심어가 발언에 있을 때만 '찾음', 일부만 있거나 앞 문장 문맥에 기대면 '확인 필요',
     맞는 발언이 없으면 '찾지 못함' 이라고 답한다. 추측으로 채우지 않는다.
  3. 서로 다른 값이 여러 발언에 나오면 하나를 고르지 않고 모두 보여 주며 충돌을 표시한다.
  4. 예/아니오 질문의 참·거짓은 판단하지 않는다. 관련 발언만 보여 준다.
  5. 전사문(EditSession)은 수정하지 않는다. 결과는 문장 번호·글자 범위(Ref)만 가진다.
  6. 도구가 쓰는 문구는 이 파일의 고정 템플릿뿐이다.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Optional

from . import analysis_rules as R
from .analysis import (
    AnalysisError,
    NumberMention,
    Ref,
    TranscriptView,
    find_numbers,
    full_ref,
    is_question,
    quote,
    span_time,
)
from .korean_text import find_all, prepare, query_terms

QA_VERSION = "qa-1"
MIN_COVERAGE = 0.4  # 질문 핵심어 가중치의 이만큼은 확인돼야 근거 후보

# 질문 유형
Q_NUMBER, Q_DATE, Q_PERSON, Q_GENERIC = "number", "date", "person", "generic"

# 상태
FOUND, WEAK, NONE = "found", "weak", "none"

# 같은 뜻의 다른 표기(보수적으로 작게). 질문의 단어 → 녹취록에서 대신 찾아볼 표현.
SYNONYMS: dict[str, tuple[str, ...]] = {
    "추경": ("추가경정", "추가 경정"),
    "추가경정": ("추경",),
    "차관": ("차관님",),
    "예산": ("예산안",),
    "물가": ("인플레이션",),
    "인플레이션": ("물가",),
    "월세": ("임대료",),
    "임대료": ("월세",),
}

# 값 종류를 알려 주는 단어: 검색어에서는 빼고 값 유형 판단에만 쓴다.
_NUMBER_HINT = re.compile(r"얼마|몇|퍼센트|%|비율|규모|금액|액수|수치|숫자|통계|증가율|인상률")
_RATIO_HINT = re.compile(r"퍼센트|%|비율|증가율|인상률|몇\s*퍼")
_DATE_HINT = re.compile(r"언제|몇\s*월|몇\s*일|몇\s*년|며칠|시기|날짜|시점")
_PERSON_HINT = re.compile(r"누가|누구|어느\s*분|누구를")
_HINT_TERMS = frozenset("퍼센트 비율 규모 금액 액수 수치 숫자 통계 증가율 인상률 시기 날짜 시점 며칠".split())

_NUM_CATS_RATIO = ("비율",)
_NUM_CATS_MONEY_ETC = ("금액", "비율", "수량", "순위·배수")
_NUM_CATS_DATE = ("연도·날짜", "기간·시간")
_NUM_CATS_ALL = tuple(R.NUMBER_CATEGORIES)


class QAError(AnalysisError):
    pass


def norm_value(text: str) -> str:
    """값 비교용 정규화(공백·쉼표 제거). 표시에는 쓰지 않는다."""
    return re.sub(r"[\s,]", "", text)


# ───────────────────────────── 질문 해석 ─────────────────────────────
@dataclass(frozen=True)
class Parsed:
    question: str
    qtype: str
    terms: tuple[str, ...]
    wanted_categories: tuple[str, ...]  # 수치·날짜 질문에서 찾을 값 범주


def parse_question(question: str) -> Parsed:
    q = question.strip()
    if not q:
        raise QAError("질문이 비어 있습니다.")
    terms = [t for t in query_terms(q) if t not in _HINT_TERMS]
    if _DATE_HINT.search(q):
        qtype, cats = Q_DATE, _NUM_CATS_DATE
    elif _NUMBER_HINT.search(q):
        qtype = Q_NUMBER
        cats = _NUM_CATS_RATIO if _RATIO_HINT.search(q) else _NUM_CATS_MONEY_ETC
        if re.search(r"몇\s*(명|개|건|곳|가구|채|배|위|번)", q):
            cats = _NUM_CATS_MONEY_ETC
    elif _PERSON_HINT.search(q):
        qtype, cats = Q_PERSON, ()
    else:
        qtype, cats = Q_GENERIC, ()
    return Parsed(q, qtype, tuple(terms), tuple(cats))


# ───────────────────────────── 결과 구조 ─────────────────────────────
@dataclass(frozen=True)
class Evidence:
    ref: Ref  # 발언 전체
    score: float
    coverage: float  # 질문 핵심어 중 이 발언(+화자명)에서 확인된 비율 0~1
    matched: tuple[tuple[int, int], ...]  # 발언 안에서 질문 단어가 나온 글자 범위
    matched_terms: tuple[str, ...]
    speaker_terms: tuple[str, ...]  # 화자 이름에서 확인된 단어
    context_terms: tuple[str, ...]  # 앞 문장에서만 확인된 단어(문맥)
    numbers: tuple[NumberMention, ...]
    start: float  # 이동·재생에 쓸 시각(숫자가 있으면 숫자 위치)
    end: float
    context: tuple[int, ...]  # 함께 보여 줄 앞뒤 문장 번호


@dataclass(frozen=True)
class FoundValue:
    ref: Ref  # 값 자체의 글자 범위 → quote 로 원문 그대로 얻는다
    category: str
    approx: bool
    start: float
    end: float
    evidence_rank: int  # 근거 목록(evidences)의 몇 번째 발언에서 나왔는지(0부터)


@dataclass
class QAResult:
    question: str
    qtype: str
    terms: tuple[str, ...]
    status: str
    evidences: list[Evidence]
    values: list[FoundValue]
    distinct_values: int  # 서로 다른 값 개수(공백·쉼표 무시)
    conflict: bool
    notes: list[str]
    version: str
    transcript_hash: str
    qa_version: str = QA_VERSION


# 고정 문구
HEADLINE = {
    FOUND: "관련 발언을 찾았습니다.",
    WEAK: "일부만 일치하는 발언입니다. 확인 필요",
    NONE: "녹취록에서 근거를 찾지 못했습니다.",
}
NOTE_NONE = "질문의 핵심어가 포함된 발언이 없습니다. 다른 표현(동의어·줄임말)으로 다시 물어보세요."
NOTE_WEAK = "질문의 핵심어 중 일부만 발언에 있거나, 앞 문장 문맥에 기대고 있습니다. 원문을 직접 확인하세요."
NOTE_CONFLICT = "서로 다른 값이 나옵니다. 하나로 단정하지 않고 모두 보여 줍니다. 확인 필요"
NOTE_APPROX = "'약·정도' 등 근사 표현이 붙은 값이 있습니다. 정확한 수치가 아닐 수 있습니다."
NOTE_NO_VALUE = "관련 발언은 찾았지만 질문한 형식의 값(숫자·날짜)이 발언에 없습니다."
NOTE_YESNO = "맞다/아니다를 판단하지 않습니다. 근거 발언을 직접 읽고 판단하세요."
NOTE_PERSON = "발언자는 화자 이름 기준입니다. 화자 분리·이름 지정이 맞는지 확인하세요."
NOTE_ASR = "음성 인식 오류로 단어가 달리 적혔을 수 있습니다. 결과가 없으면 다른 표현으로도 물어보세요."


# ───────────────────────────── 검색 ─────────────────────────────
def _variants(term: str) -> list[str]:
    return [term, *SYNONYMS.get(term, ())]


def _term_spans(prep, text: str, term: str) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for v in _variants(term):
        out.extend(find_all(text, v, prepared=prep))
    return sorted(set(out))


def answer(
    view: TranscriptView,
    question: str,
    top_k: int = 5,
) -> QAResult:
    p = parse_question(question)
    segs = view.segments
    terms = p.terms
    n = len(segs)
    notes: list[str] = []

    if p.qtype == Q_GENERIC and re.search(r"(했지|했나|했죠|맞지|맞나|맞죠|있지|없지|인가|입니까|했어)\s*\??$", p.question):
        notes.append(NOTE_YESNO)
    if p.qtype == Q_PERSON:
        notes.append(NOTE_PERSON)

    if not terms:
        return QAResult(p.question, p.qtype, terms, NONE, [], [], 0, False,
                        ["질문에서 검색할 핵심어를 찾지 못했습니다. 인물·주제·사건 이름을 넣어 다시 물어보세요."],
                        view.version, view.hash)

    preps = [prepare(s.text) for s in segs]
    spans = [{t: _term_spans(preps[i], segs[i].text, t) for t in terms} for i in range(n)]
    spk_hit = []
    for s in segs:
        spk = "".join(s.speaker.split()).lower() if s.speaker_known else ""
        spk_hit.append({t for t in terms if spk and any("".join(v.split()).lower() in spk for v in _variants(t))})
    df = {t: sum(1 for i in range(n) if spans[i][t] or t in spk_hit[i]) for t in terms}
    idf = {t: math.log(1 + (n + 1) / (1 + df[t])) for t in terms if df[t]}
    # 녹취록 어디에도 없는 단어(오타·인식 오류·애초에 없는 주제)는 가장 희귀한 단어로 치지 않고 평균 비중만 준다.
    # 그래야 한 단어가 어긋났다고 나머지 일치까지 '없음'이 되지 않고, 대신 일치율이 낮아 '확인 필요'로 내려간다.
    fill = sum(idf.values()) / len(idf) if idf else 1.0
    idf.update({t: fill for t in terms if not df[t]})
    total_w = sum(idf.values())

    numbers_by_seg: dict[int, list[NumberMention]] = {}
    if p.qtype in (Q_NUMBER, Q_DATE):
        for m in find_numbers(view):
            if m.category in p.wanted_categories:
                numbers_by_seg.setdefault(m.ref.idx, []).append(m)

    cands: list[Evidence] = []
    for i in range(n):
        in_text = [t for t in terms if spans[i][t]]
        in_spk = [t for t in terms if t not in in_text and t in spk_hit[i]]
        ctx_terms: list[str] = []
        if i > 0:
            ctx_terms = [t for t in terms if t not in in_text and t not in in_spk and spans[i - 1][t]]
        if not in_text and not in_spk:
            continue  # 이 발언 자체에 질문 단어가 없으면 근거 후보가 아니다
        # 화자 이름만으로 일치한 발언(질문 단어가 본문에 하나도 없음)은 본문 일치가 있을 때만 인정한다
        if not in_text and not (p.qtype in (Q_NUMBER, Q_DATE) and numbers_by_seg.get(i)):
            continue
        w_text = sum(idf[t] for t in in_text)
        w_spk = sum(idf[t] for t in in_spk)
        w_ctx = sum(idf[t] for t in ctx_terms)
        coverage = (w_text + w_spk + 0.5 * w_ctx) / total_w
        nums = tuple(numbers_by_seg.get(i, ()))
        score = w_text + 0.7 * w_spk + 0.4 * w_ctx
        if nums:
            score += 0.5
        if is_question(segs[i].text) and p.qtype in (Q_NUMBER, Q_DATE):
            score *= 0.6  # 묻는 말보다 답하는 말을 앞세운다
        matched = tuple(sorted({sp for t in in_text for sp in spans[i][t]}))
        if nums:
            start = min(m.start for m in nums)
            end = max(m.end for m in nums)
        elif matched:
            start, end, _ = span_time(segs[i], matched[0][0], matched[0][1])
        else:
            start, end = segs[i].start, segs[i].end
        ctx = tuple(j for j in (i - 1, i + 1) if 0 <= j < n)
        cands.append(
            Evidence(full_ref(view, i), score, min(1.0, coverage), matched, tuple(in_text),
                     tuple(in_spk), tuple(ctx_terms), nums, start, end, ctx)
        )

    cands = [e for e in cands if e.coverage >= MIN_COVERAGE]  # 우연히 한 단어만 겹친 발언은 근거로 올리지 않는다
    cands.sort(key=lambda e: (-e.score, e.ref.idx))
    evs = cands[:top_k]
    # 수치 질문: 값이 있는 근거를 앞에 둔다(점수 순서는 유지)
    if p.qtype in (Q_NUMBER, Q_DATE):
        evs = sorted(evs, key=lambda e: (0 if e.numbers else 1, -e.score, e.ref.idx))

    if not evs:
        return QAResult(p.question, p.qtype, terms, NONE, [], [], 0, False, [NOTE_NONE, NOTE_ASR],
                        view.version, view.hash)

    best = max(e.coverage for e in evs)
    full = any(e.coverage >= 0.999 and not e.context_terms for e in evs)
    status = FOUND if full else WEAK
    if best < 0.5:
        status = NONE if not full else status
    if status == NONE:
        return QAResult(p.question, p.qtype, terms, NONE, [], [], 0, False, [NOTE_NONE, NOTE_ASR],
                        view.version, view.hash)

    values: list[FoundValue] = []
    for rank, e in enumerate(evs):
        # 충분히 일치한 근거의 값만 '찾은 값'으로 올린다
        if e.coverage < 0.5:
            continue
        for m in e.numbers:
            values.append(FoundValue(m.ref, m.category, m.approx, m.start, m.end, rank))
    norms = {norm_value(quote(view, v.ref)) for v in values}
    conflict = len(norms) > 1

    if p.qtype in (Q_NUMBER, Q_DATE):
        if not values:
            notes.append(NOTE_NO_VALUE)
            status = WEAK if status == FOUND else status
        if any(v.approx for v in values):
            notes.append(NOTE_APPROX)
    if status == WEAK:
        notes.append(NOTE_WEAK)
    if conflict:
        notes.append(NOTE_CONFLICT)
    return QAResult(p.question, p.qtype, terms, status, evs, values, len(norms), conflict, notes,
                    view.version, view.hash)


# ───────────────────────────── 검증 ─────────────────────────────
def verify(result: QAResult, view: TranscriptView) -> None:
    """결과의 모든 값·근거가 현재 전사문의 글자 그대로인지 확인한다. 어긋나면 QAError."""
    if result.transcript_hash != view.hash:
        raise QAError("전사문이 바뀌어 이 답변은 더 이상 유효하지 않습니다. 다시 질문하세요.")
    for e in result.evidences:
        quote(view, e.ref)
        for a, b in e.matched:
            if not (0 <= a < b <= e.ref.end):
                raise QAError("근거 강조 범위가 올바르지 않습니다.")
    for v in result.values:
        text = quote(view, v.ref)
        if not text.strip():
            raise QAError("빈 값입니다.")
