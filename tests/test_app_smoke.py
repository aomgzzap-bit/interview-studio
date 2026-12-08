"""streamlit 을 가짜 모듈로 바꿔 app.py 를 처음부터 끝까지 실제로 실행해 본다.

이 테스트가 확인하는 것: app.py '우리 코드'의 이름 오타·인자 불일치·상태 흐름·파일 저장/복원.
확인하지 못하는 것: Streamlit 위젯의 실제 화면 동작(→ README 의 수동 테스트 체크리스트로 확인).
"""
import json
import os
import runpy
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import pandas as pd

from interview_studio import logging_setup
from interview_studio.editing import EditSession
from interview_studio.pipeline import PipelineError
from interview_studio.storage import audio_fingerprint

from .helpers import make_result
from .test_player_audio import wav_bytes

APP = str(Path(__file__).resolve().parents[1] / "app.py")
CURRENT = None  # 현재 실행 중인 Harness


class Rerun(Exception):
    pass


class FakeUpload:
    def __init__(self, name, data, file_id="file-1"):
        self.name, self.file_id, self._data = name, file_id, data

    def getvalue(self):
        return self._data


class SessionState(dict):
    pass


class W:
    """위젯을 흉내 내는 객체. st, st.sidebar, 컬럼, 탭, 컨테이너 모두 이것을 쓴다."""

    def __init__(self, h):
        self.h = h

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __getattr__(self, name):  # markdown, caption, info, error ... 기록만 한다
        if name.startswith("__"):
            raise AttributeError(name)

        def record(*args, **kwargs):
            self.h.texts.append((name, str(args[0]) if args else ""))
            return None

        return record

    # --- 구조 ---
    def columns(self, spec):
        n = spec if isinstance(spec, int) else len(spec)
        return [W(self.h) for _ in range(n)]

    def tabs(self, labels):
        if not self.h.tab_labels:      # 한 번 실행에서 처음 만든 탭 = 메인 탭
            self.h.tab_labels = list(labels)
        else:                          # 이후 = 분석 탭 안의 하위 탭
            self.h.sub_tab_labels = list(labels)
        return [W(self.h) for _ in labels]

    def container(self, border=False, **kw):
        return W(self.h)

    def dataframe(self, df, *a, **kw):
        self.h.frames.append(df)
        self.h.texts.append(("dataframe", str(df)[:200]))

    def expander(self, label, expanded=False):
        self.h.expanders.append(label)
        return W(self.h)

    def form(self, key):
        return W(self.h)

    def spinner(self, text=""):
        return W(self.h)

    def chat_message(self, name, avatar=None):
        return W(self.h)

    def progress(self, value=0.0, text=None):
        return W(self.h)

    def rerun(self):
        raise Rerun()

    # --- 입력 위젯 ---
    def checkbox(self, label, value=False, key=None, **kw):
        if any(s in label for s in self.h.checks):
            return True
        if key is not None and key in self.h.state:
            return self.h.state[key]
        return value

    def selectbox(self, label, options, index=0, key=None, **kw):
        if key is not None and key in self.h.state:
            return self.h.state[key]
        return list(options)[index]

    def slider(self, label, min_value=None, max_value=None, value=None, step=None, **kw):
        return value

    def radio(self, label, options, index=0, **kw):
        return self.h.radios.get(label, list(options)[index])

    def number_input(self, label, min_value=None, max_value=None, value=None, key=None, **kw):
        if key is not None and key in self.h.state:
            return self.h.state[key]
        return value

    def text_area(self, label, value="", key=None, **kw):
        if key is not None:
            if key not in self.h.state:
                self.h.state[key] = value
            return self.h.state[key]
        return value

    def text_input(self, label, value="", key=None, on_change=None, args=None, **kw):
        state = self.h.state
        if key is not None:
            if key not in state:
                state[key] = value
            if on_change:
                self.h.callbacks[key] = (on_change, args or ())
            return state[key]
        return value

    def multiselect(self, label, options, default=None, key=None, **kw):
        self.h.multiselects.append((label, list(options)))
        if key is not None and key in self.h.state:
            return list(self.h.state[key])
        if self.h.filter_pick is not None and "화자 필터" in label:   # 분석 탭의 다른 multiselect 에는 적용하지 않는다
            return list(self.h.filter_pick)
        return list(default or [])

    def file_uploader(self, label, type=None, **kw):
        return self.h.upload

    def button(self, label, type=None, disabled=False, key=None, **kw):
        self.h.buttons.append((label, bool(disabled)))
        return (label in self.h.clicks) and not disabled

    def form_submit_button(self, label, type=None, **kw):
        return label in self.h.clicks

    def download_button(self, label, data, file_name=None, mime=None, key=None, **kw):
        self.h.downloads.append((label, file_name, data))
        return False

    def data_editor(self, df, key=None, hide_index=None, disabled=None, column_config=None, num_rows=None, **kw):
        if key is not None and "fc_editor" in str(key):   # 사실 확인 표는 편집 표와 분리해서 기록
            self.h.fc_calls.append(df.copy())
            out = df.copy()
            if self.h.fc_hook:
                out = self.h.fc_hook(out)
            return out
        self.h.editor_calls.append({"df": df.copy(), "column_config": column_config, "disabled": disabled})
        edited = df.copy()
        if self.h.editor_hook:
            edited = self.h.editor_hook(edited)
        return edited


class ColumnConfig:
    def TextColumn(self, *a, **k):
        return {"type": "text", "args": a, "kwargs": k}

    def SelectboxColumn(self, *a, **k):
        return {"type": "select", "args": a, "kwargs": k}


def _module_getattr(name):
    h = CURRENT
    if name == "session_state":
        return h.state
    if name == "sidebar":
        return h.sidebar
    if name == "column_config":
        return ColumnConfig()
    return getattr(h.st, name)


def install_fake_streamlit():
    st_mod = types.ModuleType("streamlit")
    st_mod.__getattr__ = _module_getattr
    comp = types.ModuleType("streamlit.components")
    v1 = types.ModuleType("streamlit.components.v1")
    v1.html = lambda html, width=None, height=None, scrolling=False: CURRENT.components.append(html)
    comp.v1 = v1
    st_mod.components = comp
    return {"streamlit": st_mod, "streamlit.components": comp, "streamlit.components.v1": v1}


class Harness:
    def __init__(self, upload, env):
        self.upload = upload
        self.env = env
        self.state = SessionState()
        self.st = W(self)
        self.sidebar = W(self)
        self.callbacks = {}
        self.filter_pick = None
        self.reset_outputs()

    def reset_outputs(self):
        self.texts, self.buttons, self.downloads, self.components = [], [], [], []
        self.editor_calls, self.expanders, self.multiselects = [], [], []
        self.frames, self.fc_calls, self.fc_hook = [], [], None
        self.tab_labels, self.sub_tab_labels = [], []
        self.clicks, self.checks, self.radios, self.editor_hook = set(), set(), {}, None

    def msgs(self, kind):
        return [t for k, t in self.texts if k == kind]

    def run(self, clicks=(), checks=(), radios=None, editor_hook=None, filter_pick="keep", fc_hook=None):
        global CURRENT
        if filter_pick != "keep":
            self.filter_pick = filter_pick
        self.reset_outputs()
        self.clicks, self.checks, self.radios, self.editor_hook = set(clicks), set(checks), radios or {}, editor_hook
        self.fc_hook = fc_hook
        CURRENT = self
        for _ in range(6):
            self.texts, self.buttons, self.downloads, self.components = [], [], [], []
            self.editor_calls, self.expanders, self.multiselects = [], [], []
            self.frames, self.fc_calls, self.tab_labels, self.sub_tab_labels = [], [], [], []
            try:
                runpy.run_path(APP, run_name="__main__")
                return self
            except Rerun:
                self.clicks, self.editor_hook, self.fc_hook = set(), None, None  # 버튼 클릭·표 편집은 한 번만 반영
        raise AssertionError("재실행이 끝나지 않습니다")

    def type_in(self, key, text):
        """사이드바 텍스트 입력: 값을 바꾸고 on_change 콜백을 실행한 뒤 스크립트를 다시 돌린다."""
        self.state[key] = text
        cb, args = self.callbacks[key]
        cb(*args)
        return self.run()

    def name_key(self, raw):
        return next(k for k in self.callbacks if k.endswith(f"::{raw}"))


class AppSmokeTest(unittest.TestCase):
    UPLOAD_BYTES = wav_bytes(0.5)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.workspace = self.tmp / "ws"
        self.fp = audio_fingerprint(self.UPLOAD_BYTES)

        patches = [
            mock.patch.dict(sys.modules, install_fake_streamlit()),
            mock.patch.dict(os.environ, {
                "WORKSPACE_DIR": str(self.workspace), "LOG_DIR": str(self.tmp / "logs"),
                "AUTOSAVE": "1", "HF_TOKEN": "",
            }),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self._reset_logging()
        self.addCleanup(self._reset_logging)
        self.addCleanup(lambda: globals().__setitem__("CURRENT", None))

        self.pipeline_calls = []
        self.result_factory = make_result

        def fake_run(path, options, progress=None, source_name=None):
            self.pipeline_calls.append((str(path), options, source_name))
            assert Path(path).exists(), "업로드가 임시 파일로 저장되어 있어야 합니다"
            if progress:
                progress("asr", 0.5, "진행 중")
            r = self.result_factory()
            r.source_name = source_name or r.source_name
            return r

        patch = mock.patch("interview_studio.pipeline.run_pipeline", fake_run)
        patch.start()
        self.addCleanup(patch.stop)

    def _reset_logging(self):
        lg = logging_setup.logging.getLogger(logging_setup.LOGGER_NAME)
        for h in list(lg.handlers):
            h.close()
            lg.removeHandler(h)
        logging_setup._configured = False

    def harness(self, upload=True):
        up = FakeUpload("interview.wav", self.UPLOAD_BYTES) if upload else None  # 내용(WAV)과 이름이 일치해야 함
        return Harness(up, {})

    def started(self, **kw):
        h = self.harness()
        h.run(clicks={"▶ 녹취 시작"}, **kw)
        return h

    def read_json(self, name):
        return json.loads((self.workspace / self.fp / name).read_text(encoding="utf-8"))

    # ───────────── 기본 흐름 ─────────────
    def test_no_upload_shows_prompt_only(self):
        h = self.harness(upload=False).run()
        self.assertIn("분석할 음성 파일을 업로드하세요.", h.msgs("info"))
        self.assertEqual(h.msgs("error"), [])
        self.assertEqual(h.tab_labels, [])

    def test_transcription_run_builds_all_tabs_and_saves_original_and_edited_separately(self):
        h = self.started()
        self.assertEqual(h.msgs("error"), [])
        self.assertEqual(len(self.pipeline_calls), 1)
        self.assertEqual(self.pipeline_calls[0][2], "interview.wav")
        self.assertEqual(h.tab_labels, ["⏱️ 타임라인", "💬 대화록", "✏️ 편집", "👥 화자 관리", "🔍 분석", "🗨️ 질문하기", "📥 내보내기"])
        self.assertIsInstance(h.state["edit"], EditSession)
        # 원본/편집본이 따로 저장된다
        self.assertTrue((self.workspace / self.fp / "original.json").is_file())
        self.assertTrue((self.workspace / self.fp / "edited.json").is_file())
        # 타임라인: 4개 발언, 음성 포함, 화자 기본 이름
        html = h.components[-1]
        self.assertEqual(html.count('data-i="'), 4)
        self.assertIn('<span class="wx">안녕하세요</span>', html)   # 단어마다 별도 span 으로 렌더링됨
        self.assertIn('<span class="wx">반갑습니다</span>', html)
        self.assertIn("data:audio/wav;base64,", html)
        self.assertIn("화자 1", html)
        # 편집 표: 시작/종료/화자/문장/수정
        df = h.editor_calls[-1]["df"]
        self.assertEqual(list(df.columns), ["시작", "종료", "화자", "문장", "수정"])
        self.assertEqual(list(df.index), [0, 1, 2, 3])

    def test_export_buttons_for_edited_and_original_plus_zip_and_json(self):
        h = self.started()
        names = {name for _, name, _ in h.downloads}
        # 기존 앱의 txt/md/srt/csv 에 이번에 추가된 docx 까지, 편집본·원본 모두 제공
        for which in ("편집본", "원본"):
            for ext in ("docx", "txt", "csv", "srt", "md"):
                self.assertIn(f"interview_{which}.{ext}", names)
        self.assertIn("interview_녹취록_묶음.zip", names)
        self.assertIn("interview_세션.json", names)
        files = {name: data for _, name, data in h.downloads}
        self.assertTrue(files["interview_편집본.docx"].startswith(b"PK"))
        bundle = zipfile.ZipFile(__import__("io").BytesIO(files["interview_녹취록_묶음.zip"]))
        self.assertEqual(len(bundle.namelist()), 11)
        self.assertIn("[00:00:00 → 00:00:03] 화자 1: 안녕하세요 반갑습니다", files["interview_편집본.txt"].decode("utf-8"))

    # ───────────── 화자 관리 ─────────────
    def test_rename_in_sidebar_applies_everywhere_and_persists_without_touching_original(self):
        h = self.started()
        original_bytes = (self.workspace / self.fp / "original.json").read_bytes()
        h.type_in(h.name_key("SPEAKER_01"), "홍길동 교수")
        self.assertEqual(h.msgs("error"), [])
        self.assertEqual(h.components[-1].count("홍길동 교수</span>"), 1)  # 연속 2문장 → 배지는 묶음당 1번
        files = {name: data for _, name, data in h.downloads}
        for version in ("편집본", "원본"):
            self.assertIn("홍길동 교수: 네", files[f"interview_{version}.txt"].decode("utf-8"))
        saved = self.read_json("edited.json")["session"]["speaker_names"]
        self.assertEqual(saved["SPEAKER_01"], "홍길동 교수")
        self.assertEqual((self.workspace / self.fp / "original.json").read_bytes(), original_bytes)
        # 화자 관리 탭의 집계 표
        stats = [c for c in h.texts if c[0] == "dataframe"]
        self.assertTrue(stats)

    def test_speaker_filter_limits_timeline_talk_and_export(self):
        h = self.started()
        h.type_in(h.name_key("SPEAKER_01"), "교수")
        h.run(filter_pick=["교수"], radios={"문서 단위": "문장별"})
        self.assertEqual(h.components[-1].count('data-i="'), 2)
        self.assertNotIn('<span class="wx">안녕하세요</span>', h.components[-1])  # 다른 화자의 발언은 빠진다
        # 필터 중에는 '선택한 화자만 포함' 옵션이 노출되고, 켜면 파일이 줄어든다
        h.run(filter_pick=["교수"], radios={"문서 단위": "문장별"}, checks={"의 발언만 포함"})
        files = {name: data for _, name, data in h.downloads}
        txt = files["interview_편집본.txt"].decode("utf-8")
        self.assertNotIn("화자 1:", txt)
        self.assertEqual(len([l for l in txt.splitlines() if l.startswith("[")]), 2)
        csv_rows = files["interview_편집본.csv"].decode("utf-8-sig").strip().splitlines()
        self.assertEqual(len(csv_rows), 3)  # 헤더 + 2

    def test_filter_choices_update_after_rename_without_error(self):
        h = self.started()
        h.type_in(h.name_key("SPEAKER_00"), "기자")
        self.assertEqual(h.msgs("error"), [])
        self.assertEqual(h.multiselects[-1][1], ["기자", "화자 2"])

    # ───────────── 편집 ─────────────
    def edit_rows(self, h):
        def hook(df):
            df.loc[1, "문장"] = "네 만나 뵙게 되어 영광입니다"
            df.loc[0, "화자"] = "화자 2"
            return df
        return h.run(clicks={"💾 변경 사항 저장"}, editor_hook=hook)

    def test_table_edit_is_saved_and_original_is_preserved(self):
        h = self.started()
        original_bytes = (self.workspace / self.fp / "original.json").read_bytes()
        self.edit_rows(h)
        edit = h.state["edit"]
        self.assertEqual(edit.changed_indices(), [0, 1])
        self.assertEqual(edit.edited[1].text, "네 만나 뵙게 되어 영광입니다")
        self.assertEqual(edit.edited[0].speaker, "SPEAKER_01")
        self.assertEqual(edit.original[1].text, "네 만나서 반갑습니다")
        self.assertTrue(any("저장했습니다" in m for m in h.msgs("success")), h.texts)
        # 디스크: 편집본은 갱신, 원본은 그대로
        self.assertEqual(self.read_json("edited.json")["session"]["edited"][1]["text"], "네 만나 뵙게 되어 영광입니다")
        self.assertEqual((self.workspace / self.fp / "original.json").read_bytes(), original_bytes)
        # 내보내기: 편집본에만 반영
        files = {name: data for _, name, data in h.downloads}
        self.assertIn("영광입니다", files["interview_편집본.txt"].decode("utf-8"))
        self.assertNotIn("영광입니다", files["interview_원본.txt"].decode("utf-8"))
        # 표시: 수정 표시와 변경 내역
        self.assertIn("변경 내역 (2)", h.expanders)
        self.assertEqual(h.editor_calls[-1]["df"].loc[1, "수정"], "✏️")
        # 타임라인에는 편집된 문장이 반영되고 추정 단어가 표시됨
        self.assertIn("영광입니다", h.components[-1])
        self.assertIn('class="w est"', h.components[-1])

    def test_blank_sentence_is_rejected(self):
        h = self.started()

        def hook(df):
            df.loc[2, "문장"] = "   "
            return df

        h.run(clicks={"💾 변경 사항 저장"}, editor_hook=hook)
        self.assertEqual(h.state["edit"].changed_indices(), [])
        self.assertTrue(any("빈 문장" in m for m in h.msgs("warning")))

    def test_no_changes_message(self):
        h = self.started()
        h.run(clicks={"💾 변경 사항 저장"})
        self.assertIn("변경된 내용이 없습니다.", h.msgs("info"))

    def test_reset_requires_confirmation_then_restores_original(self):
        h = self.started()
        self.edit_rows(h)
        h.run(clicks={"원본으로 되돌리기"})  # 확인 체크 없이는 비활성
        self.assertEqual(len(h.state["edit"].changed_indices()), 2)
        self.assertIn(("원본으로 되돌리기", True), h.buttons)
        h.run(clicks={"원본으로 되돌리기"}, checks={"원본으로 되돌립니다"})
        self.assertEqual(h.state["edit"].changed_indices(), [])
        self.assertEqual(self.read_json("edited.json")["session"]["edited"][1]["text"], "네 만나서 반갑습니다")

    # ───────────── 저장본 복원 ─────────────
    def test_saved_work_can_be_restored_in_a_new_session(self):
        h = self.started()
        h.type_in(h.name_key("SPEAKER_00"), "김기자")
        self.edit_rows(h)

        fresh = self.harness()          # 새 브라우저 세션(상태 없음), 같은 음성 파일
        fresh.run()
        self.assertTrue(any("저장된 작업이 있습니다" in m and "수정 2개" in m for m in fresh.msgs("info")), fresh.texts)
        self.assertIn(("📂 저장된 작업 불러오기", False), fresh.buttons)
        self.assertTrue(any(label.startswith("🔁 새로 녹취") for label, _ in fresh.buttons))
        self.assertEqual(fresh.components, [])           # 아직 불러오기 전
        fresh.run(clicks={"📂 저장된 작업 불러오기"})
        edit = fresh.state["edit"]
        self.assertEqual(edit.changed_indices(), [0, 1])
        self.assertEqual(edit.display_name("SPEAKER_00"), "김기자")
        self.assertIn("김기자", fresh.components[-1])
        self.assertEqual(len(self.pipeline_calls), 1)     # 다시 녹취하지 않았다

    def test_rerun_transcription_archives_previous_work(self):
        h = self.started()
        self.edit_rows(h)
        fresh = self.harness()
        fresh.run(clicks={"🔁 새로 녹취 (이전 저장본은 보관 폴더로 이동)"})
        self.assertEqual(len(self.pipeline_calls), 2)
        archived = list((self.workspace / self.fp / "archive").glob("*/edited.json"))
        self.assertEqual(len(archived), 1)
        self.assertIn("영광입니다", archived[0].read_text(encoding="utf-8"))
        self.assertEqual(fresh.state["edit"].changed_indices(), [])

    def test_corrupt_saved_work_shows_error_not_crash(self):
        self.started()
        (self.workspace / self.fp / "original.json").write_text("{broken", encoding="utf-8")
        fresh = self.harness()
        fresh.run()
        self.assertEqual(fresh.msgs("error"), [])                      # 요약을 못 읽으면 안내만 생략
        self.assertFalse(any("저장된 작업이 있습니다" in m for m in fresh.msgs("info")))

    # ───────────── 예외 경로 ─────────────
    def test_not_diarized_hides_speaker_features(self):
        self.result_factory = lambda: make_result(diarized=False)
        h = self.started()
        self.assertEqual(h.msgs("error"), [])
        self.assertEqual(h.multiselects, [])
        self.assertEqual(list(h.editor_calls[-1]["df"].columns), ["시작", "종료", "문장", "수정"])
        self.assertTrue(any("화자 분리가 수행되지 않았습니다" in m for m in h.msgs("info")))
        self.assertNotIn("class=\"badge\"", h.components[-1])
        files = {name: data for _, name, data in h.downloads}
        self.assertIn("interview_원본.docx", files)

    def test_pipeline_error_is_reported(self):
        def boom(path, options, progress=None, source_name=None):
            raise PipelineError("asr", "모델 로딩 실패")

        with mock.patch("interview_studio.pipeline.run_pipeline", boom):
            h = self.harness()
            h.run(clicks={"▶ 녹취 시작"})
        self.assertTrue(any("모델 로딩 실패" in m for m in h.msgs("error")))
        self.assertIsNone(h.state.get("edit"))
        self.assertFalse((self.workspace / self.fp).exists())

    def test_autosave_off_writes_nothing(self):
        with mock.patch.dict(os.environ, {"AUTOSAVE": "0"}):
            h = self.started()
            self.assertEqual(h.msgs("error"), [])
            self.assertFalse(self.workspace.exists())
            self.assertTrue(any("자동 저장이 꺼져 있습니다" in m for m in h.msgs("caption")))
            self.assertTrue(h.components)

    def test_unwritable_workspace_warns_but_keeps_working(self):
        blocked = self.tmp / "blocked"
        blocked.write_text("파일이라서 폴더를 만들 수 없음", encoding="utf-8")
        with mock.patch.dict(os.environ, {"WORKSPACE_DIR": str(blocked / "ws")}):
            h = self.started()
        self.assertEqual(h.msgs("error"), [])
        self.assertTrue(any("자동 저장에 실패" in m for m in h.msgs("warning")))
        self.assertTrue(h.components)  # 화면은 그대로 동작

    def test_missing_python_docx_still_offers_txt_csv(self):
        from interview_studio.docx_export import DocumentError

        with mock.patch("interview_studio.documents.build_docx", side_effect=DocumentError("python-docx 가 설치되어 있지 않습니다.")):
            h = self.started()
        self.assertTrue(any("Word 파일을 만들 수 없습니다" in m for m in h.msgs("error")))
        names = {name for _, name, _ in h.downloads}
        self.assertIn("interview_편집본.txt", names)
        self.assertNotIn("interview_편집본.docx", names)
        self.assertIn(("Word (.docx) — 사용 불가", True), h.buttons)

    def test_player_failure_still_shows_timeline_without_audio(self):
        from interview_studio.audio_utils import AudioError

        with mock.patch("interview_studio.audio_utils.prepare_player_audio", side_effect=AudioError("너무 깁니다")):
            h = self.started()
        self.assertTrue(any("너무 깁니다" in m for m in h.msgs("warning")))
        self.assertIn("음성 파일이 없어 재생할 수 없습니다", h.components[-1])
        self.assertEqual(h.components[-1].count('data-i="'), 4)

    def test_clearing_the_upload_resets_the_view(self):
        h = self.started()
        h.upload = None
        h.run()
        self.assertNotIn("edit", h.state)
        self.assertEqual(h.components, [])


if __name__ == "__main__":
    unittest.main()
