"""인터랙티브 타임라인 (HTML 한 장).  Streamlit 에서는 components.html 로 표시한다.

기능
- 각 발언의 시작·종료 시간 표시, 타임스탬프 클릭 → 해당 구간부터 재생
- 재생 위치에 따라 현재 발언(과 현재 단어) 강조, 자동 따라가기
- '단어별 시간' 보기: 단어마다 시작 시간 표시, 단어 클릭 → 그 지점부터 재생
- 재생 속도, '클릭한 구간만 재생'

이 모듈은 순수 문자열만 만든다(Streamlit 불필요). 화면에 표시되는 모든 텍스트는 HTML 이스케이프한다.
"""
from __future__ import annotations

import base64
import html
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Iterable, Optional

from .editing import timed_words
from .models import Segment, format_timestamp

PALETTE_SIZE = 6

CHIP_KINDS = {"key": "chip-key", "fact": "chip-fact", "fact_done": "chip-done", "number": "chip-num", "topic": "chip-topic"}


@dataclass(frozen=True)
class Annotation:
    """타임라인 발언 아래에 덧붙이는 표시. 발언 원문과는 별도의 줄로만 그려진다.

    kind: 'key' | 'fact' | 'fact_done'(기자가 확인을 마친 항목) | 'number' | 'topic' (도구가 붙인 칩) 또는 'memo' (기자가 직접 쓴 메모)
    start/end: 붙을 발언의 시간(원본 문장의 시작·종료)
    t: 메모가 가리키는 재생 위치(초). 메모를 누르면 이 위치부터 재생한다.
    """

    start: float
    end: float
    kind: str
    label: str
    detail: str = ""
    t: Optional[float] = None


def _ann_key(start: float, end: float) -> tuple[int, int]:
    return round(start * 1000), round(end * 1000)


def audio_data_uri(data: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def format_word_time(seconds: float) -> str:
    """단어 시간 표기: 'm:ss.cc'."""
    m, s = divmod(max(0.0, seconds), 60.0)
    return f"{int(m)}:{s:05.2f}"


def _esc(text: str) -> str:
    return html.escape(text, quote=True)


def _js_string(value: Optional[str]) -> str:
    """<script> 안에 넣을 JS 리터럴. '<', '>', '&' 를 모두 \\uXXXX 로 바꿔
    '</script>' 뿐 아니라 '<!--' 같은 HTML 파서 예외로도 스크립트 밖으로 빠져나갈 수 없게 한다."""
    return (
        json.dumps(value)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def _words_html(seg: Segment) -> str:
    words = timed_words(seg)
    if not words:
        return f'<span class="plain">{_esc(seg.text)}</span>'
    parts = []
    for text, start, end, estimated in words:
        cls = "w est" if estimated else "w"
        tip = f"{format_word_time(start)} – {format_word_time(end)}" + (" (추정)" if estimated else "")
        parts.append(
            f'<span class="{cls}" data-s="{start:.3f}" data-e="{end:.3f}" title="{_esc(tip)}">'
            f'<span class="wt">{format_word_time(start)}</span><span class="wx">{_esc(text)}</span></span>'
        )
    return " ".join(parts)


def _ann_html(anns: list[Annotation]) -> str:
    chips, memos = [], []
    for a in anns:
        if a.kind == "memo":
            when = ""
            if a.t is not None:
                when = (
                    f'<button type="button" class="mt" data-t="{a.t:.3f}" title="메모 위치부터 재생">'
                    f'▶ {format_timestamp(a.t)}</button> '
                )
            memos.append(
                f'<div class="memo"><span class="mk">📝 기자 메모</span> {when}<span class="mx">{_esc(a.label)}</span></div>'
            )
        else:
            cls = CHIP_KINDS.get(a.kind, "chip-topic")
            chips.append(f'<span class="chip {cls}" title="{_esc(a.detail)}">{_esc(a.label)}</span>')
    out = ""
    if chips:
        out += '<div class="chips"><span class="tool">도구 분석</span>' + "".join(chips) + "</div>"
    return out + "".join(memos)


def _rows_html(
    segments: list[Segment], order: dict[str, int], anns: Optional[dict[tuple[int, int], list[Annotation]]] = None
) -> str:
    anns = anns or {}
    rows = []
    previous: object = object()
    for i, seg in enumerate(segments):
        is_run_start = seg.speaker != previous
        previous = seg.speaker
        color = order.get(seg.speaker, 0) % PALETTE_SIZE if seg.speaker else 0
        badge = f'<span class="badge">{_esc(seg.speaker)}</span>' if seg.speaker and is_run_start else ""
        stamp = f"{format_timestamp(seg.start)} – {format_timestamp(seg.end)}"
        rows.append(
            f'<div class="row sp{color}{" run" if is_run_start else ""}" data-i="{i}" '
            f'data-s="{seg.start:.3f}" data-e="{seg.end:.3f}">'
            f'<div class="meta">{badge}'
            f'<button type="button" class="ts" title="이 구간부터 재생"><span class="play">▶</span> {stamp}</button></div>'
            f'<div class="txt">{_words_html(seg)}{_ann_html(anns.get(_ann_key(seg.start, seg.end), []))}</div></div>'
        )
    return "\n".join(rows)


def build_timeline_html(
    segments: list[Segment],
    audio_src: Optional[str],
    speaker_order: Optional[dict[str, int]] = None,
    annotations: Optional[Iterable[Annotation]] = None,
    focus: Optional[tuple[float, float]] = None,
) -> str:
    """타임라인 HTML 문서를 만든다.

    segments    : 화자 이름이 적용된 문장 목록 (단어 시간이 있으면 단어 보기가 활성화됨)
    audio_src   : 'data:...' URI 또는 URL. None 이면 재생 없이 표시만 한다.
    speaker_order: 화자 이름 → 색상 순번
    focus       : (문장 시작 시각, 이동할 재생 위치). 질문하기의 근거 이동용. 해당 발언으로 스크롤·표시하고
                  재생 위치만 옮긴다(자동 재생 없음). 일치하는 발언이 없으면 아무것도 하지 않는다.
    annotations : 발언에 덧붙일 분석 칩·기자 메모(없으면 기존 화면과 동일). 원문은 바꾸지 않고 별도 줄로 표시한다.
    """
    ordered = sorted(segments, key=lambda s: (s.start, s.end))  # 재생 위치 탐색(이진 탐색)을 위해 정렬 보장
    order = speaker_order or {}
    grouped: dict[tuple[int, int], list[Annotation]] = defaultdict(list)
    for a in annotations or []:
        grouped[_ann_key(a.start, a.end)].append(a)
    if ordered:
        body = _rows_html(ordered, order, grouped)
    else:
        body = '<div class="empty">표시할 발언이 없습니다.</div>'

    audio_block = (
        '<audio id="au" controls preload="metadata"></audio>'
        if audio_src
        else '<span class="noaudio">음성 파일이 없어 재생할 수 없습니다.</span>'
    )
    ann_controls = ""
    if grouped:
        ann_controls = (
            '<label><input type="checkbox" id="chkAnn" checked> 분석 표시</label>'
            '<label><input type="checkbox" id="chkMemo" checked> 메모 표시</label>'
        )
    values = {
        "ANN_CONTROLS": ann_controls,
        "AUDIO_BLOCK": audio_block,
        "ROWS": body,
        "AUDIO_SRC": _js_string(audio_src),
        "FOCUS": json.dumps([float(focus[0]), float(focus[1])]) if focus else "null",
    }
    # 단일 패스 치환: 삽입된 내용(녹취 텍스트 등)에 같은 표식이 있어도 다시 치환되지 않는다
    return re.sub(r"__(AUDIO_BLOCK|ROWS|AUDIO_SRC|ANN_CONTROLS|FOCUS)__", lambda m: values[m.group(1)], _TEMPLATE)


_TEMPLATE = r"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Interview Studio 타임라인</title>
<style>
:root{--bg:#ffffff;--fg:#1f2328;--muted:#5b636d;--line:#d8dee4;--hl:#fff3bf;--hlbar:#f59e0b;--word:#ffd43b;--chip:#f3f4f6;
--c0:#2563eb;--c1:#be185d;--c2:#047857;--c3:#b45309;--c4:#7c3aed;--c5:#0e7490}
@media (prefers-color-scheme:dark){:root{--bg:#0e1117;--fg:#e6edf3;--muted:#9aa4b2;--line:#2d333b;--hl:#2d2a12;--hlbar:#fbbf24;--word:#6b5400;--chip:#1c2128;
--c0:#60a5fa;--c1:#f472b6;--c2:#34d399;--c3:#fbbf24;--c4:#a78bfa;--c5:#22d3ee}}
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:var(--bg);color:var(--fg);
font:14px/1.6 -apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Malgun Gothic","Noto Sans KR",sans-serif}
.wrap{display:flex;flex-direction:column;height:100vh}
.bar{padding:8px 10px;border-bottom:1px solid var(--line);display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center}
audio{flex:1 1 300px;min-width:240px;height:36px}
.noaudio{flex:1 1 300px;color:var(--muted)}
.ctl{display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center;color:var(--muted);font-size:12.5px}
.ctl label{display:inline-flex;gap:4px;align-items:center;cursor:pointer;white-space:nowrap}
.ctl select{background:var(--chip);color:var(--fg);border:1px solid var(--line);border-radius:6px;padding:1px 4px;font:inherit}
.msg{display:none;width:100%;color:var(--hlbar);font-size:12.5px}
.list{position:relative;flex:1;overflow-y:auto;padding:4px 6px 48px}
.row{display:grid;grid-template-columns:182px 1fr;gap:4px 12px;padding:6px 10px;margin-top:2px;
border-left:3px solid var(--c);border-radius:0 8px 8px 0;transition:background .12s}
.row.run{margin-top:10px}
.row.active{background:var(--hl);border-left-color:var(--hlbar)}
.row.focus{outline:2px solid var(--hlbar);outline-offset:-2px}
.meta{display:flex;flex-direction:column;align-items:flex-start;gap:3px;min-width:0}
.badge{font-weight:700;font-size:12.5px;color:var(--c);background:color-mix(in srgb,var(--c) 14%,transparent);
padding:0 9px;border-radius:999px;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ts{font:12px ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;color:var(--muted);background:var(--chip);
border:1px solid var(--line);border-radius:6px;padding:1px 7px;cursor:pointer}
.ts:hover,.ts:focus-visible{color:var(--fg);border-color:var(--c);outline:none}
.ts .play{font-size:9px;opacity:.7}
.row.active .ts{color:var(--fg);border-color:var(--hlbar)}
.txt{word-break:keep-all;overflow-wrap:anywhere;min-width:0}
.w{cursor:pointer;border-radius:3px;padding:0 1px}
.w:hover{background:color-mix(in srgb,var(--c) 18%,transparent)}
.w.cur{background:var(--word)}
.w.est .wx{text-decoration:underline dotted;text-underline-offset:3px}
.wt{display:none;font:10px/1.2 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;color:var(--muted);user-select:none}
.showwords .w{display:inline-flex;flex-direction:column;align-items:flex-start;margin:0 2px 5px 0;padding:1px 4px;line-height:1.3}
.showwords .wt{display:block}
.sp0{--c:var(--c0)}.sp1{--c:var(--c1)}.sp2{--c:var(--c2)}.sp3{--c:var(--c3)}.sp4{--c:var(--c4)}.sp5{--c:var(--c5)}
.chips{margin-top:3px;display:flex;flex-wrap:wrap;gap:4px;align-items:center}
.tool{font-size:10.5px;color:var(--muted);border:1px solid var(--line);border-radius:4px;padding:0 5px}
.chip{font-size:11.5px;border-radius:999px;padding:0 8px;border:1px solid var(--line);background:var(--chip);cursor:help}
.chip-key{border-color:#2563eb;color:#2563eb}.chip-fact{border-color:#dc2626;color:#dc2626;font-weight:600}
.chip-num,.chip-done{border-color:#047857;color:#047857}.chip-done{font-weight:600}.chip-topic{color:var(--muted)}
.memo{margin-top:4px;padding:4px 8px;border:1px dashed var(--hlbar);border-radius:6px;background:color-mix(in srgb,var(--hlbar) 10%,transparent);font-size:13px}
.mk{font-weight:700;font-size:11.5px;margin-right:4px}
.mt{font:11px ui-monospace,Menlo,Consolas,monospace;color:var(--muted);background:var(--chip);border:1px solid var(--line);border-radius:6px;padding:0 6px;cursor:pointer}
.hide-ann .chips{display:none}.hide-memo .memo{display:none}
.empty{padding:28px;color:var(--muted);text-align:center}
@media (max-width:560px){.row{grid-template-columns:1fr}}
</style>
</head>
<body>
<div class="wrap" id="wrap">
  <div class="bar">
    __AUDIO_BLOCK__
    <div class="ctl">
      <label>속도
        <select id="rate"><option value="0.75">0.75×</option><option value="1" selected>1×</option>
        <option value="1.25">1.25×</option><option value="1.5">1.5×</option><option value="2">2×</option></select>
      </label>
      <label><input type="checkbox" id="chkWords"> 단어별 시간</label>
      <label><input type="checkbox" id="chkFollow" checked> 따라가기</label>
      <label><input type="checkbox" id="chkStop"> 클릭한 구간만 재생</label>
      __ANN_CONTROLS__
    </div>
    <div class="msg" id="msg" role="status"></div>
  </div>
  <div class="list" id="list">
__ROWS__
  </div>
</div>
<script>
(function(){
  var AUDIO_SRC = __AUDIO_SRC__;
  var FOCUS = __FOCUS__;                 // [문장 시작, 이동 위치] 또는 null
  var GRACE = 0.6;                       // 발언이 끝난 뒤에도 이 시간(초)까지는 강조 유지
  var au = document.getElementById('au');
  var wrap = document.getElementById('wrap');
  var list = document.getElementById('list');
  var msg = document.getElementById('msg');
  var chkWords = document.getElementById('chkWords');
  var chkFollow = document.getElementById('chkFollow');
  var chkStop = document.getElementById('chkStop');
  var rate = document.getElementById('rate');
  var rows = Array.prototype.slice.call(document.querySelectorAll('.row'));
  var S = rows.map(function(r){return parseFloat(r.dataset.s);});
  var E = rows.map(function(r){return parseFloat(r.dataset.e);});
  var WORDS = rows.map(function(r){
    return Array.prototype.slice.call(r.querySelectorAll('.w')).map(function(w){
      return {el: w, s: parseFloat(w.dataset.s), e: parseFloat(w.dataset.e)};
    });
  });
  var active = -1, curWord = null, stopAt = null, seekTarget = null, raf = 0, ready = false, pending = null, msgTimer = 0;
  var reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  function note(text){
    msg.textContent = text; msg.style.display = 'block';
    clearTimeout(msgTimer); msgTimer = setTimeout(function(){ msg.style.display = 'none'; }, 5000);
  }

  // 현재 시간 t 에 해당하는 발언 인덱스(없으면 -1). 시작 시간 기준 이진 탐색 후 겹치는 발언은 뒤에서부터 확인
  function findRow(t){
    var lo = 0, hi = S.length - 1, ans = -1;
    while (lo <= hi){
      var mid = (lo + hi) >> 1;
      if (S[mid] <= t){ ans = mid; lo = mid + 1; } else { hi = mid - 1; }
    }
    for (var k = ans; k >= 0 && k >= ans - 4; k--){
      if (t <= E[k] + GRACE) return k;
    }
    return -1;
  }
  function clearWord(){ if (curWord){ curWord.classList.remove('cur'); curWord = null; } }
  function reveal(el){
    var top = el.offsetTop, bottom = top + el.offsetHeight;
    if (top < list.scrollTop + 6 || bottom > list.scrollTop + list.clientHeight - 6){
      list.scrollTo({top: Math.max(0, top - list.clientHeight / 3), behavior: reduceMotion ? 'auto' : 'smooth'});
    }
  }
  function setActive(i){
    if (i === active) return;
    if (active >= 0){ rows[active].classList.remove('active'); rows[active].removeAttribute('aria-current'); }
    clearWord();
    active = i;
    if (i >= 0){
      rows[i].classList.add('active'); rows[i].setAttribute('aria-current', 'true');
      if (chkFollow.checked) reveal(rows[i]);
    }
  }
  function markWord(t){
    var ws = active >= 0 ? WORDS[active] : [];
    var found = null;
    for (var k = ws.length - 1; k >= 0; k--){
      if (ws[k].s <= t){ if (t <= ws[k].e + 0.4) found = ws[k]; break; }
    }
    var el = found ? found.el : null;
    if (el !== curWord){ clearWord(); if (el){ el.classList.add('cur'); curWord = el; } }
  }
  function update(){
    if (!au) return;
    var t = au.currentTime;
    setActive(findRow(t));
    markWord(t);
    if (stopAt !== null && t >= stopAt){ au.pause(); stopAt = null; }
  }
  function loop(){ update(); if (!au.paused && !au.ended) raf = requestAnimationFrame(loop); }

  function playFrom(t, end){
    if (!au){ note('음성 파일이 없어 재생할 수 없습니다.'); return; }
    if (!ready){ pending = [t, end]; note('음성을 불러오는 중입니다…'); return; }
    stopAt = (chkStop.checked && end != null) ? end : null;
    seekTarget = t;
    au.currentTime = t;
    update();
    var p = au.play();
    if (p && p.catch) p.catch(function(e){
      // 재생 직후 사용자가 일시정지하거나 다른 구간을 누르면 AbortError 가 나는데, 정상 동작이므로 알리지 않는다
      if (e && e.name === 'AbortError') return;
      note('재생을 시작하지 못했습니다: ' + (e && e.message ? e.message : e));
    });
  }

  list.addEventListener('click', function(ev){
    var row = ev.target.closest('.row');
    if (!row) return;
    var i = rows.indexOf(row);
    var w = ev.target.closest('.w');
    if (w){ playFrom(parseFloat(w.dataset.s), E[i]); return; }
    var mt = ev.target.closest('.mt');
    if (mt){ playFrom(parseFloat(mt.dataset.t), E[i]); return; }
    if (ev.target.closest('.ts')){ playFrom(S[i], E[i]); }
  });
  var chkAnn = document.getElementById('chkAnn'), chkMemo = document.getElementById('chkMemo');
  if (chkAnn) chkAnn.addEventListener('change', function(){ wrap.classList.toggle('hide-ann', !chkAnn.checked); });
  if (chkMemo) chkMemo.addEventListener('change', function(){ wrap.classList.toggle('hide-memo', !chkMemo.checked); });
  chkWords.addEventListener('change', function(){
    wrap.classList.toggle('showwords', chkWords.checked);
    if (active >= 0) reveal(rows[active]);
  });

  if (au){
    rate.addEventListener('change', function(){ au.playbackRate = parseFloat(rate.value); });
    au.addEventListener('loadedmetadata', function(){
      ready = true; au.playbackRate = parseFloat(rate.value);
      if (pending){ var p = pending; pending = null; playFrom(p[0], p[1]); }
    });
    au.addEventListener('error', function(){ note('음성을 불러오지 못했습니다. 브라우저가 지원하지 않는 형식일 수 있습니다.'); });
    au.addEventListener('timeupdate', update);
    au.addEventListener('seeked', update);
    au.addEventListener('pause', update);
    au.addEventListener('ended', update);
    au.addEventListener('play', function(){ cancelAnimationFrame(raf); raf = requestAnimationFrame(loop); });
    au.addEventListener('seeking', function(){
      // 사용자가 기본 컨트롤로 직접 이동하면 '구간만 재생' 정지 예약을 해제
      if (seekTarget === null || Math.abs(au.currentTime - seekTarget) > 0.75) stopAt = null;
    });
    if (AUDIO_SRC){
      if (AUDIO_SRC.indexOf('data:') === 0){
        // 데이터 URI 는 Blob URL 로 바꿔야 모든 브라우저에서 구간 이동(seek)이 안정적이다
        fetch(AUDIO_SRC).then(function(r){ return r.blob(); })
          .then(function(b){ au.src = URL.createObjectURL(b); })
          .catch(function(){ au.src = AUDIO_SRC; });
      } else {
        au.src = AUDIO_SRC;
      }
    }
  }
  // 질문하기에서 넘어온 근거 위치: 해당 발언을 표시하고 재생 위치만 옮긴다(자동 재생 없음)
  if (FOCUS){
    var fi = -1, best = 0.05;
    for (var q = 0; q < S.length; q++){ var d = Math.abs(S[q] - FOCUS[0]); if (d < best){ best = d; fi = q; } }
    if (fi >= 0){
      rows[fi].classList.add('focus');
      list.scrollTop = Math.max(0, rows[fi].offsetTop - list.clientHeight / 3);
      note('질문 근거 위치입니다. 재생 버튼이나 시각을 눌러 들어 보세요.');
      if (au){
        var seekFocus = function(){ try { au.currentTime = FOCUS[1]; } catch (e) {} update(); };
        if (au.readyState >= 1) seekFocus(); else au.addEventListener('loadedmetadata', seekFocus, {once: true});
      }
    }
  }
  update();
})();
</script>
</body>
</html>
"""
