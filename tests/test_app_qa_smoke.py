"""질문하기 탭: 가짜 streamlit 으로 app.py 전체를 실행해 질문 → 근거 → 타임라인 이동 흐름을 확인한다.
(위젯의 실제 화면 동작은 확인하지 못한다 → README 수동 체크리스트)"""
import unittest

from interview_studio.analysis_ui import ui_escape

from .fixture_interview import LINES, make_interview_result
from . import test_app_smoke as _smoke

_BASE = (_smoke.AppSmokeTest,)
del _smoke

TEXTS = [l[3] for l in LINES]


def qkey(h, part):
    return f"qa::{h.state['edit'].uid}::{part}"


class QAAppTest(unittest.TestCase):
    UPLOAD_BYTES = _BASE[0].UPLOAD_BYTES
    setUp = _BASE[0].setUp
    _reset_logging = _BASE[0]._reset_logging
    harness = _BASE[0].harness

    def start(self):
        self.result_factory = make_interview_result
        h = self.harness()
        h.run(clicks={"▶ 녹취 시작"})
        self.assertEqual(h.msgs("error"), [])
        return h

    def ask(self, h, question, **kw):
        h.state[qkey(h, "q")] = question
        return h.run(clicks={"🔎 질문하기"}, **kw)

    def test_tab_exists_and_empty_state_shows_examples(self):
        h = self.start()
        self.assertIn("🗨️ 질문하기", h.tab_labels)
        self.assertTrue(any("예:" in t for t in h.msgs("caption")))

    def test_answer_shows_verbatim_value_and_timestamp(self):
        h = self.start()
        self.ask(h, "물가가 몇 퍼센트 올랐다고 했지?")
        self.assertEqual(h.msgs("error"), [])
        md = h.msgs("markdown")
        self.assertTrue(any("**5.2%**" in t and "확인: 녹취록 00:00:07" in t for t in md), md)
        self.assertTrue(any(ui_escape(TEXTS[1]) in t for t in md) or any("올랐고" in t for t in md))
        self.assertIn("⏱ 타임라인에서 보기", [b for b, _ in h.buttons])

    def test_no_evidence_says_not_found_and_shows_no_values(self):
        h = self.start()
        self.ask(h, "화성 탐사 예산은 얼마?")
        md = h.msgs("markdown")
        self.assertTrue(any("녹취록에서 근거를 찾지 못했습니다" in t for t in md))
        self.assertFalse(any(t.startswith("**발언에서 찾은 값**") for t in md))
        self.assertNotIn("⏱ 타임라인에서 보기", [b for b, _ in h.buttons])

    def test_timeline_button_sets_focus_and_passes_it_to_timeline_html(self):
        h = self.start()
        self.ask(h, "물가가 몇 퍼센트 올랐다고 했지?")
        btn = next(b for b, _ in h.buttons if b == "⏱ 타임라인에서 보기")
        h.run(clicks={btn})
        focus = h.state.get("tl_focus")
        self.assertIsNotNone(focus)
        self.assertEqual(focus[0], 5.0)  # 문장 시작
        self.assertTrue(any("var FOCUS = [5.0," in c for c in h.components), "타임라인 HTML 에 포커스가 전달돼야 합니다")
        self.assertEqual(h.msgs("error"), [])

    def test_new_question_clears_focus(self):
        h = self.start()
        self.ask(h, "물가가 몇 퍼센트 올랐다고 했지?")
        h.run(clicks={"⏱ 타임라인에서 보기"})
        self.assertIsNotNone(h.state.get("tl_focus"))
        self.ask(h, "정부가 예산을 어떻게 한다고 했어?")
        self.assertIsNone(h.state.get("tl_focus"))

    def test_empty_question_warns(self):
        h = self.start()
        self.ask(h, "   ")
        self.assertTrue(h.msgs("warning"))

    def test_original_radio_searches_original_text(self):
        h = self.start()
        h.state["edit"].set_text(1, "물가가 지난해보다 약 6.0% 올랐고 서민 부담이 가장 큰 문제입니다.")
        self.ask(h, "물가가 몇 퍼센트 올랐다고 했지?")
        self.assertTrue(any("**6.0%**" in t for t in h.msgs("markdown")))
        h.state[qkey(h, "which")] = "원본"
        h.run(radios={"검색 대상 전사문": "원본"})
        self.assertTrue(any("**5.2%**" in t for t in h.msgs("markdown")))

    def test_qa_does_not_modify_transcript(self):
        h = self.start()
        before = [(s.start, s.end, s.text, s.speaker) for s in h.state["edit"].named_segments("edited")]
        self.ask(h, "정부가 예산을 어떻게 한다고 했어?")
        h.run(clicks={"⏱ 타임라인에서 보기"})
        after = [(s.start, s.end, s.text, s.speaker) for s in h.state["edit"].named_segments("edited")]
        self.assertEqual(before, after)
        self.assertFalse(h.state["edit"].is_modified(1))


if __name__ == "__main__":
    unittest.main()
