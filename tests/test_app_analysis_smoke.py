"""분석 탭: 가짜 streamlit 으로 app.py 전체를 실행해 분석·메모·확인 상태·보고서 흐름을 확인한다.
(위젯의 실제 화면 동작은 확인하지 못한다 → README 수동 체크리스트)"""
import io
import json
import unittest
import zipfile

from docx import Document

from interview_studio.analysis_ui import marked, ui_escape

from .fixture_interview import LINES, make_interview_result
from . import test_app_smoke as _smoke

TEXTS = [l[3] for l in LINES]


def key_of(h, part):
    """app 이 쓰는 위젯 key 를 그대로 계산한다(가짜 위젯은 처음 그릴 때 값을 state 에 넣지 않는 경우가 있음)."""
    uid = h.state["edit"].uid
    if part.startswith("tl_"):
        return f"{part}{uid}"
    return f"an::{uid}::{part}"


# 클래스를 모듈 속성으로 두면 unittest 가 기존 테스트를 이 파일에서 또 실행하므로 튜플에 담아 둔다
_BASE = (_smoke.AppSmokeTest,)
del _smoke


class AnalysisAppTest(unittest.TestCase):
    # AppSmokeTest 의 환경 준비/도우미만 빌려 쓴다(상속하면 기존 테스트가 중복 실행되므로)
    UPLOAD_BYTES = _BASE[0].UPLOAD_BYTES
    setUp = _BASE[0].setUp
    _reset_logging = _BASE[0]._reset_logging
    harness = _BASE[0].harness
    read_json = _BASE[0].read_json

    def start(self):
        self.result_factory = make_interview_result
        h = self.harness()
        h.run(clicks={"▶ 녹취 시작"})
        self.assertEqual(h.msgs("error"), [])
        return h

    def file_bytes(self, name):
        return (self.workspace / self.fp / name).read_bytes()

    # ───────────── 화면 구성 ─────────────
    def test_tabs_and_default_analysis_render_without_error(self):
        h = self.start()
        self.assertIn("🔍 분석", h.tab_labels)
        self.assertEqual(h.sub_tab_labels, ["⭐ 핵심 발언", "🔎 키워드 검색", "🏷️ 주제별", "🔢 숫자·통계", "⚠️ 확인 필요", "📝 메모", "📄 분석 보고서"])
        self.assertEqual(h.msgs("error"), [])
        quotes = [t for k, t in h.texts if k == "markdown" and t.startswith("> ")]
        self.assertTrue(quotes)

    def test_key_statement_quotes_are_verbatim_in_ui(self):
        h = self.start()
        shown = [ui_escape(t) for t in TEXTS]
        quotes = [t[2:] for k, t in h.texts if k == "markdown" and t.startswith("> ")]
        for q in quotes:
            if ":orange-background[" in q:
                continue
            self.assertIn(q, shown)
        # 도구 라벨은 [분석] 캡션으로만 나온다
        captions = [t for k, t in h.texts if k == "caption" and t.startswith("[분석]")]
        self.assertTrue(captions)
        for c in captions:
            for t in TEXTS:
                self.assertNotIn(t, c)

    def test_timeline_shows_tool_chips(self):
        h = self.start()
        html = h.components[-1]
        self.assertIn("도구 분석", html)
        self.assertIn("★ 핵심 발언 #1", html)
        self.assertIn("⚠ 확인 필요", html)
        self.assertIn('id="chkAnn"', html)
        self.assertEqual(html.count('data-i="'), len(LINES))  # 발언 자체는 그대로

    def test_timeline_chips_can_be_turned_off(self):
        h = self.start()
        key = key_of(h, "tl_ann::")
        h.state[key] = False
        h.run()
        self.assertNotIn("★ 핵심", h.components[-1])
        self.assertNotIn("⚠ 확인 필요", h.components[-1])

    # ───────────── 메모 ─────────────
    def add_memo(self, h, text, idx=7, when=""):
        h.state[key_of(h, "memo_idx")] = idx
        h.state[key_of(h, "memo_text")] = text
        h.state[key_of(h, "memo_time")] = when
        return h.run(clicks={"📝 메모 추가"})

    def test_memo_is_linked_to_timeline_saved_and_isolated(self):
        h = self.start()
        orig, edited = self.file_bytes("original.json"), self.file_bytes("edited.json")
        self.add_memo(h, "업체 측에 확인 전화 <b>필요</b>", idx=7, when="0:43.5")
        self.assertEqual(h.msgs("error"), [])
        html = h.components[-1]
        self.assertIn("📝 기자 메모", html)
        self.assertIn("업체 측에 확인 전화 &lt;b&gt;필요&lt;/b&gt;", html)
        self.assertIn('data-t="43.500"', html)
        saved = self.read_json("analysis.json")["state"]["memos"]
        self.assertEqual([(m["idx"], m["time"], m["text"]) for m in saved], [(7, 43.5, "업체 측에 확인 전화 <b>필요</b>")])
        # 원본·편집본 파일과 전사문은 그대로
        self.assertEqual(self.file_bytes("original.json"), orig)
        self.assertEqual(self.file_bytes("edited.json"), edited)
        self.assertEqual(h.state["edit"].edited[7].text, LINES[7][3])

    def test_memo_by_index_uses_segment_start_and_validation_message(self):
        h = self.start()
        self.add_memo(h, "  ", idx=3)
        self.assertTrue([m for m in h.msgs("error") if "비어" in m])
        h2 = self.add_memo(h, "메모", idx=3)
        self.assertEqual(h2.msgs("error"), [])
        m = self.read_json("analysis.json")["state"]["memos"][0]
        self.assertEqual((m["idx"], m["time"]), (3, LINES[3][1]))

    def test_bad_time_input_is_reported(self):
        h = self.start()
        self.add_memo(h, "메모", idx=1, when="abc")
        self.assertTrue([m for m in h.msgs("error") if "형식" in m])
        self.assertFalse((self.workspace / self.fp / "analysis.json").exists())

    def test_memo_edit_delete(self):
        h = self.start()
        self.add_memo(h, "처음", idx=2)
        memo_id = h.state["a_state"].memos[0].id
        h.state[key_of(h, f"m::{memo_id}")] = "수정됨"
        h.run(clicks={"수정 저장"})
        self.assertEqual(h.state["a_state"].memos[0].text, "수정됨")
        self.assertEqual(self.read_json("analysis.json")["state"]["memos"][0]["text"], "수정됨")
        h.run(clicks={"삭제"})
        self.assertEqual(h.state["a_state"].memos, [])
        self.assertNotIn("📝 기자 메모", h.components[-1])
        self.assertEqual(self.read_json("analysis.json")["state"]["memos"], [])

    def test_memos_restored_after_reload_in_new_session(self):
        h = self.start()
        self.add_memo(h, "복원될 메모", idx=4)
        h2 = self.harness()
        h2.run()
        self.assertIn("📂 저장된 작업 불러오기", [b for b, _ in h2.buttons])
        h2.run(clicks={"📂 저장된 작업 불러오기"})
        self.assertEqual(h2.msgs("error"), [])
        self.assertIn("복원될 메모", h2.components[-1])

    # ───────────── 확인 필요 ─────────────
    def test_fact_check_table_has_verbatim_quotes_and_default_status(self):
        h = self.start()
        df = h.fc_calls[-1]
        self.assertTrue(len(df) >= 6)
        for text in df["원문 발언"]:
            self.assertIn(text, TEXTS)
        self.assertEqual(set(df["상태"]), {"확인 필요"})
        self.assertTrue(all(df["[분석] 확인 필요 이유"]))

    def test_review_status_saved_and_shown_on_timeline(self):
        h = self.start()

        def hook(df):
            first = df.index[0]
            df.loc[first, "상태"] = "확인 완료"
            df.loc[first, "확인 기록(기자)"] = "업체 해명 확보"
            return df

        h.run(fc_hook=hook, clicks={"💾 확인 상태 저장"})
        self.assertEqual(h.msgs("error"), [])
        reviews = self.read_json("analysis.json")["state"]["reviews"]
        self.assertEqual(len(reviews), 1)
        self.assertEqual(list(reviews.values())[0], {"status": "확인 완료", "note": "업체 해명 확보"})
        self.assertIn("✔ 확인 완료", h.components[-1])
        self.assertEqual(h.fc_calls[-1].loc[list(reviews)[0], "상태"], "확인 완료")

    def test_editing_a_flagged_sentence_resets_its_review(self):
        h = self.start()

        def hook(df):
            df["상태"] = "보류"
            return df

        h.run(fc_hook=hook, clicks={"💾 확인 상태 저장"})
        before = set(h.state["a_state"].reviews)
        self.assertTrue(before)
        # 7번 문장(의혹·전해 들은 말)을 수정 → 그 문장 항목의 id 가 바뀌어 상태가 정리된다
        h.state["edit"].set_text(7, "수정된 문장입니다 불법 의혹이 있다고 합니다")
        h.run()
        after = set(h.state["a_state"].reviews)
        self.assertEqual(len(after), len(before) - 1)
        self.assertTrue(after <= set(h.fc_calls[-1].index))
        self.assertTrue(after <= before)
        # 정리된 결과가 파일에도 반영된다
        self.assertEqual(set(self.read_json("analysis.json")["state"]["reviews"]), after)

    def test_unchanged_save_reports_no_change(self):
        h = self.start()
        h.run(clicks={"💾 확인 상태 저장"})
        self.assertIn("변경된 내용이 없습니다.", h.msgs("info"))
        self.assertFalse((self.workspace / self.fp / "analysis.json").exists())

    # ───────────── 검색 / 주제 / 숫자 ─────────────
    def test_search_shows_time_ranges_and_adds_to_report(self):
        h = self.start()
        h.state[key_of(h, "q")] = "물가"
        h.run()
        ranges = [f for f in h.frames if "시간대" in f.columns]
        self.assertEqual(len(ranges), 1)
        self.assertEqual(list(ranges[0]["시간대"]), ["00:00:00 – 00:00:12", "00:00:50 – 00:01:18"])
        self.assertEqual(list(ranges[0]["언급 수"]), [2, 3])
        h.run(clicks={"➕ 이 검색을 보고서에 포함"})
        self.assertEqual(len(h.state["searches"]), 1)
        h.run(clicks={"📄 보고서 만들기"})
        files = {n: d for _, n, d in h.downloads}
        md = files["interview_분석보고서.md"].decode("utf-8")
        self.assertIn("검색어: 물가", md.replace("\\", ""))

    def test_search_without_hits_and_empty_query(self):
        h = self.start()
        self.assertIn("검색할 키워드를 입력하세요.", h.msgs("info"))
        h.state[key_of(h, "q")] = "없는단어"
        h.run()
        self.assertIn("해당 키워드가 언급된 곳이 없습니다.", h.msgs("warning"))

    def test_numbers_table_is_verbatim(self):
        h = self.start()
        df = next(f for f in h.frames if "값(원문)" in f.columns)
        self.assertIn("5.2%", list(df["값(원문)"]))
        self.assertIn("삼십 퍼센트", list(df["값(원문)"]))
        for ctx in df["맥락(원문 문장)"]:
            self.assertIn(ctx, TEXTS)

    def test_custom_topic_saved_and_listed(self):
        h = self.start()
        h.state[key_of(h, "tname")] = "주거"
        h.state[key_of(h, "tkw")] = "월세, 전세"
        h.run(clicks={"주제 저장"})
        self.assertEqual(self.read_json("analysis.json")["state"]["custom_topics"], {"주거": ["월세", "전세"]})
        self.assertTrue([e for e in h.expanders if e.startswith("주거 — 발언 1건")])

    # ───────────── 보고서 ─────────────
    def test_report_download_docx_and_md(self):
        h = self.start()
        self.add_memo(h, "후속 취재", idx=1)
        h.run(clicks={"📄 보고서 만들기"})
        self.assertEqual(h.msgs("error"), [])
        files = {n: d for _, n, d in h.downloads}
        self.assertIn("interview_분석보고서.docx", files)
        self.assertIn("interview_분석보고서.md", files)
        doc = Document(io.BytesIO(files["interview_분석보고서.docx"]))
        text = "\n".join(p.text for p in doc.paragraphs)
        self.assertIn("[기자 메모]", text)
        self.assertIn("후속 취재", text)
        self.assertIn("#5 [00:00:23 – 00:00:31]", text)

    def test_report_is_rebuilt_only_on_demand_and_after_changes(self):
        h = self.start()
        h.run()
        self.assertNotIn("interview_분석보고서.md", {n for _, n, _ in h.downloads})
        self.assertIn("📄 보고서 만들기", [b for b, _ in h.buttons])
        h.run(clicks={"📄 보고서 만들기"})
        self.assertIn("interview_분석보고서.md", {n for _, n, _ in h.downloads})
        h.run()  # 그대로면 캐시를 쓴다
        self.assertIn("interview_분석보고서.md", {n for _, n, _ in h.downloads})
        self.add_memo(h, "새 메모", idx=2)  # 메모가 바뀌면 다시 만들어야 한다
        self.assertNotIn("interview_분석보고서.md", {n for _, n, _ in h.downloads})

    def test_original_version_analysis_does_not_use_edits(self):
        h = self.start()
        h.state["edit"].set_text(1, "수정한 문장입니다 물가 이야기")
        h.run(radios={"분석할 전사문": "원본(자동 인식 그대로)"})
        self.assertEqual(h.msgs("error"), [])
        quotes = [t for k, t in h.texts if k == "markdown" and t.startswith("> ")]
        self.assertFalse([q for q in quotes if "수정한 문장입니다" in q])
        self.assertTrue([m for m in h.msgs("info") if "원본 전사문 기준" in m])

    # ───────────── 저장 / 오류 ─────────────
    def test_corrupt_analysis_file_is_not_overwritten(self):
        h = self.start()
        path = self.workspace / self.fp / "analysis.json"
        path.write_text("{broken", encoding="utf-8")
        h2 = self.harness()
        h2.run(clicks={"📂 저장된 작업 불러오기"})
        self.assertTrue([w for w in h2.msgs("warning") if "불러오지 못했습니다" in w])
        self.add_memo(h2, "새 메모", idx=1)
        self.assertEqual(path.read_text(encoding="utf-8"), "{broken")  # 손상 파일을 덮어쓰지 않는다
        self.assertIn("새 메모", h2.components[-1])  # 화면에서는 계속 쓸 수 있다

    def test_rerunning_transcription_archives_analysis(self):
        h = self.start()
        self.add_memo(h, "옛 메모", idx=1)
        h.run(clicks={"🔁 새로 녹취 (이전 저장본은 보관 폴더로 이동)"})
        self.assertFalse((self.workspace / self.fp / "analysis.json").exists())
        self.assertEqual(len(list((self.workspace / self.fp / "archive").glob("*/analysis.json"))), 1)
        self.assertNotIn("옛 메모", h.components[-1])

    def test_autosave_off_keeps_memos_in_session_only(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {"AUTOSAVE": "0"}):
            self.result_factory = make_interview_result
            h = self.harness()
            h.run(clicks={"▶ 녹취 시작"})
            self.add_memo(h, "메모", idx=1)
        self.assertEqual(h.msgs("error"), [])
        self.assertIn("메모", h.components[-1])
        self.assertFalse(self.workspace.exists())

    def test_diarization_off_still_works(self):
        self.result_factory = lambda: make_interview_result_no_speakers()
        h = self.harness()
        h.run(clicks={"▶ 녹취 시작"})
        self.assertEqual(h.msgs("error"), [])
        self.assertTrue(h.sub_tab_labels)


def make_interview_result_no_speakers():
    r = make_interview_result()
    for s in r.segments:
        s.speaker = None
    r.speaker_turns, r.diarized = [], False
    return r


class UiEscapeTest(unittest.TestCase):
    def test_markdown_special_text_cannot_become_formatting(self):
        raw = "**굵게** [링크](http://x) :smile: $100$ <b>x</b> `코드` | # 1. -"
        esc = ui_escape(raw)
        for token in ("**", "[링", "<b>", "`", "$1"):
            self.assertNotIn(token, esc.replace("\\" + token, ""))
        from interview_studio.report import md_unescape
        self.assertEqual(md_unescape(esc), raw)

    def test_marked_keeps_text(self):
        text = "물가가 약 5.2% 올랐고"
        out = marked(text, [(6, 10)])
        self.assertIn(":orange-background[", out)
        from interview_studio.report import md_unescape
        self.assertEqual(md_unescape(out.replace(":orange-background[", "").replace("]", "")).replace("\\", ""),
                         text.replace("\\", ""))


if __name__ == "__main__":
    unittest.main()
