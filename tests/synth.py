"""Synthetic HWPX / XLSX builders with known ground truth (no real documents, fake PII only)."""

from __future__ import annotations

import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from tests.fixtures import CONTAINER_XML, HEADER_XML, TINY_PNG

NS = ('xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
      'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph" '
      'xmlns:hc="http://www.hancom.co.kr/hwpml/2011/core"')


def para(text: str | list[str], pid: int = 1) -> str:
    """A paragraph; a list means the text is split across several runs (as Hangul does)."""
    parts = [text] if isinstance(text, str) else text
    runs = "".join(f'<hp:run charPrIDRef="{i}"><hp:t>{escape(p)}</hp:t></hp:run>' for i, p in enumerate(parts))
    return f'<hp:p id="{pid}" paraPrIDRef="0" styleIDRef="0">{runs}<hp:linesegarray><hp:lineseg textpos="0"/></hp:linesegarray></hp:p>'


def table(rows: list[list[str | list[str]]], spans: dict[tuple[int, int], int] | None = None) -> str:
    """rows[r] is a list of cell texts; spans maps (row, cell_index) -> colSpan."""
    spans = spans or {}
    trs = []
    ncol = 0
    for r, row in enumerate(rows):
        tcs = []
        col = 0
        for i, cell in enumerate(row):
            cs = spans.get((r, i), 1)
            parts = [cell] if isinstance(cell, str) else cell
            runs = "".join(f'<hp:run charPrIDRef="{k}"><hp:t>{escape(p)}</hp:t></hp:run>' for k, p in enumerate(parts))
            tcs.append(
                f'<hp:tc><hp:cellAddr colAddr="{col}" rowAddr="{r}"/><hp:cellSpan colSpan="{cs}" rowSpan="1"/>'
                f'<hp:cellSz width="12000" height="3000"/><hp:subList><hp:p id="{r * 100 + i}">{runs}</hp:p></hp:subList></hp:tc>'
            )
            col += cs
        ncol = max(ncol, col)
        trs.append("<hp:tr>" + "".join(tcs) + "</hp:tr>")
    tbl = f'<hp:tbl id="t" rowCnt="{len(rows)}" colCnt="{ncol}">' + "".join(trs) + "</hp:tbl>"
    return f'<hp:p id="50" paraPrIDRef="0"><hp:run charPrIDRef="0">{tbl}</hp:run></hp:p>'


def picture(ref: str) -> str:
    return f'<hp:p id="60"><hp:run charPrIDRef="0"><hp:pic id="pic1"><hc:img binaryItemIDRef="{ref}" bright="0" contrast="0"/></hp:pic></hp:run></hp:p>'


def build_hwpx(dest: Path, body: list[str], images: dict[str, bytes] | None = None,
              manifest_extra: dict[str, str] | None = None) -> Path:
    """images: BinData name -> bytes (written). manifest_extra: id -> href declared in manifest (may be missing)."""
    images = images or {}
    manifest_extra = manifest_extra or {}
    items = "".join(f'<opf:item id="{k}" href="{v}" media-type="image/png" isEmbeded="1"/>' for k, v in manifest_extra.items())
    hpf = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<opf:package xmlns:opf="http://www.idpf.org/2007/opf/" version="" unique-identifier="" id="">'
           '<opf:metadata><opf:title>Synthetic</opf:title><opf:language>ko</opf:language></opf:metadata>'
           '<opf:manifest><opf:item id="header" href="Contents/header.xml" media-type="application/xml"/>'
           '<opf:item id="section0" href="Contents/section0.xml" media-type="application/xml"/>'
           + items + '</opf:manifest><opf:spine><opf:itemref idref="header" linear="yes"/>'
           '<opf:itemref idref="section0" linear="yes"/></opf:spine></opf:package>').encode("utf-8")
    sec = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' f'<hs:sec {NS}>' + "".join(body) + '</hs:sec>').encode("utf-8")
    with zipfile.ZipFile(dest, "w") as zf:
        zi = zipfile.ZipInfo("mimetype")
        zi.compress_type = zipfile.ZIP_STORED
        zf.writestr(zi, b"application/hwp+zip")
        zf.writestr("META-INF/container.xml", CONTAINER_XML, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/content.hpf", hpf, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/header.xml", HEADER_XML, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/section0.xml", sec, compress_type=zipfile.ZIP_DEFLATED)
        for name, data in images.items():
            zf.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
    return dest


# ---------------------------------------------------------------- ground-truth statement scenario
HWPX_ROWS = [
    ["품명", "규격", "수량", "단가", "금액"],
    ["경계측량", "1식", "2", "100,000", "200,000"],
    ["숲가꾸기 설계", "1ha", "3", "50,000", "140,000"],   # amount wrong (should be 150,000); excel 150,000
    ["목재휀스", "H1.2", "10", "20,000", "200,000"],       # qty differs from excel (12)
    ["운반", "1식", "1", "30,000", "30,000"],             # only in HWPX
    [["합", "계"], "570,000"],                                    # total label merged over 4 cols, split across runs; excel 620,000
]
BODY_TOTAL = ["총 공사비 ", "합계: ", "570,000", "원 (부가세 별도)"]

XLSX_ROWS = [
    ["품명", "규격", "수량", "단가", "금액"],
    ["경계측량", "1식", 2, 100000, "=C2*D2"],
    ["숲가꾸기 설계", "1ha", 3, 50000, "=C3*D3"],
    ["목재휀스", "H1.2", 12, 20000, "=C4*D4"],
    ["표지판 설치", "1식", 1, 30000, "=C5*D5"],            # only in statement
    ["합계", None, None, None, "=SUM(E2:E5)"],
]


def statement_hwpx(dest: Path) -> Path:
    return build_hwpx(dest, [para("설계 내역서 (합성 샘플)"), para(BODY_TOTAL), table(HWPX_ROWS, spans={(5, 0): 4})])


def statement_xlsx(dest: Path) -> Path:
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "내역"
    for row in XLSX_ROWS:
        ws.append(row)
    wb.save(dest)
    return dest
