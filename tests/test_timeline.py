import re
import unittest

from interview_studio.editing import EditSession
from interview_studio.models import Segment, Word
from interview_studio.timeline import audio_data_uri, build_timeline_html, format_word_time

from .helpers import make_result


def rows_of(html: str) -> list[str]:
    return re.findall(r'<div class="row[^"]*" data-i="\d+"[^>]*>', html)


class TimelineHtmlTest(unittest.TestCase):
    def setUp(self):
        s = EditSession.from_result(make_result())
        s.rename_speaker("SPEAKER_00", "기자")
        s.rename_speaker("SPEAKER_01", "홍길동 교수")
        s.set_text(1, "네 만나 뵙게 되어 영광입니다")
        self.s = s
        self.segs = s.named_segments()
        self.html = build_timeline_html(self.segs, "data:audio/wav;base64,AAAA", s.speaker_order())

    def test_start_and_end_times_are_shown_for_every_utterance(self):
        for stamp in ("00:00:00 – 00:00:03", "00:00:03 – 00:00:06", "00:00:06 – 00:00:08", "00:00:20 – 00:00:22"):
            self.assertIn(stamp, self.html)
        self.assertEqual(len(rows_of(self.html)), 4)
        self.assertEqual(self.html.count('class="ts"'), 4)

    def test_rows_carry_precise_times_for_playback(self):
        self.assertIn('data-s="3.500" data-e="6.000"', self.html)

    def test_speaker_badge_only_on_run_start(self):
        self.assertEqual(self.html.count('class="badge"'), 3)       # 기자, 교수(2문장 묶음 1회), 기자
        self.assertEqual(self.html.count('>홍길동 교수</span>'), 1)

    def test_speaker_colors_follow_order(self):
        self.assertEqual(len(re.findall(r'class="row sp0', self.html)), 2)
        self.assertEqual(len(re.findall(r'class="row sp1', self.html)), 2)

    def test_word_spans_with_times_and_estimated_marker(self):
        self.assertIn('data-s="0.000" data-e="1.200"', self.html)
        self.assertIn('<span class="wt">0:00.00</span>', self.html)
        # 편집으로 바뀌거나 추가된 단어(만나·뵙게·되어·영광입니다)는 추정(est) 표시, 그대로인 '네'는 아님
        self.assertEqual(len(re.findall(r'class="w est"', self.html)), 4)
        # 측정된 시간을 가진 단어: 1번째 문장 2개 + 편집된 문장의 '네' 1개 + 3번째 문장 3개
        self.assertEqual(len(re.findall(r'class="w"', self.html)), 6)
        # 단어 정보가 없는 문장은 일반 텍스트
        self.assertIn('<span class="plain">AI 입니다</span>', self.html)

    def test_text_is_escaped(self):
        segs = [Segment(0, 2, '<img src=x onerror=alert(1)> & "q"', '<b>화자</b>',
                        [Word('<img', 0, 1), Word('src=x>', 1, 2)])]
        out = build_timeline_html(segs, None)
        self.assertNotIn("<img", out)
        self.assertNotIn("<b>화자", out)
        self.assertIn("&lt;b&gt;화자&lt;/b&gt;", out)
        self.assertIn("&lt;img", out)

    def test_audio_src_cannot_break_out_of_script(self):
        for evil in ('x"; </script><script>alert(1)//', "<!-- <script>", "a&b>c"):
            out = build_timeline_html(self.segs, evil)
            self.assertEqual(out.count("</script>"), 1)
            self.assertEqual(out.count("<script>"), 1)
            line = [l for l in out.splitlines() if "var AUDIO_SRC" in l][0]
            literal = line.split("=", 1)[1]
            self.assertNotIn("<", literal)   # 어떤 입력도 '<' 를 그대로 싣지 않는다
            self.assertNotIn(">", literal)
            self.assertNotIn("&", literal)
        # 정상적인 data URI 는 그대로 복원 가능해야 한다
        ok = build_timeline_html(self.segs, "data:audio/mpeg;base64,AA+/==")
        self.assertIn('"data:audio/mpeg;base64,AA+/=="', ok)

    def test_placeholder_like_text_is_not_substituted(self):
        segs = [Segment(0, 2, "__AUDIO_SRC__ 와 __ROWS__ 라는 말", "A", [])]
        out = build_timeline_html(segs, "data:audio/wav;base64,QQ==")
        self.assertIn("__AUDIO_SRC__ 와 __ROWS__ 라는 말", out)
        self.assertEqual(out.count("data:audio/wav;base64,QQ=="), 1)

    def test_rows_are_sorted_by_start_time(self):
        segs = [Segment(5, 6, "나중", "A"), Segment(1, 2, "먼저", "A")]
        out = build_timeline_html(segs, None)
        self.assertLess(out.index("먼저"), out.index("나중"))

    def test_no_audio_and_empty(self):
        out = build_timeline_html(self.segs, None)
        self.assertIn("음성 파일이 없어 재생할 수 없습니다", out)
        self.assertNotIn('<audio id="au"', out)
        empty = build_timeline_html([], "data:audio/wav;base64,AAAA")
        self.assertIn("표시할 발언이 없습니다", empty)
        self.assertEqual(rows_of(empty), [])

    def test_html_has_interaction_script(self):
        for needle in ("playFrom", "findRow", "timeupdate", "classList.add('active')", "showwords"):
            self.assertIn(needle, self.html)

    def test_helpers(self):
        self.assertEqual(format_word_time(3.1), "0:03.10")
        self.assertEqual(format_word_time(75.256), "1:15.26")
        self.assertEqual(format_word_time(-1), "0:00.00")
        self.assertEqual(audio_data_uri(b"\x00\x01", "audio/mpeg"), "data:audio/mpeg;base64,AAE=")


if __name__ == "__main__":
    unittest.main()
