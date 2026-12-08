"""'🔍 분석' 탭 화면 (Streamlit). st 모듈은 인자로 받는다 — 로직은 analysis/notes/report 모듈에 있고 여기는 표시만 한다.

화면 구분 규칙
  · 원문 발언 : 인용(>) 블록. 전사문에서 그대로 가져온 글자(마크다운 서식으로 해석되지 않도록 이스케이프)
  · [분석]     : 회색 캡션. 도구가 정해진 규칙으로 붙인 라벨
  · 기자 메모  : 노란 상자. 기자가 직접 쓴 글
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Callable, Optional

import pandas as pd

from . import analysis as A
from . import analysis_rules as R
from .editing import EditSession
from .models import format_timestamp
from .notes import AnalysisState, NoteError, parse_timestamp
from .report import build_report_docx, build_report_md, md_escape
from .docx_export import DocumentError

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def ui_escape(text: str) -> str:
    """st.markdown 이 서식·수식·이모지 코드(:smile:)·색상 지시자로 해석하지 않도록 이스케이프."""
    return md_escape(text).replace(":", "\\:")


def marked(text: str, spans) -> str:
    """원문은 그대로 두고 spans 구간만 배경색으로 강조(스트림릿 색상 지시자)."""
    out, pos = [], 0
    for a, b in sorted(set(spans)):
        a, b = max(a, pos), min(b, len(text))
        if b <= a:
            continue
        out.append(ui_escape(text[pos:a]))
        out.append(":orange-background[" + ui_escape(text[a:b]) + "]")
        pos = b
    out.append(ui_escape(text[pos:]))
    return "".join(out)


def stamp(view: A.TranscriptView, idx: int) -> str:
    s = view.segments[idx]
    return f"#{idx + 1} · {format_timestamp(s.start)} – {format_timestamp(s.end)}"


def short(text: str, n: int = 34) -> str:
    t = " ".join(text.split())
    return t if len(t) <= n else t[: n - 1] + "…"


class Ctx:
    """화면 한 번 그리는 동안 쓰는 값 묶음."""

    def __init__(self, st, edit: EditSession, ss, state: AnalysisState, persist: Callable[[], None], view, res, which):
        self.st, self.edit, self.ss, self.state, self.persist = st, edit, ss, state, persist
        self.view, self.res, self.which = view, res, which
        self.uid = edit.uid

    def key(self, *parts) -> str:
        return "::".join(["an", self.uid, *map(str, parts)])

    def quote(self, idx: int, spans=(), notes: Optional[list[str]] = None, tag: str = "") -> None:
        st, seg = self.st, self.view.segments[idx]
        edited = self.which == "edited" and self.edit.is_modified(idx)
        st.markdown(f"`{stamp(self.view, idx)}` **{ui_escape(seg.speaker)}** {tag}" + (" · ✏️ 편집됨" if edited else ""))
        st.markdown("> " + marked(seg.text, spans))
        for n in notes or []:
            st.caption("[분석] " + n)
        for m in self.state.memos_sorted():
            if m.idx == idx:
                st.warning(f"**기자 메모** `{format_timestamp(m.time)}` — {ui_escape(m.text)}", icon="📝")


def get_analysis(st, edit: EditSession, ss, which: str, speakers: list[str], top_n: int, slot: str = "analysis_cache"):
    key = (edit.uid, edit.revision, which, tuple(speakers), top_n)
    cached = ss.get(slot)
    if cached and cached[0] == key:
        return cached[1], cached[2]
    view = A.build_view(edit, which)
    res = A.analyze(view, top_n=top_n, speakers=speakers)
    A.verify(res, view)
    ss[slot] = (key, view, res)
    return view, res


def render_analysis_tab(st, edit: EditSession, ss, state: AnalysisState, persist: Callable[[], None]) -> None:
    st.caption(
        "인터뷰에서 **실제로 나온 발언만** 골라 보여 줍니다. 요약·재작성을 하지 않으며(생성형 AI 미사용), "
        "인용문은 전사문 그대로입니다. 도구가 붙인 라벨은 [분석], 기자가 쓴 글은 📝 기자 메모로 구분됩니다. "
        "표시된 내용은 모두 후보이니 기자가 직접 판단하세요."
    )
    uid = edit.uid
    c1, c2, c3 = st.columns([2, 3, 2])
    ver_label = c1.radio("분석할 전사문", ["편집본", "원본(자동 인식 그대로)"], horizontal=True, key=f"an_ver::{uid}")
    which = "edited" if ver_label == "편집본" else "original"
    names = edit.speaker_choices() if edit.diarized else []
    spk = c2.multiselect("분석 대상 화자 (비우면 전체 — 핵심 발언·주제·검색에 적용)", names,
                         key=f"an_spk::{uid}::{hashlib.md5('|'.join(names).encode()).hexdigest()[:6]}") if names else []
    top_n = int(c3.slider("핵심 발언 개수", 3, 20, 10, key=f"an_top::{uid}"))
    try:
        view, res = get_analysis(st, edit, ss, which, list(spk), top_n)
    except A.AnalysisError as exc:
        st.error(f"분석에 실패했습니다: {exc}")
        return
    if not view.segments:
        st.info("분석할 발언이 없습니다.")
        return
    if which == "original":
        st.info("원본 전사문 기준 분석입니다. 타임라인에는 편집본 기준 분석만 표시됩니다.")

    ctx = Ctx(st, edit, ss, state, persist, view, res, which)
    flash = ss.pop("an_flash", None)
    if flash:
        st.success(flash)

    t_key, t_search, t_topic, t_num, t_fact, t_memo, t_report = st.tabs(
        ["⭐ 핵심 발언", "🔎 키워드 검색", "🏷️ 주제별", "🔢 숫자·통계", "⚠️ 확인 필요", "📝 메모", "📄 분석 보고서"]
    )
    with t_key:
        _key_statements(ctx)
    with t_search:
        _search(ctx, list(spk))
    with t_topic:
        _topics(ctx, list(spk))
    with t_num:
        _numbers(ctx)
    with t_fact:
        _fact_checks(ctx)
    with t_memo:
        _memos(ctx)
    with t_report:
        _report(ctx)


# ───────────────────────────── 핵심 발언 ─────────────────────────────
def _key_statements(ctx: Ctx) -> None:
    st, res = ctx.st, ctx.res
    st.caption(
        "인터뷰 전반에서 반복되는 주제어·수치·강조·계획·주장 표현이 있는 발언을 점수로 골랐습니다(질문 제외). "
        "선정 근거를 함께 표시하며, 발언 내용은 고치지 않습니다."
    )
    if not res.key_statements:
        st.info("선정된 핵심 발언이 없습니다. (발언이 너무 짧거나 반복되는 주제어·수치가 없을 때)")
        return
    order = st.radio("정렬", ["중요도 순", "시간 순"], horizontal=True, key=ctx.key("key_order"))
    items = list(res.key_statements)
    if order == "시간 순":
        items.sort(key=lambda k: k.ref.idx)
    fc = {f.ref.idx: f for f in res.fact_checks}
    for k in items:
        notes = ["선정 근거: " + " · ".join(R.KEY_REASON_LABELS[c] for c in k.reason_codes)]
        if k.terms:
            notes.append("반복 주제어: " + ", ".join(dict.fromkeys(k.terms)))
        if k.ref.idx in fc:
            notes.append("⚠ 확인 필요: " + " / ".join(r.label for r in fc[k.ref.idx].reasons))
        ctx.quote(k.ref.idx, notes=notes, tag=f"· ⭐ #{k.rank}")
        st.divider()


# ───────────────────────────── 키워드 검색 ─────────────────────────────
def _search(ctx: Ctx, speakers: list[str]) -> None:
    st, view = ctx.st, ctx.view
    st.caption("키워드가 언급된 시간대를 찾습니다. 띄어쓰기 차이는 무시합니다. 쉼표로 여러 키워드를 입력할 수 있습니다.")
    q = st.text_input("키워드 (쉼표로 구분)", key=ctx.key("q"))
    o1, o2, o3 = st.columns(3)
    anywhere = o1.checkbox("단어 중간에서도 찾기", value=False, key=ctx.key("anywhere"),
                           help="끄면 단어의 첫머리에서 시작하는 경우만 찾습니다(‘소비’→‘소비자는’ O, ‘비소비’ X).")
    need_all = o2.checkbox("모든 키워드가 함께 나온 시간대만", value=False, key=ctx.key("all"))
    gap = float(o3.number_input("가까운 언급을 묶는 간격(초)", min_value=5, max_value=600, value=30, key=ctx.key("gap")))
    queries = [x.strip() for x in (q or "").split(",") if x.strip()]
    if not queries:
        st.info("검색할 키워드를 입력하세요.")
    else:
        sr = A.search_keywords(view, queries, anywhere=anywhere, merge_gap=gap, require_all=need_all, speakers=speakers)
        st.write("언급 횟수: " + " · ".join(f"**{ui_escape(k)}** {v}회" for k, v in sr.counts.items()))
        if not sr.hits:
            st.warning("해당 키워드가 언급된 곳이 없습니다.")
        else:
            if sr.ranges:
                st.dataframe(
                    pd.DataFrame({
                        "시간대": [f"{format_timestamp(r.start)} – {format_timestamp(r.end)}" for r in sr.ranges],
                        "언급 수": [r.hit_count for r in sr.ranges],
                        "키워드": [", ".join(r.queries) for r in sr.ranges],
                        "발언 번호": [", ".join(f"#{i + 1}" for i in r.idxs) for r in sr.ranges],
                    }),
                    hide_index=True,
                )
            elif need_all:
                st.warning("모든 키워드가 함께 나온 시간대가 없습니다.")
            by_seg: dict[int, list[A.Hit]] = {}
            for h in sr.hits:
                by_seg.setdefault(h.ref.idx, []).append(h)
            with st.expander(f"언급된 발언 {len(by_seg)}개 (원문)", expanded=True):
                for idx, hs in by_seg.items():
                    notes = ["일치 시각: " + ", ".join(
                        format_timestamp(h.start) + ("" if h.precise else "(문장 단위)") for h in hs)]
                    ctx.quote(idx, spans=[(h.ref.start, h.ref.end) for h in hs], notes=notes)
            if st.button("➕ 이 검색을 보고서에 포함", key=ctx.key("addsearch")):
                specs = ctx.ss.setdefault("searches", [])
                spec = {"queries": queries, "anywhere": anywhere, "gap": gap, "all": need_all, "speakers": speakers}
                if spec not in specs:
                    specs.append(spec)
                ctx.ss["an_flash"] = "보고서에 포함할 검색에 추가했습니다."
                st.rerun()
    specs = ctx.ss.get("searches", [])
    if specs:
        st.markdown("**보고서에 포함할 검색**")
        for i, spec in enumerate(list(specs)):
            a, b = st.columns([6, 1])
            a.write("· " + ", ".join(spec["queries"]) + (" (모두 포함)" if spec["all"] else ""))
            if b.button("삭제", key=ctx.key("delsearch", i)):
                specs.pop(i)
                st.rerun()


# ───────────────────────────── 주제별 ─────────────────────────────
def _topic_block(ctx: Ctx, t: A.Topic) -> None:
    st = ctx.st
    with st.expander(f"{t.label} — 발언 {len(t.items)}건 · {format_timestamp(t.start)} – {format_timestamp(t.end)}"):
        st.caption("[분석] 분류 키워드: " + ", ".join(t.keywords))
        for it in t.items:
            ctx.quote(it.ref.idx, notes=["분류 근거 단어: " + ", ".join(it.matched)])


def _topics(ctx: Ctx, speakers: list[str]) -> None:
    st, state = ctx.st, ctx.state
    st.caption(
        "한 발언이 여러 주제에 속할 수 있습니다. 주제어가 하나도 없는 발언은 억지로 분류하지 않고 ‘미분류’로 둡니다. "
        "분류 근거가 된 단어를 항상 함께 표시합니다."
    )
    with st.expander("➕ 내 주제 만들기 (이름 + 키워드)"):
        name = st.text_input("주제 이름", key=ctx.key("tname"))
        kws = st.text_input("키워드 (쉼표로 구분)", key=ctx.key("tkw"))
        if st.button("주제 저장", key=ctx.key("tsave")):
            try:
                state.set_custom_topic(name, [k for k in (kws or "").split(",")])
                ctx.persist()
                ctx.ss["an_flash"] = f"주제 ‘{name.strip()}’를 저장했습니다."
                st.rerun()
            except NoteError as exc:
                st.error(str(exc))
        for label in list(state.custom_topics):
            a, b = st.columns([6, 1])
            a.write(f"· **{ui_escape(label)}**: {ui_escape(', '.join(state.custom_topics[label]))}")
            if b.button("삭제", key=ctx.key("tdel", label)):
                state.delete_custom_topic(label)
                ctx.persist()
                st.rerun()
    # 분야 사전·자동 주제는 analyze() 결과(캐시됨)를 그대로 쓰고, 직접 만든 주제만 따로 캐시한다
    # (화면은 위젯을 건드릴 때마다 다시 그려지므로 긴 인터뷰에서 매번 다시 계산하면 느려진다)
    ckey = (ctx.view.hash, state.revision, tuple(speakers))
    cached = ctx.ss.get("custom_topic_cache")
    if cached and cached[0] == ckey:
        customs = cached[1]
    else:
        customs = A.classify(ctx.view, state.custom_topics, "custom", speakers) if state.custom_topics else []
        ctx.ss["custom_topic_cache"] = (ckey, customs)
    groups = [("내가 만든 주제", customs), ("분야 사전 기반", ctx.res.lexicon_topics),
              ("반복 주제어 기반 (자동)", ctx.res.auto_topics)]
    allt = []
    for title, topics in groups:
        st.markdown(f"**{title}**")
        if not topics:
            st.caption("해당하는 주제가 없습니다.")
        for t in topics:
            _topic_block(ctx, t)
        allt += topics
    rest = A.unclassified(ctx.view, allt)
    st.caption(f"미분류 발언 {len(rest)}개 (어느 주제어에도 해당하지 않음)")


# ───────────────────────────── 숫자·통계 ─────────────────────────────
def _numbers(ctx: Ctx) -> None:
    st, res, view = ctx.st, ctx.res, ctx.view
    st.caption(
        "‘숫자+단위’ 표현(퍼센트·금액·수량·순위·연도 등)을 찾았습니다. 값은 발언에 나온 글자 그대로입니다. "
        "음성 인식이 숫자를 틀리게 적었을 수 있으니 중요한 수치는 음성으로 다시 확인하세요."
    )
    if not res.numbers:
        st.info("발견된 숫자 표현이 없습니다.")
        return
    cats = [c for c in R.NUMBER_CATEGORIES if any(n.category == c for n in res.numbers)]
    stat_default = [c for c in cats if c in R.STAT_CATEGORIES]
    pick = st.multiselect("범주", cats, default=stat_default or cats, key=ctx.key("numcat"))
    rows = [n for n in res.numbers if n.category in pick]
    st.dataframe(
        pd.DataFrame({
            "발언": [f"#{n.ref.idx + 1}" for n in rows],
            "시각": [format_timestamp(n.start) for n in rows],
            "화자": [view.segments[n.ref.idx].speaker for n in rows],
            "값(원문)": [A.quote(view, n.ref) for n in rows],
            "범주": [n.category for n in rows],
            "근사 표현": ["약·대략 등" if n.approx else "" for n in rows],
            "맥락(원문 문장)": [view.segments[n.ref.idx].text for n in rows],
        }),
        hide_index=True,
    )
    st.caption(f"{len(rows)}건 표시 · 전체 {len(res.numbers)}건")


# ───────────────────────────── 확인 필요 ─────────────────────────────
def _fact_checks(ctx: Ctx) -> None:
    st, res, view, state = ctx.st, ctx.res, ctx.view, ctx.state
    st.caption(
        "도구는 **사실 여부를 판단하지 않습니다.** 확인할 만한 신호(수치·최상급·전해 들은 말·의혹 표현·인용된 자료·"
        "음성 인식 신뢰도 낮음·화자 미확정)가 있는 발언을 표시합니다. 확인한 결과는 기자가 직접 기록합니다. "
        "발언 문장을 수정하면 그 문장의 확인 상태는 초기화됩니다."
    )
    if not res.fact_checks:
        st.info("표시된 항목이 없습니다. (표시가 없다고 사실이라는 뜻은 아닙니다.)")
        return
    valid = {f.id for f in res.fact_checks}
    if ctx.which == "edited":
        stale = [k for k in state.reviews if k not in valid]
        if stale:
            state.prune_reviews(valid)
            ctx.persist()
    f1, f2 = st.columns(2)
    only_open = f1.checkbox("미확인 항목만", value=False, key=ctx.key("fc_open"))
    order = f2.radio("정렬", ["신호 많은 순", "시간 순"], horizontal=True, key=ctx.key("fc_order"))
    items = list(res.fact_checks)
    items.sort(key=(lambda f: (-f.priority, f.ref.idx)) if order == "신호 많은 순" else (lambda f: f.ref.idx))
    if only_open:
        items = [f for f in items if state.review(f.id).status == R.DEFAULT_STATUS]
    n_open = sum(1 for f in res.fact_checks if state.review(f.id).status == R.DEFAULT_STATUS)
    st.write(f"전체 {len(res.fact_checks)}건 · 미확인 {n_open}건")
    if not items:
        st.success("표시할 미확인 항목이 없습니다.")
        return
    df = pd.DataFrame(
        {
            "발언": [f"#{f.ref.idx + 1}" for f in items],
            "시각": [format_timestamp(view.segments[f.ref.idx].start) for f in items],
            "화자": [view.segments[f.ref.idx].speaker for f in items],
            "원문 발언": [A.quote(view, f.ref) for f in items],
            "[분석] 확인 필요 이유": [" / ".join(r.label for r in f.reasons) for f in items],
            "상태": [state.review(f.id).status for f in items],
            "확인 기록(기자)": [state.review(f.id).note for f in items],
        },
        index=[f.id for f in items],
    )
    cfg = {
        "상태": st.column_config.SelectboxColumn("상태", options=R.REVIEW_STATUSES, required=True),
        "확인 기록(기자)": st.column_config.TextColumn("확인 기록(기자)", width="medium"),
        "원문 발언": st.column_config.TextColumn("원문 발언", width="large"),
    }
    with st.form(ctx.key("fc_form")):
        edited = st.data_editor(
            df, key=ctx.key("fc_editor", ctx.state.revision, only_open, order), hide_index=True,
            disabled=["발언", "시각", "화자", "원문 발언", "[분석] 확인 필요 이유"],
            column_config=cfg, num_rows="fixed",
        )
        saved = st.form_submit_button("💾 확인 상태 저장", type="primary")
    if saved:
        changed = 0
        for item_id, row in edited.iterrows():
            status = str(row["상태"]) if not pd.isna(row["상태"]) else R.DEFAULT_STATUS
            note = "" if pd.isna(row["확인 기록(기자)"]) else str(row["확인 기록(기자)"])
            cur = state.review(item_id)
            if (status, note.strip()) != (cur.status, cur.note):
                try:
                    state.set_review(item_id, status, note)
                    changed += 1
                except NoteError as exc:
                    st.error(str(exc))
        if changed:
            ctx.persist()
            ctx.ss["an_flash"] = f"확인 상태 {changed}건을 저장했습니다."
            st.rerun()
        else:
            st.info("변경된 내용이 없습니다.")
    st.caption("각 문장 위의 ⚠ 표시는 타임라인 탭에서도 볼 수 있습니다.")


# ───────────────────────────── 메모 ─────────────────────────────
def _memos(ctx: Ctx) -> None:
    st, view, state = ctx.st, ctx.view, ctx.state
    st.caption(
        "기자가 직접 쓰는 메모입니다. 메모는 발언에 연결되어 타임라인에 📝 로 표시되며(‘메모 표시’로 끌 수 있음), "
        "발언 내용이나 분석 결과를 바꾸지 않습니다. 문장을 수정해도 연결은 유지됩니다."
    )
    idxs = list(range(len(view.segments)))
    with st.form(ctx.key("memo_form")):
        idx = st.selectbox(
            "연결할 발언", idxs, key=ctx.key("memo_idx"),
            format_func=lambda i: f"#{i + 1} {format_timestamp(view.segments[i].start)} {view.segments[i].speaker}: {short(view.segments[i].text)}",
        )
        when = st.text_input("재생 위치 (선택, 예: 1:23 또는 00:01:23) — 입력하면 그 시간에 해당하는 발언에 연결", key=ctx.key("memo_time"))
        text = st.text_area("메모 내용", key=ctx.key("memo_text"), height=100)
        add = st.form_submit_button("📝 메모 추가", type="primary")
    if add:
        try:
            if (when or "").strip():
                memo = state.add_memo(view, text, time=parse_timestamp(when))
            else:
                memo = state.add_memo(view, text, idx=int(idx))
            ctx.persist()
            ctx.ss["an_flash"] = f"메모를 추가했습니다 (#{memo.idx + 1}, {format_timestamp(memo.time)})."
            st.rerun()
        except NoteError as exc:
            st.error(str(exc))
    memos = state.memos_sorted()
    st.markdown(f"**메모 {len(memos)}개** (시간 순)")
    for m in memos:
        if not 0 <= m.idx < len(view.segments):
            st.caption(f"연결된 발언(#{m.idx + 1})이 없어 표시하지 못한 메모가 있습니다.")
            continue
        with st.container(border=True):
            ctx.quote(m.idx, notes=["메모가 연결된 발언"])
            new = st.text_area("메모", value=m.text, key=ctx.key("m", m.id), height=80)
            b1, b2 = st.columns(2)
            if b1.button("수정 저장", key=ctx.key("msave", m.id)):
                try:
                    if state.update_memo(m.id, new):
                        ctx.persist()
                        ctx.ss["an_flash"] = "메모를 수정했습니다."
                        st.rerun()
                except NoteError as exc:
                    st.error(str(exc))
            if b2.button("삭제", key=ctx.key("mdel", m.id)):
                state.delete_memo(m.id)
                ctx.persist()
                ctx.ss["an_flash"] = "메모를 삭제했습니다."
                st.rerun()


# ───────────────────────────── 보고서 ─────────────────────────────
def _report(ctx: Ctx) -> None:
    st, edit, view, res, state = ctx.st, ctx.edit, ctx.view, ctx.res, ctx.state
    st.caption(
        "기자가 취재에 활용할 분석 보고서입니다. 핵심 발언 · 확인 필요 · 숫자·통계 · 주제별 · 키워드 검색 · 기자 메모를 "
        "한 문서에 담고, 모든 발언에 원본 타임스탬프를 붙입니다. 원문 발언은 회색 블록, 도구 라벨은 [분석], "
        "기자 메모는 노란 블록으로 구분됩니다."
    )
    include_topics = st.checkbox("주제별 발언 포함", value=True, key=ctx.key("rp_topics"))
    specs = ctx.ss.get("searches", [])
    st.write(f"포함될 키워드 검색 {len(specs)}건 · 기자 메모 {len(state.memos)}건 · 확인 상태 기록 {len(state.reviews)}건")
    key = (edit.uid, edit.revision, state.revision, ctx.which, include_topics, str(specs), res.view_hash, str(res.params))
    cached = ctx.ss.get("report_cache")
    if cached is None or cached[0] != key:
        if st.button("📄 보고서 만들기", type="primary", key=ctx.key("rp_make")):
            searches = [
                A.search_keywords(view, s["queries"], anywhere=s["anywhere"], merge_gap=s["gap"],
                                  require_all=s["all"], speakers=s.get("speakers") or None)
                for s in specs
            ]
            err, docx_bytes = None, None
            try:
                model_kwargs = dict(state=state, searches=searches, include_topics=include_topics)
                md = build_report_md(edit, view, res, **model_kwargs).encode("utf-8")
                try:
                    docx_bytes = build_report_docx(edit, view, res, **model_kwargs)
                except DocumentError as exc:
                    err = str(exc)
                ctx.ss["report_cache"] = (key, md, docx_bytes, err)
                st.rerun()
            except A.AnalysisError as exc:
                st.error(f"보고서를 만들 수 없습니다: {exc}")
        else:
            st.info("옵션을 정한 뒤 [보고서 만들기]를 누르세요. (메모·확인 상태·옵션이 바뀌면 다시 만들어야 합니다.)")
        return
    _k, md, docx_bytes, err = cached
    stem = edit.source_name.rsplit(".", 1)[0] or "interview"
    stem = "".join(ch if (ch.isalnum() or ch in " ._-") else "_" for ch in stem).strip() or "interview"
    if err:
        st.error(f"Word 파일을 만들 수 없습니다: {err}")
    if docx_bytes:
        st.download_button("📄 분석 보고서 (.docx)", docx_bytes, f"{stem}_분석보고서.docx", DOCX_MIME, key=ctx.key("dl_docx"))
    st.download_button("📝 분석 보고서 (.md)", md, f"{stem}_분석보고서.md", "text/markdown", key=ctx.key("dl_md"))
    st.caption(
        "보고서에는 인터뷰 내용이 그대로 담기므로 취급에 유의하세요. "
        "분석 방법과 한계는 보고서 8장에 적혀 있습니다."
    )
