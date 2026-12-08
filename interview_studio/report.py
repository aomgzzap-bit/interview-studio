"""기자용 인터뷰 분석 보고서 (DOCX / Markdown).

보고서는 하나의 중간 모델(ReportModel)로 만든 뒤 DOCX 와 Markdown 으로 각각 그린다.
구분 규칙(두 형식 공통):
  ▌ 원문 발언  : 전사문에서 그대로 가져온 문장(글자 하나도 바꾸지 않음). 회색 바탕 + 왼쪽 파란 선
  [분석]        : 도구가 규칙으로 붙인 라벨. 발언 내용이 아니다. 회색 기울임
  [기자 메모]   : 기자가 직접 쓴 글. 주황 점선/선
모든 발언에는 원본 녹음 기준 타임스탬프와 문장 번호(#, CSV 의 '번호'와 같음)가 붙는다.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable, Optional

from . import analysis as A
from . import analysis_rules as R
from .docx_export import ACCENT, FONT, GRAY, DocumentError, _import_docx
from .editing import EditSession, speaker_summary
from .models import format_timestamp
from .notes import AnalysisState

METHOD_TEXT = (
    f"규칙 기반 추출({A.ANALYSIS_VERSION}) — 생성형 AI를 사용하지 않았으며, 발언을 요약·재작성·번역하지 않습니다. "
    "모든 인용문은 전사문에서 잘라 온 원문입니다."
)

LEGEND = [
    ("원문 발언", "회색 바탕 + 파란 선 블록은 전사문 그대로의 발언입니다. 글자를 고치지 않았습니다. 시각은 원본 녹음 기준이며 #번호는 녹취록 CSV 의 '번호'와 같습니다."),
    ("[분석]", "도구가 정해진 규칙으로 붙인 라벨입니다. 발언 내용이 아니며, 사실 여부를 판정한 것도 아닙니다."),
    ("[기자 메모]", "기자가 직접 입력한 글입니다. 도구가 만든 내용이 아닙니다."),
    ("확인 필요", "‘틀렸다’는 뜻이 아니라, 보도 전에 출처·사실 여부를 확인할 만한 신호가 있다는 뜻입니다. 확인 결과는 기자가 직접 기록합니다."),
]

LIMITS = [
    "핵심 발언·주제·확인 필요 표시는 단어·문형 규칙으로 고른 ‘후보’입니다. 중요한 발언이 빠지거나 평범한 발언이 포함될 수 있으니 반드시 기자가 판단하세요.",
    "한국어 조사·어미를 간단한 규칙으로만 처리하므로, 같은 단어의 변형이나 동음이의어(예: 시장)는 놓치거나 잘못 분류할 수 있습니다.",
    "숫자는 ‘숫자+단위’ 표현만 찾습니다. 단위 없이 말한 수, 음성 인식이 틀리게 적은 수는 놓치거나 틀릴 수 있습니다. 숫자 자체의 정확성은 음성을 다시 들어 확인해야 합니다.",
    "‘확인 필요’에 없다고 해서 사실이라는 뜻은 아닙니다. 고유명사·인용·인과 주장은 자동으로 구분하지 못합니다.",
    "음성 인식 오류, 화자 분리 오류가 있을 수 있습니다. 인용하기 전에 원음을 확인하세요.",
]


MAX_QUOTES_PER_GROUP = 15   # 주제·검색 결과마다 원문을 싣는 최대 발언 수(나머지는 위치만 표시)
MAX_LISTED_POSITIONS = 200  # 위치만 표시하는 항목의 최대 개수


# ───────────────────────────── 중간 모델 ─────────────────────────────
@dataclass
class Cell:
    text: str
    marks: tuple[tuple[int, int], ...] = ()  # text 안에서 굵게 표시할 구간(글자는 바꾸지 않음)
    kind: str = "plain"  # plain | quote | tool | memo


@dataclass
class Block:
    kind: str  # h1 h2 para tool legend quote memo table bullets
    text: str = ""
    stamp: str = ""
    speaker: str = ""
    marks: tuple[tuple[int, int], ...] = ()
    notes: list[str] = field(default_factory=list)  # [분석] 줄
    headers: list[str] = field(default_factory=list)
    widths: list[float] = field(default_factory=list)  # cm
    rows: list[list[Cell]] = field(default_factory=list)
    items: list[str] = field(default_factory=list)


@dataclass
class ReportModel:
    title: str
    meta: list[tuple[str, str]]
    blocks: list[Block]


def _stamp(view: A.TranscriptView, idx: int) -> str:
    s = view.segments[idx]
    return f"#{idx + 1} [{format_timestamp(s.start)} – {format_timestamp(s.end)}]"


def _rest_note(view: A.TranscriptView, idxs: list[int]) -> str:
    """원문을 싣지 않은 나머지 발언의 위치(#번호 시각). 글을 새로 쓰지 않고 위치만 적는다."""
    shown = idxs[:MAX_LISTED_POSITIONS]
    text = ", ".join(f"#{i + 1} {format_timestamp(view.segments[i].start)}" for i in shown)
    if len(idxs) > len(shown):
        text += f" … 외 {len(idxs) - len(shown)}건"
    return f"원문을 싣지 않은 나머지 {len(idxs)}건의 발언 위치: {text} (앱의 분석 탭에서 원문을 볼 수 있습니다)"


def build_report_model(
    session: EditSession,
    view: A.TranscriptView,
    result: A.AnalysisResult,
    state: Optional[AnalysisState] = None,
    searches: Iterable[A.SearchResult] = (),
    generated_at: Optional[datetime] = None,
    include_topics: bool = True,
) -> ReportModel:
    A.verify(result, view)  # 전사문이 바뀐 뒤의 낡은 분석으로는 보고서를 만들지 않는다
    state = state or AnalysisState()
    searches = list(searches)
    now = generated_at or datetime.now()
    edited = view.version == "edited"

    def edited_note(idx: int) -> list[str]:
        if edited and session.is_modified(idx):
            return ["편집본: 이 문장은 자동 인식 원문과 다르게 수정되었습니다."]
        return []

    def review_of(item: A.FactCheckItem):
        return state.review(item.id)

    customs = A.classify(view, state.custom_topics, "custom") if state.custom_topics else []
    fact_open = [f for f in result.fact_checks if review_of(f).status == R.DEFAULT_STATUS]
    n_topics = len(customs) + len(result.lexicon_topics) + len(result.auto_topics) if include_topics else 0

    blocks: list[Block] = []
    H1, H2 = (lambda t: blocks.append(Block("h1", t))), (lambda t: blocks.append(Block("h2", t)))

    blocks.append(Block("legend", items=[f"{a}|{b}" for a, b in LEGEND]))

    # ── 1. 한눈에 보기 ──
    H1("1. 한눈에 보기")
    rows = [
        [Cell("핵심 발언 후보"), Cell(f"{len(result.key_statements)}건")],
        [Cell("사실 확인 필요 항목"), Cell(f"{len(result.fact_checks)}건 (미확인 {len(fact_open)}건)")],
        [Cell("숫자·통계 언급"), Cell(f"{len(result.numbers)}건")],
        [Cell("주제 분류"), Cell(f"{n_topics}개" if include_topics else "포함하지 않음")],
        [Cell("키워드 검색"), Cell(f"{len(searches)}건")],
        [Cell("기자 메모"), Cell(f"{len(state.memos)}건")],
    ]
    blocks.append(Block("table", headers=["항목", "개수"], widths=[6.0, 10.6], rows=rows))

    spk = speaker_summary(session.named_segments(view.version))
    if session.diarized and spk:
        H2("화자별 발언")
        blocks.append(Block("table", headers=["화자", "발언 횟수", "발언 시간", "점유율"], widths=[7.0, 3.0, 3.6, 3.0],
                            rows=[[Cell(str(r["speaker"])), Cell(f"{r['turns']}회"), Cell(format_timestamp(r["seconds"])),
                                   Cell(f"{r['share']:.1f}%")] for r in spk]))

    # ── 2. 핵심 발언 ──
    H1("2. 핵심 발언 후보")
    blocks.append(Block("tool", "선정 방식: 인터뷰에서 반복되는 주제어, 수치, 강조·계획·주장 표현이 있는 발언을 점수로 골랐습니다(질문 제외). 발언은 원문 그대로입니다."))
    if not result.key_statements:
        blocks.append(Block("para", "(선정된 핵심 발언이 없습니다)"))
    for k in result.key_statements:
        seg = view.segments[k.ref.idx]
        notes = ["선정 근거: " + " · ".join(R.KEY_REASON_LABELS[c] for c in k.reason_codes)]
        if k.terms:
            notes.append("반복 주제어: " + ", ".join(dict.fromkeys(k.terms)))
        fc = next((f for f in result.fact_checks if f.ref.idx == k.ref.idx), None)
        if fc:
            notes.append("⚠ 확인 필요: " + " / ".join(r.label for r in fc.reasons))
        notes += edited_note(k.ref.idx)
        blocks.append(Block("quote", A.quote(view, k.ref), _stamp(view, k.ref.idx), seg.speaker, notes=notes,
                            items=[f"핵심 #{k.rank}"]))
        for m in state.memos_sorted():
            if m.idx == k.ref.idx:
                blocks.append(Block("memo", m.text, f"▶ {format_timestamp(m.time)}"))

    # ── 3. 사실 확인 ──
    H1("3. 추가 사실 확인이 필요한 부분")
    blocks.append(Block("tool", "도구는 사실 여부를 판단하지 않습니다. 아래 표시는 확인할 만한 신호(수치·최상급·전해 들은 말·의혹 표현·인식 신뢰도 등)가 있는 문장입니다. 신호가 많은 순서로 정렬했습니다."))
    if not result.fact_checks:
        blocks.append(Block("para", "(표시된 항목이 없습니다)"))
    else:
        rows = []
        for f in sorted(result.fact_checks, key=lambda f: (-f.priority, f.ref.idx)):
            seg = view.segments[f.ref.idx]
            marks = tuple(sorted({sp for r in f.reasons for sp in r.spans}))
            rv = review_of(f)
            status = {"확인 필요": "☐ 확인 필요"}.get(rv.status, "☑ " + rv.status)
            reasons = "\n".join("· " + r.label for r in f.reasons)
            memo = rv.note or "(기록 없음)"
            rows.append([
                Cell(f"{status}\n#{f.ref.idx + 1} {format_timestamp(seg.start)}\n{seg.speaker}"),
                Cell(seg.text, kind="quote", marks=marks),
                Cell(reasons, kind="tool"),
                Cell(memo, kind="memo" if rv.note else "plain"),
            ])
        blocks.append(Block("table", headers=["상태·위치", "원문 발언 (굵게=근거 조각)", "[분석] 확인 필요 이유", "[기자] 확인 기록"],
                            widths=[2.6, 6.8, 4.0, 3.2], rows=rows))

    # ── 4. 숫자·통계 ──
    H1("4. 숫자·통계 언급")
    blocks.append(Block("tool", "‘숫자+단위’ 표현을 찾았습니다. 값은 발언에 나온 글자 그대로이며(‘약’·‘정도’ 같은 근사 표현이 있으면 표시), 숫자의 정확성은 음성을 다시 들어 확인해야 합니다."))
    if not result.numbers:
        blocks.append(Block("para", "(발견된 숫자 표현이 없습니다)"))
    else:
        rows = []
        for cat in R.NUMBER_CATEGORIES:
            for n in [x for x in result.numbers if x.category == cat]:
                seg = view.segments[n.ref.idx]
                val = A.quote(view, n.ref)
                rows.append([
                    Cell(f"#{n.ref.idx + 1}\n{format_timestamp(n.start)}"),
                    Cell(seg.speaker),
                    Cell(val, ((0, len(val)),), "quote"),
                    Cell(cat + ("\n(근사 표현)" if n.approx else ""), kind="tool"),
                    Cell(seg.text, ((n.ref.start, n.ref.end),), "quote"),
                ])
        blocks.append(Block("table", headers=["위치·시각", "화자", "값(원문)", "[분석] 범주", "맥락(원문 문장)"],
                            widths=[2.4, 1.9, 2.5, 2.2, 7.6], rows=rows))

    # ── 5. 주제별 ──
    if include_topics:
        H1("5. 주제별 발언")
        groups = [("직접 만든 주제", customs), ("분야 사전 기반", result.lexicon_topics), ("반복 주제어 기반(자동)", result.auto_topics)]
        blocks.append(Block("tool", f"한 발언이 여러 주제에 속할 수 있고, 어느 주제어도 없는 발언은 분류하지 않았습니다. 분류 근거가 된 단어를 함께 표시합니다. 주제마다 원문은 앞의 {MAX_QUOTES_PER_GROUP}건만 싣고 나머지는 위치만 적습니다."))
        any_topic = False
        for gname, topics in groups:
            if not topics:
                continue
            any_topic = True
            H2(gname)
            for t in topics:
                blocks.append(Block("para", f"■ {t.label}  ·  발언 {len(t.items)}건  ·  {format_timestamp(t.start)} – {format_timestamp(t.end)}"))
                blocks.append(Block("tool", "분류 키워드: " + ", ".join(t.keywords)))
                for it in t.items[:MAX_QUOTES_PER_GROUP]:
                    seg = view.segments[it.ref.idx]
                    blocks.append(Block("quote", A.quote(view, it.ref), _stamp(view, it.ref.idx), seg.speaker,
                                        notes=["분류 근거 단어: " + ", ".join(it.matched)]))
                if len(t.items) > MAX_QUOTES_PER_GROUP:
                    blocks.append(Block("tool", _rest_note(view, [i.ref.idx for i in t.items[MAX_QUOTES_PER_GROUP:]])))
        if not any_topic:
            blocks.append(Block("para", "(분류된 주제가 없습니다)"))

    # ── 6. 키워드 검색 ──
    H1("6. 키워드 검색 — 언급된 시간대")
    if not searches:
        blocks.append(Block("para", "(실행한 검색이 없습니다)"))
    for sr in searches:
        H2("검색어: " + ", ".join(sr.queries))
        blocks.append(Block("tool", "언급 횟수: " + ", ".join(f"{q} {c}회" for q, c in sr.counts.items())))
        if not sr.hits:
            blocks.append(Block("para", "(언급된 곳이 없습니다)"))
            continue
        blocks.append(Block("table", headers=["시간대", "언급 수", "검색어", "발언 번호"], widths=[4.6, 1.8, 4.2, 6.0],
                            rows=[[Cell(f"{format_timestamp(r.start)} – {format_timestamp(r.end)}"), Cell(str(r.hit_count)),
                                   Cell(", ".join(r.queries)), Cell(", ".join(f"#{i + 1}" for i in r.idxs))] for r in sr.ranges]))
        shown = {}
        for h in sr.hits:
            shown.setdefault(h.ref.idx, []).append(h)
        shown_items = list(shown.items())
        for idx, hs in shown_items[:MAX_QUOTES_PER_GROUP]:
            seg = view.segments[idx]
            blocks.append(Block("quote", seg.text, _stamp(view, idx), seg.speaker,
                                marks=tuple((h.ref.start, h.ref.end) for h in hs),
                                notes=[f"일치 시각: " + ", ".join(format_timestamp(h.start) + ("" if h.precise else "(문장 단위)") for h in hs)]))
        if len(shown_items) > MAX_QUOTES_PER_GROUP:
            blocks.append(Block("tool", _rest_note(view, [i for i, _ in shown_items[MAX_QUOTES_PER_GROUP:]])))

    # ── 7. 기자 메모 ──
    H1("7. 기자 메모 (타임라인 연결)")
    if not state.memos:
        blocks.append(Block("para", "(입력된 메모가 없습니다)"))
    for m in state.memos_sorted():
        if not 0 <= m.idx < len(view.segments):
            continue
        seg = view.segments[m.idx]
        blocks.append(Block("memo", m.text, f"▶ {format_timestamp(m.time)}"))
        blocks.append(Block("quote", seg.text, _stamp(view, m.idx), seg.speaker, notes=["메모가 연결된 발언"]))

    # ── 8. 분석 방법과 한계 ──
    H1("8. 분석 방법과 한계")
    blocks.append(Block("bullets", items=[METHOD_TEXT] + LIMITS))

    ver = "편집본" if edited else "원본(자동 인식 그대로)"
    meta = [
        ("대상 파일", session.source_name or "(이름 없음)"),
        ("분석한 전사문", f"{ver} · {len(view.segments)}개 문장" + (f" · 수정 {len(session.changed_indices())}개" if edited else "")),
        ("녹음 길이", format_timestamp(view.duration)),
        ("분석 일시", now.strftime("%Y-%m-%d %H:%M")),
        ("분석 방법", METHOD_TEXT),
        ("전사문 식별값", view.hash),
    ]
    return ReportModel(f"인터뷰 분석 보고서 — {session.source_name or '인터뷰'}", meta, blocks)


# ───────────────────────────── Markdown ─────────────────────────────
_MD_SPECIAL = re.compile(r"([\\`*_\[\]<>|~$])")
_MD_LINE_START = re.compile(r"^(\s*)(\d*)([#+\-.)])(?=\s|$)", re.M)
_MD_UNESCAPE = re.compile(r"\\([!-/:-@\[-`{-~])")


def md_escape(text: str, line_start: bool = True) -> str:
    """Markdown 에서 서식으로 해석될 글자만 이스케이프한다(화면에 보이는 글자는 원문과 같다).

    line_start=False: 제목·표 칸처럼 앞에 '## ', '| ' 가 붙어 줄 첫머리가 아닌 곳.
    (‘5.’ 같은 목록 표시를 이스케이프하는 단계를 건너뛴다)"""
    text = _MD_SPECIAL.sub(r"\\\1", text)
    if not line_start:
        return text

    def fix(m):
        digits, mark = m.group(2), m.group(3)
        if digits and mark not in ".)":
            return m.group(0)
        if not digits and mark in ".)":
            return m.group(0)
        return m.group(1) + digits + "\\" + mark

    return _MD_LINE_START.sub(fix, text)


def md_unescape(text: str) -> str:
    return _MD_UNESCAPE.sub(r"\1", text)


def _md_cell(c: Cell) -> str:
    t = md_escape(c.text, False).replace("\n", "<br>")
    return t


def render_markdown(model: ReportModel) -> str:
    out = [f"# {md_escape(model.title, False)}", ""]
    for k, v in model.meta:
        out.append(f"- **{md_escape(k)}**: {md_escape(v)}")
    out.append("")
    for b in model.blocks:
        if b.kind == "h1":
            out += ["", f"## {md_escape(b.text, False)}", ""]
        elif b.kind == "h2":
            out += ["", f"### {md_escape(b.text, False)}", ""]
        elif b.kind == "para":
            out += [md_escape(b.text), ""]
        elif b.kind == "tool":
            out += [f"*\\[분석\\] {md_escape(b.text)}*", ""]
        elif b.kind == "legend":
            out += ["> **이 보고서를 읽는 법**", ">"]
            for it in b.items:
                a, d = it.split("|", 1)
                out.append(f"> - **{md_escape(a)}**: {md_escape(d)}")
            out.append("")
        elif b.kind == "quote":
            tag = f" {md_escape(' · '.join(b.items))}" if b.items else ""
            out.append(f"**{md_escape(b.stamp)}** {md_escape(b.speaker)}{tag}")
            out.append("")
            out.append(f"> {md_escape(b.text)}")
            for n in b.notes:
                out += ["", f"*\\[분석\\] {md_escape(n)}*"]
            out.append("")
        elif b.kind == "memo":
            out += [f"**\\[기자 메모\\] {md_escape(b.stamp)}** — {md_escape(b.text)}", ""]
        elif b.kind == "bullets":
            out += [f"- {md_escape(i)}" for i in b.items] + [""]
        elif b.kind == "table":
            out.append("| " + " | ".join(md_escape(h, False) for h in b.headers) + " |")
            out.append("|" + "---|" * len(b.headers))
            for row in b.rows:
                out.append("| " + " | ".join(_md_cell(c) for c in row) + " |")
            out.append("")
    return "\n".join(out).rstrip() + "\n"


# ───────────────────────────── DOCX ─────────────────────────────
QUOTE_FILL, QUOTE_LINE = "F3F4F6", "2563EB"
MEMO_FILL, MEMO_LINE = "FFF4D6", "D97706"


def render_docx(model: ReportModel) -> bytes:
    docx, ALIGN, OxmlElement, qn, Cm, Pt, RGBColor = _import_docx()

    def east_asia(rpr, name):
        rf = rpr.get_or_add_rFonts()
        for a in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
            rf.attrib.pop(qn(a), None)
        for a in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
            rf.set(qn(a), name)

    def style_font(style, size, bold=None, color=None):
        style.font.name = FONT
        style.font.size = Pt(size)
        if bold is not None:
            style.font.bold = bold
        if color:
            style.font.color.rgb = RGBColor.from_string(color)
        east_asia(style.element.get_or_add_rPr(), FONT)

    def run(par, text, size=10.5, bold=False, italic=False, color=None):
        r = par.add_run(text)
        r.font.size, r.font.bold, r.font.italic = Pt(size), bold, italic
        if color:
            r.font.color.rgb = RGBColor.from_string(color)
        r.font.name = FONT
        east_asia(r._element.get_or_add_rPr(), FONT)
        return r

    # pPr 자식 순서(스키마): pBdr, shd 는 spacing/ind/jc 보다 앞에 와야 한다
    _AFTER_SHD = ("w:tabs", "w:suppressAutoHyphens", "w:kinsoku", "w:wordWrap", "w:overflowPunct", "w:topLinePunct",
                  "w:autoSpaceDE", "w:autoSpaceDN", "w:bidi", "w:adjustRightInd", "w:snapToGrid", "w:spacing", "w:ind",
                  "w:contextualSpacing", "w:mirrorIndents", "w:suppressOverlap", "w:jc", "w:textDirection",
                  "w:textAlignment", "w:textboxTightWrap", "w:outlineLvl", "w:divId", "w:cnfStyle", "w:rPr",
                  "w:sectPr", "w:pPrChange")

    def box(par, line, fill, dashed=False):
        ppr = par._p.get_or_add_pPr()
        bdr = OxmlElement("w:pBdr")
        side = OxmlElement("w:left")
        side.set(qn("w:val"), "dashed" if dashed else "single")
        side.set(qn("w:sz"), "18")
        side.set(qn("w:space"), "6")
        side.set(qn("w:color"), line)
        bdr.append(side)
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), fill)
        ppr.insert_element_before(bdr, "w:shd", *_AFTER_SHD)
        ppr.insert_element_before(shd, *_AFTER_SHD)

    def shade_cell(cell, fill):
        tc = cell._element.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), fill)
        tc.append(shd)

    def tight(par, after=2, before=0, spacing=1.3):
        pf = par.paragraph_format
        pf.space_after, pf.space_before, pf.line_spacing = Pt(after), Pt(before), spacing

    def add_marked(par, text, marks, size=10.5, color=None):
        """글자는 그대로 두고 marks 구간만 굵게. 이어 붙이면 항상 원문과 같다."""
        pos = 0
        for a, b in sorted(set(marks)):
            a, b = max(a, pos), min(b, len(text))
            if b <= a:
                continue
            if a > pos:
                run(par, text[pos:a], size, color=color)
            run(par, text[a:b], size, bold=True, color=color)
            pos = b
        if pos < len(text):
            run(par, text[pos:], size, color=color)

    doc = docx.Document()
    zoom = doc.settings.element.find(qn("w:zoom"))
    if zoom is not None and zoom.get(qn("w:percent")) is None:
        zoom.set(qn("w:percent"), "100")
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    sec.left_margin = sec.right_margin = sec.top_margin = sec.bottom_margin = Cm(2.2)

    normal = doc.styles["Normal"]
    style_font(normal, 10.5)
    lang = OxmlElement("w:lang")
    lang.set(qn("w:val"), "ko-KR")
    lang.set(qn("w:eastAsia"), "ko-KR")
    normal.element.get_or_add_rPr().append(lang)
    normal.paragraph_format.line_spacing = 1.4
    ts = doc.styles["Title"]
    style_font(ts, 19, bold=True, color=ACCENT)
    for b in ts.element.get_or_add_pPr().findall(qn("w:pBdr")):
        ts.element.get_or_add_pPr().remove(b)
    for name, size, before in (("Heading 1", 13.5, 18), ("Heading 2", 11.5, 12)):
        st = doc.styles[name]
        style_font(st, size, bold=True, color=ACCENT)
        st.paragraph_format.space_before, st.paragraph_format.space_after = Pt(before), Pt(5)
        st.paragraph_format.keep_with_next = True

    hp = sec.header.paragraphs[0]
    hp.alignment = ALIGN.RIGHT
    run(hp, model.title, 8.5, color=GRAY)
    fp = sec.footer.paragraphs[0]
    fp.alignment = ALIGN.CENTER
    for kind, text in (("begin", None), (None, " PAGE "), ("end", None)):
        r = run(fp, "", 9, color=GRAY)
        if kind:
            f = OxmlElement("w:fldChar")
            f.set(qn("w:fldCharType"), kind)
            r._element.append(f)
        else:
            i = OxmlElement("w:instrText")
            i.set(qn("xml:space"), "preserve")
            i.text = text
            r._element.append(i)

    doc.add_paragraph(model.title, style="Title")
    t = doc.add_table(rows=0, cols=2)
    for label, value in model.meta:
        cells = t.add_row().cells
        cells[0].width, cells[1].width = Cm(3.4), Cm(13.2)
        cells[0].text = cells[1].text = ""
        run(cells[0].paragraphs[0], label, 9.5, color=GRAY)
        run(cells[1].paragraphs[0], value, 9.5)
        for c in cells:
            tight(c.paragraphs[0], 1, 0, 1.2)
    t.autofit = False
    t.columns[0].width, t.columns[1].width = Cm(3.4), Cm(13.2)

    def quote_par(text, marks=(), size=10.5, indent=0.3):
        p = doc.add_paragraph()
        box(p, QUOTE_LINE, QUOTE_FILL)
        p.paragraph_format.left_indent = Cm(indent)
        tight(p, 2, 0, 1.4)
        add_marked(p, text, marks, size)
        return p

    for b in model.blocks:
        if b.kind in ("h1", "h2"):
            doc.add_heading(b.text, level=1 if b.kind == "h1" else 2)
        elif b.kind == "para":
            p = doc.add_paragraph()
            tight(p, 3)
            run(p, b.text)
        elif b.kind == "tool":
            p = doc.add_paragraph()
            tight(p, 4)
            run(p, "[분석] ", 9.5, bold=True, color=GRAY)
            run(p, b.text, 9.5, italic=True, color=GRAY)
        elif b.kind == "legend":
            p = doc.add_paragraph()
            box(p, GRAY, "F9FAFB")
            p.paragraph_format.left_indent = Cm(0.3)
            tight(p, 0, 8, 1.3)
            run(p, "이 보고서를 읽는 법", 10, bold=True, color=ACCENT)
            for it in b.items:
                a, d = it.split("|", 1)
                q = doc.add_paragraph()
                box(q, GRAY, "F9FAFB")
                q.paragraph_format.left_indent = Cm(0.3)
                tight(q, 0, 0, 1.3)
                run(q, a + ": ", 9.5, bold=True)
                run(q, d, 9.5)
            doc.add_paragraph().paragraph_format.space_after = Pt(2)
        elif b.kind == "quote":
            head = doc.add_paragraph()
            head.paragraph_format.keep_with_next = True
            tight(head, 1, 8, 1.2)
            run(head, b.speaker, 10.5, bold=True, color=ACCENT)
            run(head, "   " + b.stamp, 9, color=GRAY)
            for tag in b.items:
                run(head, "   " + tag, 9, bold=True, color="2563EB")
            quote_par(b.text, b.marks)
            for n in b.notes:
                p = doc.add_paragraph()
                p.paragraph_format.left_indent = Cm(0.5)
                tight(p, 1)
                run(p, "[분석] ", 9, bold=True, color=GRAY)
                run(p, n, 9, italic=True, color=GRAY)
        elif b.kind == "memo":
            p = doc.add_paragraph()
            box(p, MEMO_LINE, MEMO_FILL, dashed=True)
            p.paragraph_format.left_indent = Cm(0.3)
            tight(p, 3, 4, 1.4)
            run(p, f"[기자 메모] {b.stamp}  ", 9.5, bold=True, color=MEMO_LINE)
            run(p, b.text)
        elif b.kind == "bullets":
            for it in b.items:
                p = doc.add_paragraph(style="List Bullet")
                tight(p, 2)
                run(p, it, 10)
        elif b.kind == "table":
            widths = [Cm(w) for w in b.widths]
            tb = doc.add_table(rows=1, cols=len(b.headers))
            tb.style = "Table Grid"
            for i, h in enumerate(b.headers):
                c = tb.rows[0].cells[i]
                c.width = widths[i]
                shade_cell(c, "D9E2F3")
                c.text = ""
                run(c.paragraphs[0], h, 9, bold=True, color=ACCENT)
                tight(c.paragraphs[0], 0, 0, 1.2)
            # 머리글 행 반복
            trpr = tb.rows[0]._tr.get_or_add_trPr()
            hdr = OxmlElement("w:tblHeader")
            hdr.set(qn("w:val"), "true")
            trpr.append(hdr)
            for row in b.rows:
                cells = tb.add_row().cells
                for i, cell in enumerate(row):
                    cells[i].width = widths[i]
                    cells[i].text = ""
                    par = cells[i].paragraphs[0]
                    tight(par, 0, 0, 1.2)
                    if cell.kind == "quote":
                        shade_cell(cells[i], QUOTE_FILL)
                        add_marked(par, cell.text, cell.marks, 9.5)
                    elif cell.kind == "tool":
                        run(par, cell.text, 9, italic=True, color=GRAY)
                    elif cell.kind == "memo":
                        shade_cell(cells[i], MEMO_FILL)
                        run(par, cell.text, 9.5)
                    else:
                        run(par, cell.text, 9.5)
            tb.autofit = False
            for i, w in enumerate(widths):
                tb.columns[i].width = w
            doc.add_paragraph().paragraph_format.space_after = Pt(2)

    cp = doc.core_properties
    cp.title, cp.author, cp.last_modified_by = model.title, "Interview Studio", "Interview Studio"
    cp.created = cp.modified = datetime.now()
    cp.comments = "Interview Studio 인터뷰 분석 보고서 (규칙 기반 추출, 생성형 AI 미사용)"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ───────────────────────────── 편의 함수 ─────────────────────────────
def build_report_docx(*args, **kwargs) -> bytes:
    return render_docx(build_report_model(*args, **kwargs))


def build_report_md(*args, **kwargs) -> str:
    return render_markdown(build_report_model(*args, **kwargs))
