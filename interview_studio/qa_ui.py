"""'질문하기' 탭 화면. streamlit 모듈(st)·components 를 인자로 받아 app.py 와 테스트에서 함께 쓴다.

화면 원칙(인터뷰에 없는 내용을 만들지 않기 위해):
  - 답은 '발언에서 찾은 값'(원문 그대로 잘라 낸 것)과 근거 발언(원문 전체, 질문과 겹친 부분만 강조)뿐이다.
  - 도구가 쓴 문구(상태·안내)와 녹취록 발언은 서로 다른 서식으로 구분한다. 발언은 항상 인용 표시 안에 둔다.
  - 모든 근거에 원본 타임스탬프를 붙이고, 버튼을 누르면 타임라인이 그 발언으로 이동한다.
"""
from __future__ import annotations

from typing import Callable, Optional

from . import analysis as A
from . import qa as Q
from .analysis_ui import marked, ui_escape
from .editing import EditSession
from .models import format_timestamp
from .timeline import build_timeline_html

STATUS_ICON = {Q.FOUND: "✅", Q.WEAK: "⚠️", Q.NONE: "❌"}
WHICH_LABELS = {"편집본": "edited", "원본": "original"}
CACHE_LIMIT = 20
EXAMPLES = ["환경부 차관이 이번에 예산 얼마 추경했다고 했지?", "물가가 몇 퍼센트 올랐다고 했나요?", "누가 불법 하도급을 언급했나요?"]


def _key(uid: str, *parts) -> str:
    return "::".join(["qa", uid, *map(str, parts)])


def _cached_answer(ss, view: A.TranscriptView, question: str):
    cache = ss.setdefault("qa_cache", {})
    k = (question, view.version, view.hash)
    if k not in cache:
        if len(cache) >= CACHE_LIMIT:
            cache.pop(next(iter(cache)))
        cache[k] = Q.answer(view, question)
    return cache[k]


def _value_lines(view: A.TranscriptView, res: Q.QAResult) -> list[tuple[str, Q.FoundValue, int]]:
    """같은 값(공백·쉼표 무시)은 한 줄로 묶고 처음 나온 위치를 대표로 삼는다. (값 원문, 대표 위치, 등장 횟수)"""
    seen: dict[str, list] = {}
    for v in res.values:
        text = A.quote(view, v.ref)
        entry = seen.setdefault(Q.norm_value(text), [text, v, 0])
        entry[2] += 1
    return [(t, v, n) for t, v, n in seen.values()]


def render_qa_tab(
    st,
    components,
    edit: EditSession,
    ss,
    player: Optional[dict],
    order: dict,
    audio_format: Optional[str] = None,
    on_focus: Optional[Callable[[], None]] = None,
) -> None:
    uid = edit.uid
    st.caption(
        "녹취록에서 질문의 근거를 찾아 **원문 발언과 타임스탬프**로 보여 줍니다. "
        "AI 가 답변 문장을 새로 쓰지 않으며, 수치·날짜는 발언에 나온 표현을 글자 그대로 가져옵니다. "
        "녹취록에 없으면 ‘찾지 못했습니다’라고 답합니다."
    )
    which_label = st.radio("검색 대상 전사문", list(WHICH_LABELS), horizontal=True, key=_key(uid, "which"))
    which = WHICH_LABELS.get(which_label, "edited")
    with st.form(_key(uid, "form")):
        question = st.text_input("질문", key=_key(uid, "q"), placeholder=EXAMPLES[0])
        submitted = st.form_submit_button("🔎 질문하기", type="primary")
    if submitted:
        q = (question or "").strip()
        if q:
            ss["qa_current"] = q
            ss.pop("tl_focus", None)
        else:
            st.warning("질문을 입력하세요.")
    q = ss.get("qa_current")
    if not q:
        st.caption("예: " + " · ".join(f"“{e}”" for e in EXAMPLES))
        return

    view = A.build_view(edit, which)
    try:
        res = _cached_answer(ss, view, q)
        Q.verify(res, view)
    except Q.QAError as exc:
        st.error(str(exc))
        return

    st.markdown("**질문**  " + ui_escape(q) + f"  ·  검색 대상: {which_label}")
    st.markdown(f"{STATUS_ICON[res.status]} **{Q.HEADLINE[res.status]}**")
    for note in res.notes:
        st.caption("※ " + note)
    if res.status == Q.NONE:
        return

    # ── 발언에서 찾은 값 ──
    lines = _value_lines(view, res)
    if lines:
        st.markdown("**발언에서 찾은 값** (녹취록 표현 그대로)")
        for text, v, n in lines:
            seg = view.segments[v.ref.idx]
            suffix = f" · {n}곳에서 같은 값" if n > 1 else ""
            approx = " · 근사 표현 포함, 확인 필요" if v.approx else ""
            st.markdown(
                f"- **{ui_escape(text)}** (확인: 녹취록 {format_timestamp(v.start)} "
                f"“{ui_escape(A.quote(view, A.full_ref(view, v.ref.idx)))}”){suffix}{approx}"
            )

    # ── 근거 발언 ──
    st.markdown("**근거 발언** (원문 · 질문과 겹친 부분 강조)")
    for rank, e in enumerate(res.evidences):
        seg = view.segments[e.ref.idx]
        label = (
            f"#{e.ref.idx + 1} · {format_timestamp(seg.start)} – {format_timestamp(seg.end)} · {seg.speaker}"
        )
        with st.container(border=True):
            st.markdown(f"`{label}`")
            st.markdown("“" + marked(A.quote(view, e.ref), e.matched) + "”")
            extra = []
            if e.speaker_terms:
                extra.append("화자 이름에서 확인: " + ", ".join(e.speaker_terms))
            if e.context_terms:
                extra.append("앞 문장에서만 확인: " + ", ".join(e.context_terms))
            if e.coverage < 0.999:
                extra.append(f"질문 단어 일치 {int(e.coverage * 100)}%")
            if extra:
                st.caption(" · ".join(extra))
            with st.expander("앞뒤 문장 (참고 · 원문)"):
                for j in sorted(set(e.context)):
                    s2 = view.segments[j]
                    st.markdown(
                        f"`{format_timestamp(s2.start)}` **{ui_escape(s2.speaker)}**: “{ui_escape(s2.text)}”"
                    )
            if st.button("⏱ 타임라인에서 보기", key=_key(uid, "go", rank, e.ref.idx)):
                ss["tl_focus"] = (float(seg.start), float(e.start))
                if on_focus:
                    on_focus()

    focus = ss.get("tl_focus")
    if focus:
        st.markdown("**타임라인** — 근거 발언이 표시되고 재생 위치가 맞춰져 있습니다. 시각을 누르면 그 발언부터 재생됩니다.")
        st.caption("‘⏱ 타임라인’ 탭에도 같은 위치가 표시됩니다.")
        try:
            segs = [s for s in edit.named_segments("edited")]
            components.html(
                build_timeline_html(segs, (player or {}).get("uri"), order, None, focus),
                height=460, scrolling=False,
            )
        except Exception as exc:  # noqa: BLE001
            st.error(f"타임라인을 표시하지 못했습니다: {exc}")
