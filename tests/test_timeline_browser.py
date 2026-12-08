"""실제 브라우저(Chrome, headless)에서 타임라인 HTML 의 동작을 검증한다.

필요: `pip install playwright` + 시스템에 설치된 Chrome (없으면 이 테스트는 건너뜀).
검증 항목: 클릭 재생, 재생 위치에 따른 발언·단어 강조, 구간 이동, 자동 따라가기, 단어별 시간/클릭, 구간만 재생.
"""
import io
import math
import shutil
import struct
import unittest
import wave

from interview_studio.models import Segment, Word
from interview_studio.timeline import Annotation, audio_data_uri, build_timeline_html

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

DURATION = 16.0


def tone_wav(seconds=DURATION, rate=8000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(b"".join(
            struct.pack("<h", int(3000 * math.sin(2 * math.pi * 330 * i / rate))) for i in range(int(seconds * rate))
        ))
    return buf.getvalue()


def words(items):
    return [Word(t, s, e) for t, s, e in items]


SEGMENTS = [
    Segment(0.0, 3.0, "안녕하세요 반갑습니다", "기자", words([("안녕하세요", 0.0, 1.2), ("반갑습니다", 1.4, 2.8)])),
    Segment(3.5, 6.0, "네 만나서 반갑습니다", "교수",
            words([("네", 3.5, 3.9), ("만나서", 4.0, 4.8), ("반갑습니다", 5.0, 5.9)])),
    Segment(6.5, 9.0, "오늘 주제는 무엇인가요", "기자",
            words([("오늘", 6.5, 6.9), ("주제는", 7.0, 7.4), ("무엇인가요", 7.5, 8.9)])),
    Segment(10.0, 13.0, "미세플라스틱 이야기입니다", "교수",
            words([("미세플라스틱", 10.0, 11.5), ("이야기입니다", 11.6, 12.9)])),
]
ORDER = {"기자": 0, "교수": 1}


@unittest.skipIf(sync_playwright is None, "playwright 미설치")
class TimelineBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        args = ["--autoplay-policy=no-user-gesture-required", "--mute-audio"]
        exe = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
        try:
            if exe:
                cls.browser = cls.pw.chromium.launch(executable_path=exe, headless=True, args=args)
            else:
                cls.browser = cls.pw.chromium.launch(channel="chrome", headless=True, args=args)
        except Exception as exc:  # noqa: BLE001
            cls.pw.stop()
            raise unittest.SkipTest(f"Chrome 을 실행할 수 없어 건너뜁니다: {exc}")
        cls.audio_uri = audio_data_uri(tone_wav(), "audio/wav")

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def open(self, segments=SEGMENTS, audio=True, height=560, annotations=None, focus=None):
        page = self.browser.new_page(viewport={"width": 900, "height": height})
        self.errors = []
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.on("console", lambda m: self.errors.append(m.text) if m.type == "error" else None)
        self.addCleanup(page.close)
        page.set_content(build_timeline_html(segments, self.audio_uri if audio else None, ORDER, annotations, focus))
        if audio:
            page.wait_for_function("document.getElementById('au').readyState >= 1", timeout=10000)
        return page

    def tearDown(self):
        self.assertEqual(getattr(self, "errors", []), [], "페이지에서 JS 오류가 발생했습니다")

    # ----- 질문하기 근거 이동 -----
    def test_focus_marks_row_and_seeks_without_autoplay(self):
        page = self.open(focus=(10.0, 11.0))
        page.wait_for_function("Math.abs(document.getElementById('au').currentTime - 11.0) < 0.3")
        self.assertTrue(page.evaluate("document.querySelector('.row[data-i=\"3\"]').classList.contains('focus')"))
        self.assertEqual(page.locator(".row.focus").count(), 1)
        self.assertTrue(page.evaluate("document.getElementById('au').paused"))
        self.assertTrue(page.evaluate("document.querySelector('.row[data-i=\"3\"]').classList.contains('active')"))

    def test_focus_scrolls_target_into_view(self):
        segs = [Segment(i * 5.0, i * 5.0 + 4.0, f"발언 번호 {i}", "기자") for i in range(60)]
        page = self.open(segments=segs, audio=False, height=300, focus=(250.0, 250.0))
        page.wait_for_timeout(200)
        inview = page.evaluate(
            "(function(){var r=document.querySelector('.row.focus').getBoundingClientRect();"
            "var l=document.getElementById('list').getBoundingClientRect();return r.top>=l.top-1&&r.bottom<=l.bottom+1;})()"
        )
        self.assertTrue(inview)

    def test_focus_without_matching_row_does_nothing(self):
        page = self.open(focus=(777.0, 777.0))
        self.assertEqual(page.locator(".row.focus").count(), 0)

    def test_no_focus_by_default(self):
        page = self.open()
        self.assertEqual(page.locator(".row.focus").count(), 0)

    # ----- 클릭 재생 + 강조 -----
    def test_clicking_timestamp_plays_from_that_utterance_and_highlights_it(self):
        page = self.open()
        page.click('.row[data-i="2"] .ts')
        page.wait_for_function("document.getElementById('au').currentTime >= 6.45")
        self.assertFalse(page.evaluate("document.getElementById('au').paused"))
        self.assertTrue(page.evaluate("document.querySelector('.row[data-i=\"2\"]').classList.contains('active')"))
        self.assertEqual(page.evaluate("document.querySelector('.row.active').getAttribute('aria-current')"), "true")
        self.assertEqual(page.locator(".row.active").count(), 1)
        self.assertLess(page.evaluate("document.getElementById('au').currentTime"), 7.5)  # 해당 구간 근처에서 시작

    def test_current_word_is_highlighted_during_playback(self):
        page = self.open()
        page.click('.row[data-i="2"] .ts')
        page.wait_for_selector('.row[data-i="2"] .w.cur', timeout=5000)
        cur = page.locator(".w.cur")
        self.assertEqual(cur.count(), 1)  # 항상 단어는 하나만 강조
        t = page.evaluate("document.getElementById('au').currentTime")
        s, e = page.evaluate("(() => { const w = document.querySelector('.w.cur'); return [+w.dataset.s, +w.dataset.e]; })()")
        self.assertLessEqual(s - 0.15, t)
        self.assertLessEqual(t, e + 0.6)

    def test_highlight_moves_to_next_utterance_as_audio_plays(self):
        page = self.open()
        page.select_option("#rate", "2")
        page.click('.row[data-i="0"] .ts')
        self.assertTrue(page.evaluate("document.querySelector('.row[data-i=\"0\"]').classList.contains('active')"))
        page.wait_for_selector('.row[data-i="1"].active', timeout=8000)  # 2배속: 약 1.75초 후
        self.assertFalse(page.evaluate("document.querySelector('.row[data-i=\"0\"]').classList.contains('active')"))
        self.assertEqual(page.locator(".row.active").count(), 1)

    def test_seeking_updates_highlight_including_gaps(self):
        page = self.open()
        set_time = lambda t: page.evaluate(f"document.getElementById('au').currentTime = {t}")
        set_time(10.2)
        page.wait_for_selector('.row[data-i="3"].active')
        set_time(9.3)                                     # 발언 종료 직후(0.6초 유예 안) → 유지
        page.wait_for_selector('.row[data-i="2"].active')
        set_time(9.8)                                     # 유예 초과 + 다음 발언 시작 전 → 강조 없음
        page.wait_for_function("document.querySelectorAll('.row.active').length === 0")
        set_time(15.0)
        page.wait_for_function("document.querySelectorAll('.row.active').length === 0")
        set_time(1.0)
        page.wait_for_selector('.row[data-i="0"].active')

    # ----- 단어별 시간 -----
    def test_word_times_hidden_by_default_and_shown_on_toggle(self):
        page = self.open()
        display = "getComputedStyle(document.querySelector('.wt')).display"
        self.assertEqual(page.evaluate(display), "none")
        page.check("#chkWords")
        self.assertEqual(page.evaluate(display), "block")
        self.assertEqual(page.locator('.row[data-i="1"] .wt').all_inner_texts(), ["0:03.50", "0:04.00", "0:05.00"])
        page.uncheck("#chkWords")
        self.assertEqual(page.evaluate(display), "none")

    def test_clicking_a_word_plays_from_that_word(self):
        page = self.open()
        page.check("#chkWords")
        page.click('.row[data-i="1"] .w[data-s="4.000"]')
        page.wait_for_function("document.getElementById('au').currentTime >= 3.98")
        t = page.evaluate("document.getElementById('au').currentTime")
        self.assertLess(t, 4.8)
        self.assertGreaterEqual(t, 3.98)
        self.assertTrue(page.evaluate("document.querySelector('.row[data-i=\"1\"]').classList.contains('active')"))

    # ----- 구간만 재생 / 속도 -----
    def test_play_only_clicked_utterance(self):
        page = self.open()
        page.check("#chkStop")
        page.select_option("#rate", "2")
        page.click('.row[data-i="0"] .ts')
        page.wait_for_function(
            "document.getElementById('au').paused && document.getElementById('au').currentTime > 2.5", timeout=8000)
        t = page.evaluate("document.getElementById('au').currentTime")
        self.assertTrue(2.9 <= t <= 3.6, t)  # 구간 끝(3.0초)에서 멈춤

    def test_pausing_or_switching_right_after_click_shows_no_error(self):
        page = self.open()
        page.click('.row[data-i="1"] .ts')
        page.evaluate("document.getElementById('au').pause()")        # 재생 시작 직후 일시정지
        page.click('.row[data-i="2"] .ts')
        page.click('.row[data-i="3"] .ts')                            # 곧바로 다른 구간
        page.wait_for_timeout(500)
        self.assertFalse(page.is_visible("#msg"), page.inner_text("#msg"))
        page.wait_for_function("document.getElementById('au').currentTime >= 9.95")
        self.assertTrue(page.evaluate("document.querySelector('.row[data-i=\"3\"]').classList.contains('active')"))

    def test_playback_rate_applies(self):
        page = self.open()
        page.select_option("#rate", "1.5")
        self.assertEqual(page.evaluate("document.getElementById('au').playbackRate"), 1.5)

    def test_seek_is_accurate_for_data_uri_audio(self):
        page = self.open()
        page.evaluate("document.getElementById('au').currentTime = 8.0")
        page.wait_for_function("!document.getElementById('au').seeking")
        self.assertAlmostEqual(page.evaluate("document.getElementById('au').currentTime"), 8.0, delta=0.1)
        self.assertGreaterEqual(page.evaluate("document.getElementById('au').seekable.end(0)"), DURATION - 0.2)

    # ----- 자동 따라가기 -----
    def long_segments(self):
        return [Segment(i * 0.4, i * 0.4 + 0.35, f"발언 번호 {i}", "기자" if i % 2 else "교수",
                        words([(f"번호{i}", i * 0.4, i * 0.4 + 0.35)])) for i in range(40)]

    def test_auto_follow_scrolls_active_row_into_view(self):
        page = self.open(self.long_segments(), height=360)
        self.assertEqual(page.evaluate("document.getElementById('list').scrollTop"), 0)
        page.evaluate("document.getElementById('au').currentTime = 14.1")  # 발언 35
        page.wait_for_selector('.row[data-i="35"].active')
        page.wait_for_function("document.getElementById('list').scrollTop > 200", timeout=5000)
        page.wait_for_timeout(600)  # 부드러운 스크롤 종료 대기
        visible = page.evaluate("""(() => {
            const l = document.getElementById('list').getBoundingClientRect();
            const r = document.querySelector('.row[data-i="35"]').getBoundingClientRect();
            return r.top >= l.top - 1 && r.bottom <= l.bottom + 1;
        })()""")
        self.assertTrue(visible)

    def test_follow_can_be_turned_off(self):
        page = self.open(self.long_segments(), height=360)
        page.uncheck("#chkFollow")
        page.evaluate("document.getElementById('au').currentTime = 14.1")
        page.wait_for_selector('.row[data-i="35"].active')
        page.wait_for_timeout(700)
        self.assertEqual(page.evaluate("document.getElementById('list').scrollTop"), 0)

    # ----- 음성 없음 -----
    def test_without_audio_shows_message_instead_of_crashing(self):
        page = self.open(audio=False)
        self.assertTrue(page.locator(".noaudio").is_visible())
        page.click('.row[data-i="1"] .ts')
        page.wait_for_selector("#msg", state="visible")
        self.assertIn("재생할 수 없습니다", page.inner_text("#msg"))

    def test_malicious_text_does_not_execute(self):
        evil = [Segment(0, 2, "<img src=x onerror=\"window.__pwned=1\">", "<script>window.__pwned=1</script>",
                        words([("<img", 0, 1), ("src=x>", 1, 2)]))]
        page = self.open(evil)
        page.wait_for_timeout(300)
        self.assertIsNone(page.evaluate("window.__pwned"))
        self.assertIn("<img src=x", page.inner_text(".txt"))  # 글자 그대로 표시


    # ----- 분석 칩 / 기자 메모 -----
    ANNS = [
        Annotation(3.5, 6.0, "key", "★ 핵심 발언 #1", "핵심 발언 후보"),
        Annotation(3.5, 6.0, "fact", "⚠ 확인 필요", "수치 주장"),
        Annotation(10.0, 13.0, "memo", "<b>후속</b> 취재 필요", "00:00:11", t=11.0),
    ]

    def test_annotations_render_under_the_right_rows_without_touching_text(self):
        page = self.open(annotations=self.ANNS)
        row1 = page.locator('.row[data-i="1"]')
        self.assertEqual(row1.locator(".chip").count(), 2)
        self.assertIn("도구 분석", row1.locator(".chips").inner_text())
        self.assertEqual(page.locator('.row[data-i="0"] .chip').count(), 0)
        memo = page.locator('.row[data-i="3"] .memo')
        self.assertIn("기자 메모", memo.inner_text())
        self.assertIn("<b>후속</b> 취재 필요", memo.inner_text())      # 태그가 실행되지 않고 글자로 보인다
        self.assertEqual(memo.locator("b").count(), 0)
        # 발언 문장 자체에는 어떤 표시 글자도 섞이지 않는다
        self.assertEqual(page.inner_text('.row[data-i="1"] .wx >> nth=0'), "네")

    def test_toggles_hide_chips_and_memos_independently(self):
        page = self.open(annotations=self.ANNS)
        self.assertTrue(page.locator('.row[data-i="1"] .chips').is_visible())
        page.uncheck("#chkAnn")
        self.assertFalse(page.locator('.row[data-i="1"] .chips').is_visible())
        self.assertTrue(page.locator('.row[data-i="3"] .memo').is_visible())
        page.uncheck("#chkMemo")
        self.assertFalse(page.locator('.row[data-i="3"] .memo').is_visible())
        page.check("#chkAnn")
        self.assertTrue(page.locator('.row[data-i="1"] .chips').is_visible())

    def test_clicking_memo_time_plays_from_memo_position(self):
        page = self.open(annotations=self.ANNS)
        page.click('.row[data-i="3"] .memo .mt')
        page.wait_for_function("document.getElementById('au').currentTime >= 10.95")
        self.assertGreater(page.evaluate("document.getElementById('au').currentTime"), 10.9)
        page.wait_for_selector('.row[data-i="3"].active')

    def test_existing_click_play_still_works_with_annotations(self):
        page = self.open(annotations=self.ANNS)
        page.click('.row[data-i="1"] .ts')
        page.wait_for_function("document.getElementById('au').currentTime >= 3.45")
        page.wait_for_selector('.row[data-i="1"].active')
        page.click('.row[data-i="1"] .w >> nth=1')   # 단어 클릭 재생도 그대로
        page.wait_for_function("document.getElementById('au').currentTime >= 3.95")

    def test_no_annotation_controls_without_annotations(self):
        page = self.open()
        self.assertEqual(page.locator("#chkAnn").count(), 0)
        self.assertEqual(page.locator("#chkMemo").count(), 0)


if __name__ == "__main__":
    unittest.main()
