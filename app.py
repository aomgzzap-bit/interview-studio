"""Interview Studio — Streamlit UI.  실행: streamlit run app.py"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from interview_studio import analysis as analysis_mod
from interview_studio import documents
from interview_studio.analysis_ui import get_analysis, render_analysis_tab
from interview_studio.audio_utils import (
    AudioError, check_ffmpeg, cleanup_file, prepare_player_audio, save_upload,
)
from interview_studio.config import MIME_TYPES, WHISPER_MODELS, Settings, resolve_runtime
from interview_studio.docx_export import DocumentError
from interview_studio.editing import EditSession, speaker_summary
from interview_studio.logging_setup import LOG_FILE_NAME, MEMORY_HANDLER, setup_logging
from interview_studio.merge import group_turns
from interview_studio.models import format_timestamp
from interview_studio.notes import AnalysisState, build_annotations
from interview_studio.qa_ui import render_qa_tab
from interview_studio.pipeline import STAGE_LABELS, PipelineError, PipelineOptions, run_pipeline
from interview_studio.storage import StorageError, Workspace, audio_fingerprint
from interview_studio.timeline import audio_data_uri, build_timeline_html

st.set_page_config(page_title="Interview Studio", page_icon="🎙️", layout="wide")

settings = Settings.from_env()
logger = setup_logging(settings)
workspace = Workspace(settings.workspace_dir) if settings.autosave else None
AVATARS = ["🎤", "🧑‍💼", "👤", "🗣️", "🧑"]
ANALYSIS_KEYS = ("a_state", "analysis_cache", "tl_analysis_cache", "report_cache", "searches", "an_flash",
                 "notes_error", "notes_load_failed", "custom_topic_cache", "qa_cache", "qa_current", "tl_focus")
SESSION_KEYS = ("file_id", "audio_bytes", "audio_name", "fp", "edit", "player", "export_cache", "save_error",
                "flash") + ANALYSIS_KEYS


def reset_analysis() -> None:
    """분석 화면 상태 초기화(저장된 메모는 workspace 에 남아 있고 필요할 때 다시 읽는다)."""
    for key in ANALYSIS_KEYS:
        st.session_state.pop(key, None)


def esc(text: str) -> str:
    """Streamlit markdown 이 '$...$' 를 수식으로 해석하지 않게 한다."""
    return text.replace("$", "\\$")


def short_hash(*parts: object) -> str:
    return hashlib.md5("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:8]


def autosave() -> None:
    """편집본을 workspace 에 저장한다(원본 전사문 파일은 건드리지 않음). 실패해도 화면은 계속 동작."""
    edit, fp = st.session_state.get("edit"), st.session_state.get("fp")
    if workspace is None or edit is None or not fp:
        return
    try:
        workspace.save_edited(fp, edit)
        st.session_state["save_error"] = None
    except (StorageError, OSError) as exc:
        logger.warning("편집본 자동 저장 실패: %s", exc)
        st.session_state["save_error"] = str(exc)


def get_analysis_state() -> AnalysisState:
    """기자 메모·확인 상태. 처음 필요할 때 workspace 의 analysis.json 을 읽는다."""
    state = st.session_state.get("a_state")
    if state is None:
        state = AnalysisState()
        fp = st.session_state.get("fp")
        if workspace is not None and fp:
            try:
                state = workspace.load_analysis(fp)
            except StorageError as exc:
                logger.warning("분석 메모 불러오기 실패: %s", exc)
                # 손상된 파일을 빈 상태로 덮어쓰지 않도록 이번 세션에서는 저장을 멈춘다
                st.session_state["notes_load_failed"] = True
                st.session_state["notes_error"] = f"저장된 분석 메모를 불러오지 못했습니다: {exc}"
        st.session_state["a_state"] = state
    return state


def persist_analysis() -> None:
    """기자 메모·확인 상태를 저장한다(original.json / edited.json 은 건드리지 않음)."""
    state, fp = st.session_state.get("a_state"), st.session_state.get("fp")
    if workspace is None or state is None or not fp or st.session_state.get("notes_load_failed"):
        return
    try:
        workspace.save_analysis(fp, state)
        st.session_state["notes_error"] = None
    except (StorageError, OSError) as exc:
        logger.warning("분석 메모 저장 실패: %s", exc)
        st.session_state["notes_error"] = f"분석 메모를 저장하지 못했습니다: {exc}"


def on_rename(raw: str, key: str) -> None:
    edit = st.session_state.get("edit")
    if edit is not None and edit.rename_speaker(raw, st.session_state.get(key, "")):
        autosave()


def build_exports(edit: EditSession, granularity: str, gap: float, only: list[str]):
    """내보내기 파일 묶음. 편집 내용·옵션이 같으면 캐시를 재사용한다. 반환: (파일들, 오류 메시지)"""
    key = (edit.uid, edit.revision, granularity, gap, tuple(only))
    cached = st.session_state.get("export_cache")
    if cached and cached[0] == key:
        return cached[1], cached[2]
    error = None
    try:
        files = documents.build_all(edit, granularity, gap, only)
    except DocumentError as exc:  # python-docx 미설치: TXT/CSV/JSON 은 계속 제공
        error = str(exc)
        files = documents.build_all(edit, granularity, gap, only, include_docx=False)
    st.session_state["export_cache"] = (key, files, error)
    return files, error


# ───────────────────────────── 사이드바: 환경 & 설정 ─────────────────────────────
st.sidebar.title("🎙️ Interview Studio")
device, compute_type, _notes = resolve_runtime(settings.device, settings.compute_type)

st.sidebar.subheader("환경 상태")
st.sidebar.write(("✅" if check_ffmpeg() else "❌") + " ffmpeg" + ("" if check_ffmpeg() else " — `brew install ffmpeg`"))
st.sidebar.write(("✅" if settings.hf_token else "⚠️") + " HF_TOKEN" + ("" if settings.hf_token else " 미설정 (화자 분리 불가)"))
st.sidebar.caption(f"실행 장치: **{device.upper()}** · 연산: **{compute_type}**")

st.sidebar.subheader("인식 설정")
default_idx = WHISPER_MODELS.index(settings.whisper_model) if settings.whisper_model in WHISPER_MODELS else 2
model_name = st.sidebar.selectbox(
    "Whisper 모델", WHISPER_MODELS, index=default_idx,
    help="CPU 에서는 small/medium 권장. large-v3 는 정확하지만 매우 느립니다. 첫 사용 시 모델을 내려받습니다.",
)
batch_size = st.sidebar.slider("배치 크기", 1, 16, min(settings.batch_size, 16), help="메모리가 부족하면 낮추세요.")
do_align = st.sidebar.checkbox("문장별 타임스탬프 정렬", value=True)

st.sidebar.subheader("화자 분리")
do_diarize = st.sidebar.checkbox(
    "화자 분리 사용", value=bool(settings.hf_token), disabled=not settings.hf_token,
    help="HF_TOKEN 환경변수가 필요합니다." if not settings.hf_token else None,
)
speaker_mode = st.sidebar.radio("화자 수", ["자동", "직접 지정"], horizontal=True, disabled=not do_diarize)
num_speakers = None
if do_diarize and speaker_mode == "직접 지정":
    num_speakers = int(st.sidebar.number_input("화자 수", min_value=1, max_value=10, value=2))
split_by_words = st.sidebar.checkbox("문장 중간 화자 전환 분리", value=True, disabled=not do_diarize)
group_gap = st.sidebar.slider("발언 묶음 간격(초)", 0.5, 10.0, 2.0, 0.5, help="같은 화자의 문장을 한 발언으로 묶는 최대 간격")

# ───────────────────────────── 본문: 업로드 & 녹취 ─────────────────────────────
st.title("🎙️ Interview Studio")
st.caption("인터뷰 음성 → 한국어 녹취 · 타임라인 · 화자 관리 · 편집 · 문서 내보내기")

uploaded = st.file_uploader("음성 파일 업로드 (MP3 · WAV · M4A)", type=["mp3", "wav", "m4a"])

if uploaded is not None:
    if st.session_state.get("file_id") != uploaded.file_id:  # 새 파일 → 이전 작업 화면 초기화
        data = uploaded.getvalue()
        for key in SESSION_KEYS:
            st.session_state.pop(key, None)
        st.session_state.update(
            file_id=uploaded.file_id, audio_bytes=data, audio_name=uploaded.name,
            fp=audio_fingerprint(data), editor_ver=0,
        )
    fp = st.session_state["fp"]
    mime = MIME_TYPES.get(Path(uploaded.name).suffix.lower(), "audio/mpeg")
    st.audio(st.session_state["audio_bytes"], format=mime)
    st.caption(f"{uploaded.name} · {len(st.session_state['audio_bytes']) / 1_048_576:.1f} MB")

    has_saved = bool(workspace and workspace.exists(fp))
    if st.session_state.get("edit") is None and has_saved:
        info = workspace.summary(fp)
        if info:
            when = (info["saved_at"] or "")[:16].replace("T", " ")
            st.info(
                f"💾 이 음성 파일의 저장된 작업이 있습니다 — 문장 {info['segments']}개, 수정 {info['modified']}개"
                + (f" ({when} 저장)" if when else "")
            )
            if st.button("📂 저장된 작업 불러오기"):
                loaded = None
                try:
                    loaded = workspace.load(fp)
                except StorageError as exc:
                    st.error(f"❌ 저장된 작업을 불러오지 못했습니다: {exc}")
                if loaded is not None:
                    reset_analysis()
                    st.session_state.update(edit=loaded, player=None, export_cache=None, editor_ver=0)
                    st.rerun()

    run_label = "🔁 새로 녹취 (이전 저장본은 보관 폴더로 이동)" if has_saved else "▶ 녹취 시작"
    if st.button(run_label, type="primary"):
        MEMORY_HANDLER.clear()
        bar = st.progress(0.0, text="준비 중…")
        options = PipelineOptions(
            model_name=model_name, language=settings.language, device=settings.device,
            compute_type=settings.compute_type, batch_size=batch_size, align=do_align,
            diarize=do_diarize, hf_token=settings.hf_token, diarization_model=settings.diarization_model,
            num_speakers=num_speakers, split_by_words=split_by_words,
        )
        path = None
        try:
            path = save_upload(st.session_state["audio_bytes"], uploaded.name)
            result = run_pipeline(
                path, options, source_name=uploaded.name,
                progress=lambda stage, frac, msg: bar.progress(min(max(frac, 0.0), 1.0), text=msg),
            )
            bar.empty()
            edit = EditSession.from_result(result)
            reset_analysis()
            st.session_state.update(edit=edit, player=None, export_cache=None, editor_ver=0, save_error=None)
            if workspace:
                try:  # 원본 전사문과 편집본을 각각 따로 저장
                    workspace.save_original(fp, result)
                    workspace.save_edited(fp, edit)
                except (StorageError, OSError) as exc:
                    logger.warning("작업 저장 실패: %s", exc)
                    st.session_state["save_error"] = str(exc)
        except (AudioError, PipelineError) as exc:
            bar.empty()
            st.error(f"❌ {exc}")
            st.info("아래 '실행 로그'에서 자세한 원인을 확인하세요.")
        except Exception as exc:  # noqa: BLE001 - 화면이 깨지지 않도록 마지막 방어선
            bar.empty()
            logger.exception("처리되지 않은 오류")
            st.error(f"❌ 예상치 못한 오류: {exc}")
        finally:
            if path:
                cleanup_file(path)
else:
    st.info("분석할 음성 파일을 업로드하세요.")
    for key in SESSION_KEYS:  # 파일을 지우면 화면도 비운다(저장된 작업은 workspace 에 남아 있음)
        st.session_state.pop(key, None)

# ───────────────────────────── 결과 ─────────────────────────────
edit: EditSession | None = st.session_state.get("edit")
if edit is not None:
    result = edit.result
    for w in result.warnings:
        st.warning(w)
    if st.session_state.get("save_error"):
        st.warning(f"⚠️ 자동 저장에 실패했습니다. 내보내기로 직접 보관해 주세요. ({st.session_state['save_error']})")
    elif workspace is None:
        st.caption("자동 저장이 꺼져 있습니다(AUTOSAVE=0). 편집 내용은 [내보내기]로 직접 보관해 주세요.")

    # 화자 이름 지정 — 이름을 바꾸면 그 화자의 모든 발언에 일괄 적용
    if edit.speaker_ids():
        st.sidebar.subheader("화자 이름 지정")
        st.sidebar.caption("이름을 바꾸면 그 화자의 모든 발언(타임라인·대화록·내보내기)에 일괄 적용됩니다.")
        for raw in edit.speaker_ids():
            name_key = f"name::{edit.uid}::{raw}"
            st.sidebar.text_input(
                raw, value=edit.display_name(raw), key=name_key, on_change=on_rename, args=(raw, name_key)
            )

    a_state = get_analysis_state()
    named = edit.named_segments("edited")
    order = edit.speaker_order()
    changed = edit.changed_indices()

    # 화자 필터 — 선택한 화자의 발언만 표시(타임라인·대화록·편집·내보내기 옵션)
    active_filter: list[str] = []
    if edit.diarized and edit.speaker_choices():
        choices = edit.speaker_choices()
        picked = st.multiselect(
            "👥 화자 필터 — 선택한 화자의 발언만 표시", choices, default=choices,
            key=f"filter::{edit.uid}::{short_hash(*choices)}",
        )
        if picked and set(picked) != set(choices):
            active_filter = list(picked)

    def keep(item) -> bool:
        return not active_filter or item.speaker is None or item.speaker in active_filter

    view = [(i, s) for i, s in enumerate(named) if keep(s)]
    turns_all = group_turns(named, max_gap=group_gap)
    turns = [t for t in turns_all if keep(t)]

    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("길이", format_timestamp(result.duration))
    c2.metric("문장 수", len(named))
    c3.metric("화자 수", len(order) if result.diarized else "-")
    c4.metric("수정한 문장", len(changed))
    c5.metric("처리 시간", f"{sum(result.timings.values()):.0f}초")

    tab_tl, tab_talk, tab_edit, tab_spk, tab_an, tab_qa, tab_export = st.tabs(
        ["⏱️ 타임라인", "💬 대화록", "✏️ 편집", "👥 화자 관리", "🔍 분석", "🗨️ 질문하기", "📥 내보내기"]
    )

    # ── 타임라인 ──
    with tab_tl:
        st.caption(
            "타임스탬프를 누르면 그 구간부터 재생되고, 재생 중인 발언이 강조됩니다. "
            "‘단어별 시간’을 켜면 단어마다 시작 시간이 보이며 단어를 눌러도 그 지점부터 재생됩니다. "
            "점선 밑줄 단어는 편집으로 바뀌어 시간을 추정한 단어입니다."
        )
        player = st.session_state.get("player")
        if player is None:
            with st.spinner("재생용 음성을 준비하는 중…"):
                try:
                    audio_bytes, mime = prepare_player_audio(
                        st.session_state["audio_bytes"], st.session_state["audio_name"]
                    )
                    player = {"uri": audio_data_uri(audio_bytes, mime), "error": None}
                except AudioError as exc:
                    logger.warning("재생용 음성 준비 실패: %s", exc)
                    player = {"uri": None, "error": str(exc)}
            st.session_state["player"] = player
        if player["error"]:
            st.warning(f"{player['error']} (재생 없이 시간·단어 정보만 표시합니다.)")
        a1, a2 = st.columns(2)
        show_ann = a1.checkbox("분석 표시 (⭐ 핵심 발언 · ⚠ 확인 필요 · # 수치)", value=True, key=f"tl_ann::{edit.uid}")
        show_topic = a2.checkbox("🏷 주제 표시", value=False, key=f"tl_topic::{edit.uid}")
        annotations = []
        try:
            tl_result = None
            if show_ann or show_topic:
                top_n = int(st.session_state.get(f"an_top::{edit.uid}", 10))
                tl_view, tl_result = get_analysis(
                    st, edit, st.session_state, "edited", [], top_n, slot="tl_analysis_cache"
                )
            annotations = build_annotations(
                analysis_mod.build_view(edit, "edited"), tl_result, a_state,
                show_key=show_ann, show_fact=show_ann, show_number=show_ann, show_topic=show_topic, show_memo=True,
            )
        except Exception as exc:  # noqa: BLE001 - 분석 표시 실패가 타임라인을 막지 않도록
            logger.exception("타임라인 분석 표시 실패")
            st.warning(f"분석 표시를 만들지 못했습니다(타임라인은 그대로 표시합니다): {exc}")
        try:
            components.html(
                build_timeline_html([s for _, s in view], player["uri"], order, annotations, st.session_state.get("tl_focus")),
                height=620, scrolling=False,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("타임라인 표시 실패")
            st.error(f"타임라인을 표시하지 못했습니다: {exc}")

    # ── 대화록 ──
    with tab_talk:
        if not turns:
            st.info("표시할 발언이 없습니다.")
        for t in turns:
            avatar = AVATARS[order.get(t.speaker, 0) % len(AVATARS)]
            with st.chat_message(t.speaker or "전사", avatar=avatar):
                st.markdown(f"**{t.speaker or '전사'}** · `{format_timestamp(t.start)} – {format_timestamp(t.end)}`")
                st.markdown(esc(t.text))

    # ── 편집 ──
    with tab_edit:
        st.caption(
            "문장 내용과 화자를 고친 뒤 [변경 사항 저장]을 누르세요. 원본 전사문은 그대로 보존됩니다. "
            "화자 필터를 바꾸기 전에 먼저 저장하세요(저장하지 않은 수정은 사라집니다)."
        )
        flash = st.session_state.pop("flash", None)
        if flash:
            st.success(flash)
        if not view:
            st.info("표시할 문장이 없습니다.")
        else:
            table = {
                "시작": [format_timestamp(s.start, True) for _, s in view],
                "종료": [format_timestamp(s.end, True) for _, s in view],
            }
            if edit.diarized:
                table["화자"] = [s.speaker or "" for _, s in view]
            table["문장"] = [s.text for _, s in view]
            table["수정"] = ["✏️" if edit.is_modified(i) else "" for i, _ in view]
            df = pd.DataFrame(table, index=[i for i, _ in view])
            column_config = {"문장": st.column_config.TextColumn("문장", width="large", required=True)}
            if edit.diarized:
                column_config["화자"] = st.column_config.SelectboxColumn(
                    "화자", options=edit.speaker_choices(), required=True
                )
            editor_key = f"editor::{edit.uid}::{st.session_state.get('editor_ver', 0)}::{short_hash(*[i for i, _ in view])}"
            with st.form(f"edit_form::{edit.uid}"):
                edited_df = st.data_editor(
                    df, key=editor_key, hide_index=True, disabled=["시작", "종료", "수정"],
                    column_config=column_config, num_rows="fixed",
                )
                submitted = st.form_submit_button("💾 변경 사항 저장", type="primary")
            if submitted:
                changes = {}
                for idx, row in edited_df.iterrows():
                    text = "" if pd.isna(row["문장"]) else str(row["문장"])
                    speaker = None
                    if edit.diarized and not pd.isna(row["화자"]):
                        speaker = str(row["화자"])
                    changes[int(idx)] = (text, speaker)
                counts = edit.apply_edits(changes)
                if counts["text"] or counts["speaker"]:
                    autosave()
                    st.session_state["editor_ver"] = st.session_state.get("editor_ver", 0) + 1
                    parts = [f"문장 {counts['text']}개 수정"] if counts["text"] else []
                    if counts["speaker"]:
                        parts.append(f"화자 {counts['speaker']}개 재배정")
                    if counts["rejected"]:
                        parts.append(f"빈 문장 {counts['rejected']}개는 무시됨")
                    st.session_state["flash"] = "저장했습니다 — " + ", ".join(parts)
                    st.rerun()
                elif counts["rejected"]:
                    st.warning("빈 문장은 저장할 수 없어 무시했습니다.")
                else:
                    st.info("변경된 내용이 없습니다.")

        with st.expander(f"변경 내역 ({len(changed)})"):
            if not changed:
                st.caption("아직 수정한 내용이 없습니다.")
            for i in changed:
                orig, cur = edit.original[i], edit.edited[i]
                line = f"`{format_timestamp(cur.start)}`"
                if orig.speaker != cur.speaker:
                    line += f" 화자 **{edit.display_name(orig.speaker)}** → **{edit.display_name(cur.speaker)}**"
                st.markdown(line)
                if orig.text != cur.text:
                    st.caption("원본: " + esc(orig.text))
                    st.markdown("편집: " + esc(cur.text))
        with st.expander("되돌리기"):
            confirm = st.checkbox(
                "모든 문장·화자 배정 수정을 취소하고 원본으로 되돌립니다 (화자 이름은 유지)",
                key=f"reset_ok::{edit.uid}::{st.session_state.get('editor_ver', 0)}",
            )
            if st.button("원본으로 되돌리기", disabled=not (confirm and changed)):
                edit.reset_all()
                autosave()
                st.session_state["editor_ver"] = st.session_state.get("editor_ver", 0) + 1
                st.session_state["flash"] = "모든 수정을 취소하고 원본으로 되돌렸습니다."
                st.rerun()

    # ── 화자 관리 ──
    with tab_spk:
        if not edit.diarized:
            st.info("화자 분리가 수행되지 않았습니다. 사이드바에서 '화자 분리 사용'을 켜고 다시 실행하세요.")
        else:
            st.caption("이름 변경은 사이드바 ‘화자 이름 지정’에서 합니다. 바꾼 이름은 그 화자의 모든 발언에 일괄 적용됩니다.")
            rows = speaker_summary(named, gap=group_gap)
            st.dataframe(
                pd.DataFrame(
                    {
                        "화자": [r["speaker"] for r in rows],
                        "발언 횟수": [r["turns"] for r in rows],
                        "문장 수": [r["sentences"] for r in rows],
                        "발언 시간": [format_timestamp(r["seconds"]) for r in rows],
                        "점유율(%)": [round(r["share"], 1) for r in rows],
                        "글자 수(공백 제외)": [r["chars"] for r in rows],
                    }
                ),
                hide_index=True,
            )
            st.caption(
                "발언 횟수 = 같은 화자가 이어서 말한 묶음 수(사이드바 ‘발언 묶음 간격’ 기준) · "
                "발언 시간 = 문장 길이의 합(문장 사이 침묵 제외)"
            )
            st.bar_chart(
                pd.DataFrame(
                    {"발언 시간(초)": [round(r["seconds"], 1) for r in rows]}, index=[r["speaker"] for r in rows]
                )
            )
            st.markdown("**화자별 발언 모아보기**" + (" (필터 적용)" if active_filter else ""))
            by_name = {r["speaker"]: r for r in rows}
            for spk in order:
                if active_filter and spk not in active_filter:
                    continue
                r = by_name[spk]
                with st.expander(
                    f"{spk} — 발언 {r['turns']}회 · {r['sentences']}문장 · 발언 시간 {format_timestamp(r['seconds'])}",
                    expanded=True,
                ):
                    for t in (x for x in turns_all if x.speaker == spk):
                        st.markdown(f"`{format_timestamp(t.start)}` {esc(t.text)}")
            with st.expander("원래 화자 ID ↔ 현재 이름"):
                st.table(
                    pd.DataFrame(
                        {"화자 ID": edit.speaker_ids(), "현재 이름": [edit.display_name(r) for r in edit.speaker_ids()]}
                    )
                )

    # ── 분석 ──
    with tab_an:
        if st.session_state.get("notes_error"):
            st.warning(f"⚠️ {st.session_state['notes_error']}")
        elif workspace is None:
            st.caption("자동 저장이 꺼져 있습니다(AUTOSAVE=0). 메모·확인 상태는 분석 보고서로 직접 보관해 주세요.")
        try:
            render_analysis_tab(st, edit, st.session_state, a_state, persist_analysis)
        except Exception as exc:  # noqa: BLE001 - 분석 탭 오류가 다른 탭을 막지 않도록
            if type(exc).__name__ in ("RerunException", "StopException", "Rerun"):
                raise
            logger.exception("분석 탭 오류")
            st.error(f"분석 화면을 표시하지 못했습니다: {exc}")

    # ── 질문하기 ──
    with tab_qa:
        try:
            render_qa_tab(
                st, components, edit, st.session_state, st.session_state.get("player"), order,
                on_focus=st.rerun,  # 이동 위치를 '타임라인' 탭에도 바로 반영
            )
        except Exception as exc:  # noqa: BLE001 - 질문 탭 오류가 다른 탭을 막지 않도록
            if type(exc).__name__ in ("RerunException", "StopException", "Rerun"):
                raise
            logger.exception("질문하기 탭 오류")
            st.error(f"질문 화면을 표시하지 못했습니다: {exc}")

    # ── 내보내기 ──
    with tab_export:
        o1, o2 = st.columns(2)
        unit = o1.radio("문서 단위", ["발언 묶음", "문장별"], horizontal=True,
                        help="발언 묶음: 같은 화자의 연속 문장을 한 단락으로 · 문장별: 문장마다 한 단락")
        granularity = "turn" if unit == "발언 묶음" else "sentence"
        only: list[str] = []
        if active_filter:
            if o2.checkbox(f"선택한 화자({', '.join(active_filter)})의 발언만 포함", value=False):
                only = list(active_filter)
        elif edit.diarized:
            o2.caption("화자 필터를 사용하면 특정 화자의 발언만 내보낼 수 있습니다.")

        files, docx_error = build_exports(edit, granularity, group_gap, only)
        if docx_error:
            st.error(f"Word 파일을 만들 수 없습니다: {docx_error}")

        kinds = (
            ("docx", documents.DOCX_MIME, "Word (.docx)"),
            ("txt", "text/plain", "텍스트 (.txt)"),
            ("csv", "text/csv", "표 (.csv, 엑셀용)"),
            ("srt", "application/x-subrip", "자막 (.srt)"),
            ("md", "text/markdown", "마크다운 (.md)"),
        )
        col_edited, col_original = st.columns(2)
        for col, which, title in (
            (col_edited, "edited", f"✏️ 편집본 — 수정한 문장 {len(changed)}개"),
            (col_original, "original", "📄 원본 전사문 — 자동 인식 결과 그대로"),
        ):
            col.markdown(f"**{title}**")
            for ext, mime, label in kinds:
                fname = documents.file_name(edit, which, ext)
                payload = files.get(fname)
                if payload is None:
                    col.button(f"{label} — 사용 불가", disabled=True, key=f"na::{which}::{ext}")
                else:
                    col.download_button(label, payload, fname, mime, key=f"dl::{which}::{ext}")

        stem = documents.safe_stem(edit.source_name)
        st.divider()
        b1, b2 = st.columns(2)
        b1.download_button(
            "📦 전체 묶음 (ZIP: 편집본 + 원본 + 세션 JSON)", documents.zip_files(files),
            f"{stem}_녹취록_묶음.zip", "application/zip", key="dl::zip",
        )
        json_name = documents.json_file_name(edit)
        b2.download_button("🗂️ 세션 JSON (원본·편집본·화자 ID 포함)", files[json_name], json_name,
                           "application/json", key="dl::json")
        st.caption(
            "모든 문서에 타임스탬프와 화자 이름이 들어갑니다. 화자 이름은 표시용이라 원본 전사문에도 적용되며, "
            "원래 화자 ID(SPEAKER_00 등)는 세션 JSON 에 보존됩니다. "
            "CSV 의 ‘번호’는 원본·편집본에서 같은 문장이 같은 번호입니다."
        )
        if workspace is not None and st.session_state.get("fp"):
            folder = (settings.workspace_dir / st.session_state["fp"]).resolve()
            st.caption(
                f"자동 보존 위치: `{folder}` — original.json(원본 전사문, 수정되지 않음) · edited.json(편집본) · analysis.json(기자 메모·확인 상태). "
                "인터뷰 내용이 담긴 폴더이니 취급에 유의하세요."
            )

    with st.expander("단계별 소요 시간"):
        st.table(pd.DataFrame({"단계": [STAGE_LABELS.get(k, k) for k in result.timings],
                               "초": [round(v, 1) for v in result.timings.values()]}))

# ───────────────────────────── 로그 ─────────────────────────────
with st.expander("🪵 실행 로그 (오류 확인)"):
    lines = MEMORY_HANDLER.lines()
    st.code("\n".join(lines[-200:]) or "아직 로그가 없습니다.", language=None)
    log_file = settings.log_dir / LOG_FILE_NAME
    if log_file.exists():
        st.download_button("로그 파일 다운로드", log_file.read_bytes(), LOG_FILE_NAME, "text/plain")
        st.caption(f"전체 로그 위치: `{log_file.resolve()}`")
