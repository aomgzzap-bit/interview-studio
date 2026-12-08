"""DOCX 녹취록 생성 (python-docx).

문서 구성: 제목 → 문서 정보 → (화자별 집계표) → 녹취록 본문
본문은 항목마다 '화자 이름  [시작 – 종료]' 한 줄 + 발언 내용 한 단락이다.
"""
from __future__ import annotations

import io
from datetime import datetime
from typing import Optional

from .models import Segment, format_timestamp

FONT = "맑은 고딕"  # 한글 기본 글꼴(Mac Word 에는 없으면 자동으로 한글 글꼴로 대체됨)
GRAY = "6B7280"
ACCENT = "1F3864"


class DocumentError(Exception):
    """문서 생성 오류."""


def _import_docx():
    try:
        import docx  # noqa: WPS433
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Cm, Pt, RGBColor

        return docx, WD_ALIGN_PARAGRAPH, OxmlElement, qn, Cm, Pt, RGBColor
    except ImportError as exc:
        raise DocumentError(
            "python-docx 가 설치되어 있지 않습니다. `pip install python-docx` 를 실행하세요."
        ) from exc


def build_docx_bytes(
    entries: list[Segment],
    title: str,
    meta: list[tuple[str, str]],
    summary_rows: Optional[list[dict]] = None,
) -> bytes:
    """entries: 화자 이름이 적용된 발언(또는 문장) 목록. 반환: .docx 파일 바이트."""
    docx, ALIGN, OxmlElement, qn, Cm, Pt, RGBColor = _import_docx()

    def east_asia(rpr, name: str) -> None:
        rfonts = rpr.get_or_add_rFonts()
        for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
            rfonts.attrib.pop(qn(attr), None)  # 테마 글꼴이 지정 글꼴을 덮어쓰지 않도록
        for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
            rfonts.set(qn(attr), name)

    def style_font(style, size: float, bold: Optional[bool] = None, color: Optional[str] = None) -> None:
        style.font.name = FONT
        style.font.size = Pt(size)
        if bold is not None:
            style.font.bold = bold
        if color:
            style.font.color.rgb = RGBColor.from_string(color)
        east_asia(style.element.get_or_add_rPr(), FONT)

    def run(par, text: str, size: float = 10.5, bold: bool = False, color: Optional[str] = None):
        r = par.add_run(text)
        r.font.size = Pt(size)
        r.font.bold = bold
        if color:
            r.font.color.rgb = RGBColor.from_string(color)
        r.font.name = FONT
        east_asia(r._element.get_or_add_rPr(), FONT)
        return r

    def shade(cell, fill: str) -> None:
        tc_pr = cell._element.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), fill)
        tc_pr.append(shd)

    doc = docx.Document()

    # python-docx 기본 템플릿의 <w:zoom> 에는 필수 속성(percent)이 빠져 있어 규격에 맞게 보정
    zoom = doc.settings.element.find(qn("w:zoom"))
    if zoom is not None and zoom.get(qn("w:percent")) is None:
        zoom.set(qn("w:percent"), "100")

    # ── 페이지 설정: A4, 여백 2.2cm ──
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(2.2)
    sec.top_margin = sec.bottom_margin = Cm(2.2)

    # ── 스타일 ──
    normal = doc.styles["Normal"]
    style_font(normal, 10.5)
    lang = OxmlElement("w:lang")
    lang.set(qn("w:val"), "ko-KR")
    lang.set(qn("w:eastAsia"), "ko-KR")
    normal.element.get_or_add_rPr().append(lang)
    normal.paragraph_format.line_spacing = 1.45

    title_style = doc.styles["Title"]
    style_font(title_style, 20, bold=True, color=ACCENT)
    p_pr = title_style.element.get_or_add_pPr()
    for border in p_pr.findall(qn("w:pBdr")):  # 기본 템플릿의 파란 밑줄 제거
        p_pr.remove(border)
    title_style.paragraph_format.space_after = Pt(8)

    h1 = doc.styles["Heading 1"]
    style_font(h1, 13, bold=True, color=ACCENT)
    h1.paragraph_format.space_before = Pt(16)
    h1.paragraph_format.space_after = Pt(6)
    h1.paragraph_format.keep_with_next = True

    # ── 머리글 / 바닥글(쪽 번호) ──
    hp = sec.header.paragraphs[0]
    hp.alignment = ALIGN.RIGHT
    run(hp, title, size=8.5, color=GRAY)

    fp = sec.footer.paragraphs[0]
    fp.alignment = ALIGN.CENTER
    for kind, text in (("begin", None), (None, " PAGE "), ("end", None)):
        r = run(fp, "", size=9, color=GRAY)
        if kind:
            fld = OxmlElement("w:fldChar")
            fld.set(qn("w:fldCharType"), kind)
            r._element.append(fld)
        else:
            instr = OxmlElement("w:instrText")
            instr.set(qn("xml:space"), "preserve")
            instr.text = text
            r._element.append(instr)

    # ── 제목 / 문서 정보 ──
    doc.add_paragraph(title, style="Title")

    if meta:
        table = doc.add_table(rows=0, cols=2)
        for label, value in meta:
            cells = table.add_row().cells
            cells[0].width, cells[1].width = Cm(3.4), Cm(13.2)
            cells[0].text = cells[1].text = ""
            run(cells[0].paragraphs[0], label, size=9.5, color=GRAY)
            run(cells[1].paragraphs[0], value, size=9.5)
            for c in cells:
                c.paragraphs[0].paragraph_format.space_after = Pt(1)
                c.paragraphs[0].paragraph_format.line_spacing = 1.2
        table.autofit = False  # 열 너비 고정 (Word/LibreOffice 모두에서 동일하게 보이도록)
        table.columns[0].width, table.columns[1].width = Cm(3.4), Cm(13.2)

    # ── 화자별 집계표 ──
    if summary_rows:
        doc.add_heading("화자별 발언 집계", level=1)
        headers = ["화자", "발언 횟수", "문장 수", "발언 시간", "점유율"]
        widths = [Cm(5.2), Cm(2.7), Cm(2.7), Cm(3.2), Cm(2.8)]
        table = doc.add_table(rows=1, cols=len(headers))
        table.style = "Table Grid"
        for i, head in enumerate(headers):
            cell = table.rows[0].cells[i]
            cell.width = widths[i]
            shade(cell, "D9E2F3")
            cell.text = ""
            run(cell.paragraphs[0], head, size=9.5, bold=True).font.color.rgb = RGBColor.from_string(ACCENT)
            if i:
                cell.paragraphs[0].alignment = ALIGN.RIGHT
        for row in summary_rows:
            cells = table.add_row().cells
            values = [
                str(row["speaker"]),
                f"{row['turns']}회",
                f"{row['sentences']}개",
                format_timestamp(row["seconds"]),
                f"{row['share']:.1f}%",
            ]
            for i, value in enumerate(values):
                cells[i].width = widths[i]
                cells[i].text = ""
                run(cells[i].paragraphs[0], value, size=9.5)
                cells[i].paragraphs[0].paragraph_format.space_after = Pt(0)
                cells[i].paragraphs[0].paragraph_format.line_spacing = 1.2
                if i:
                    cells[i].paragraphs[0].alignment = ALIGN.RIGHT
        table.autofit = False
        for i, width in enumerate(widths):
            table.columns[i].width = width

    # ── 본문 ──
    doc.add_heading("녹취록", level=1)
    if not entries:
        run(doc.add_paragraph(), "(표시할 발언이 없습니다)", color=GRAY)
    for seg in entries:
        head = doc.add_paragraph()
        head.paragraph_format.keep_with_next = True
        head.paragraph_format.space_before = Pt(9)
        head.paragraph_format.space_after = Pt(1)
        head.paragraph_format.line_spacing = 1.2
        if seg.speaker:
            run(head, seg.speaker, size=10.5, bold=True, color=ACCENT)
            run(head, "   ", size=9)
        run(head, f"[{format_timestamp(seg.start)} – {format_timestamp(seg.end)}]", size=9, color=GRAY)
        body = doc.add_paragraph()
        body.paragraph_format.left_indent = Cm(0.4)
        body.paragraph_format.space_after = Pt(3)
        run(body, seg.text)

    cp = doc.core_properties
    cp.title = title
    cp.author = "Interview Studio"
    cp.last_modified_by = "Interview Studio"
    cp.created = cp.modified = datetime.now()
    cp.comments = "Interview Studio 로 생성한 녹취록"

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
