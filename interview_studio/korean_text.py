"""한국어 텍스트 보조 함수 (형태소 분석기 없이 동작하는 가벼운 규칙).

분석 기능이 '원문에 실제로 있는 글자 범위'만 가리키도록, 모든 함수는 원문 문자열의 위치(start, end)를
함께 돌려준다. 어간 추출(stem)은 **빈도 계산과 검색 매칭용**이며 화면에 보이는 인용문에는 쓰지 않는다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_TOKEN_RE = re.compile(r"\d[\d,]*(?:\.\d+)?|[A-Za-z]+|[가-힣]+")

# 용언 활용 어미 (명사 + 하다/되다 꼴에서 명사만 남기기 위함). 긴 것부터 시도한다.
_VERBAL = sorted(
    [
        "했습니다", "합니다", "했다", "한다", "하는", "하고", "하면", "하게", "하지", "해서", "해야", "했던",
        "하며", "하기", "하여", "했고", "했는데", "하는데", "됩니다", "됐다", "되는", "되고", "되어", "돼서",
        "되면", "됐습니다", "되었다", "되었습니다", "하겠습니다", "하겠다", "할", "한", "해", "함", "됨",
    ],
    key=len,
    reverse=True,
)

# 조사. 긴 것부터 시도한다.
_JOSA = sorted(
    [
        "에서는", "에게서", "으로서", "으로써", "으로는", "에서도", "이라고", "이라는", "에서의", "으로의",
        "라고", "라는", "에서", "에게", "한테", "까지", "부터", "마다", "보다", "처럼", "같이", "으로", "이나",
        "이며", "이고", "이다", "에는", "에도", "께서", "조차", "마저", "만이", "에의", "과의", "와의",
        "은", "는", "이", "가", "을", "를", "의", "에", "도", "로", "와", "과", "만", "나", "며", "고", "랑", "께",
    ],
    key=len,
    reverse=True,
)

STOPWORDS = frozenset(
    """
    그리고 그래서 그런데 하지만 그러나 그러면 그래도 또한 따라서 즉 결국 우선 일단 이제 지금 오늘 어제 내일
    저는 제가 저희 우리 우리가 나는 내가 너무 정말 진짜 아주 매우 그냥 조금 약간 사실 사실은 물론 역시 아마
    이게 그게 저게 이것 그것 저것 이런 그런 저런 어떤 무슨 무엇 어떻게 왜 어디 누가 누구 언제
    때문 생각 말씀 부분 경우 정도 관련 대한 통해 위해 대해 같은 있는 없는 하는 되는 이렇게 그렇게 저렇게
    때 중 등 및 것 수 거 게 걸 점 번 분 쪽 안 못 더 또 다 많이 많은 모든 모두 계속 항상 자꾸
    네 예 아니 아니요 음 어 그 이 저 뭐 좀 막 약 한 두 세 네 하나 둘
    가장 특히 매우 훨씬 다시 아직 이미 바로 거의 이후 이전 최근 요즘 여기 거기 저기
    말씀드리 말씀드릴 말하 얘기 이야기 질문 답변 대답 맞아 맞습니다 그렇습니다 그렇죠 그렇 그럼
    """.split()
)


@dataclass(frozen=True)
class Tok:
    text: str
    start: int
    end: int


def tokens(text: str) -> list[Tok]:
    return [Tok(m.group(), m.start(), m.end()) for m in _TOKEN_RE.finditer(text)]


def stem(token: str) -> str:
    """조사·용언 어미를 걷어낸 대략의 어간(명사). 한글 2자 미만이 되면 원래 토큰을 돌려준다."""
    t = token.lower()
    if not re.fullmatch(r"[가-힣]+", t):
        return t
    for suf in _VERBAL:
        if t.endswith(suf) and len(t) - len(suf) >= 2:
            return t[: -len(suf)]
    for suf in _JOSA:
        if t.endswith(suf) and len(t) - len(suf) >= 2:
            return t[: -len(suf)]
    return t


def _is_term(stem_: str, raw: str) -> bool:
    if stem_ in STOPWORDS or raw in STOPWORDS:
        return False
    if stem_.isdigit() or re.fullmatch(r"\d[\d,.]*", stem_):
        return False
    if len(stem_) < 2:
        return False
    # 서술어(…다, …요, …까, …죠)로 끝나는 말은 주제어로 쓰지 않는다
    if re.fullmatch(r"[가-힣]+", stem_) and stem_[-1] in "다요까죠네데"  and len(stem_) <= 4:
        return False
    return True


def content_terms(text: str) -> list[tuple[str, int, int]]:
    """(어간, 원문 시작, 원문 끝) 목록. 불용어·서술어는 제외."""
    out = []
    for tok in tokens(text):
        s = stem(tok.text)
        if _is_term(s, tok.text.lower()):
            out.append((s, tok.start, tok.end))
    return out


def compact_with_map(text: str) -> tuple[str, list[int]]:
    """공백을 제거한 문자열과, 각 글자가 원문에서 위치한 인덱스 목록."""
    chars, idx = [], []
    for i, ch in enumerate(text):
        if not ch.isspace():
            chars.append(ch.lower())
            idx.append(i)
    return "".join(chars), idx


def find_all(text: str, query: str, anywhere: bool = False) -> list[tuple[int, int]]:
    """원문에서 query 가 나타난 (시작, 끝) 위치 목록.

    - 공백 차이는 무시한다(인식 결과의 띄어쓰기 흔들림 대응): '물가 상승' 으로 '물가상승' 도 찾는다.
    - anywhere=False: 단어의 첫머리에서 시작하는 경우만(‘소비’ → ‘소비자는’ O, ‘비소비’ X).
    - 반환 위치는 원문 기준이므로 text[start:end] 가 실제 발언 조각이다.
    """
    q = "".join(query.split()).lower()
    if not q:
        return []
    compact, idx = compact_with_map(text)
    spans: list[tuple[int, int]] = []
    pos = 0
    while True:
        k = compact.find(q, pos)
        if k < 0:
            break
        start, end = idx[k], idx[k + len(q) - 1] + 1
        at_word_start = start == 0 or text[start - 1].isspace() or not text[start - 1].isalnum()
        if anywhere or at_word_start:
            spans.append((start, end))
        pos = k + len(q)
    return spans


def extend_to_token_end(text: str, end: int) -> int:
    """end 가 단어 중간이면 그 단어의 끝까지 넓힌다(‘물가’ → ‘물가가’)."""
    while end < len(text) and not text[end].isspace() and text[end] not in ".,?!…\"'”’)]":
        end += 1
    return end
