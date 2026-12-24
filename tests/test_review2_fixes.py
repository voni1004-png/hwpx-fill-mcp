"""Regression tests for the Gemini round-2 review (synthetic files, fake PII only)."""

from __future__ import annotations

import os
import zipfile
from decimal import Decimal
from pathlib import Path

import openpyxl

from hwpx_fill_mcp import pii as PII
from hwpx_fill_mcp.presubmit import _eval_formula, format_like, submission_audit, xref_excel
from tests.synth import build_hwpx, para, table
from tests.test_review_fixes import add_parts, text_of, zip_texts


def test_unit_cells_sync_keeps_unit_scale(tmp_path: Path) -> None:
    assert format_like(Decimal(150000), "100천원") == "150천원"
    assert format_like(Decimal(600000), "50만원") == "60만원"
    h = build_hwpx(tmp_path / "u.hwpx", [table([
        ["품명", "수량", "단가", "금액"],
        ["항목가", "1", "100천원", "100천원"],
        ["항목나", "1", "50만원", "50만원"],
    ])])
    x = tmp_path / "u.xlsx"
    wb = openpyxl.Workbook(); ws = wb.active
    for row in [["품명", "수량", "단가", "금액"], ["항목가", 1, 150000, 150000], ["항목나", 1, 600000, 600000]]:
        ws.append(row)
    wb.save(x)
    out = tmp_path / "u_synced.hwpx"
    res = xref_excel(str(h), str(x), sync=True, output_path=str(out))
    assert res["ok"]
    t = text_of(out)
    assert "150천원" in t and "60만원" in t
    assert "150,000천원" not in t and "600,000만원" not in t


def _vmerge_table() -> str:
    tbl = table([
        ["품명", "금액"],
        ["세부품목1", "10,000"],
        ["세부품목2", ""],
        ["합계", "10,000"],
    ])
    return tbl.replace('<hp:cellAddr colAddr="1" rowAddr="1"/><hp:cellSpan colSpan="1" rowSpan="1"/>',
                       '<hp:cellAddr colAddr="1" rowAddr="1"/><hp:cellSpan colSpan="1" rowSpan="2"/>', 1)


def test_vertical_merged_amount_not_double_counted(tmp_path: Path) -> None:
    h = build_hwpx(tmp_path / "vm.hwpx", [_vmerge_table()])
    res = submission_audit(str(h), detect_pii=False)
    codes = [f["code"] for f in res["findings"]]
    assert "TABLE_SUM_MISMATCH" not in codes, res["findings"]


def _sub_table(sub: str, total: str) -> str:
    return table([
        ["품명", "금액"],
        ["항목가", "1,000"],
        ["항목나", "2,000"],
        ["소계", sub],
        ["합계", total],
    ])


def test_wrong_subtotals_are_reported(tmp_path: Path) -> None:
    for i, (sub, total) in enumerate([("9,999", "9,999"), ("9,999", "3,000")]):
        h = build_hwpx(tmp_path / f"s{i}.hwpx", [_sub_table(sub, total)])
        res = submission_audit(str(h), detect_pii=False)
        codes = [f["code"] for f in res["findings"]]
        assert "TABLE_SUBTOTAL_MISMATCH" in codes, (sub, total, res["findings"])
        if total == "9,999":
            assert "TABLE_SUM_MISMATCH" in codes
    h = build_hwpx(tmp_path / "ok.hwpx", [_sub_table("3,000", "3,000")])
    res = submission_audit(str(h), detect_pii=False)
    assert not [f for f in res["findings"] if f["code"] in ("TABLE_SUBTOTAL_MISMATCH", "TABLE_SUM_MISMATCH")], res["findings"]


def test_metadata_pii_audit_only_and_header_pii_in_preview(tmp_path: Path) -> None:
    h = build_hwpx(tmp_path / "m.hwpx", [para("본문")])
    with zipfile.ZipFile(h) as zf:
        names = zf.namelist()
    hpf = next(n for n in names if n.lower().endswith("content.hpf"))
    with zipfile.ZipFile(h) as zf:
        data = zf.read(hpf).decode("utf-8")
    data2 = data.replace("</opf:package>", "<opf:meta name=\"contact\">fake.person@example.invalid</opf:meta></opf:package>")
    assert data2 != data
    tmp = h.with_suffix(".t")
    with zipfile.ZipFile(h) as zin, zipfile.ZipFile(tmp, "w") as zout:
        for info in zin.infolist():
            zout.writestr(info, data2.encode("utf-8") if info.filename == hpf else zin.read(info.filename))
    os.replace(tmp, h)
    res = submission_audit(str(h))
    assert any(f["code"] == "PII_DETECTED" and f["location"] == hpf for f in res["findings"]), res["findings"]

    r = build_hwpx(tmp_path / "roster.hwpx", [table([
        ["성명", "주민등록번호"],
        ["샘플가", "0001013000000"],
    ])])
    add_parts(r, {"Preview/PrvText.txt": "성명 주민등록번호 샘플가 0001013000000".encode("utf-8")})
    out = tmp_path / "roster_masked.hwpx"
    res = submission_audit(str(r), masked_output_path=str(out))
    assert any(f["code"] == "PII_DETECTED" and "0001013000000" not in f["message"] for f in res["findings"])
    blob = zip_texts(out)
    assert "0001013000000" not in blob
    assert "Preview/PrvText.txt" not in blob.split("\n")
    assert res["masked_copy"]["verified_clean"] is True


def test_two_tables_two_sheets_sync_independently(tmp_path: Path) -> None:
    h = build_hwpx(tmp_path / "two.hwpx", [
        table([["품명", "금액"], ["항목가", "1,000"], ["합계", "1,000"]]),
        table([["품명", "금액"], ["항목나", "5,000"], ["합계", "4,000"]]),
    ])
    x = tmp_path / "two.xlsx"
    wb = openpyxl.Workbook(); ws1 = wb.active; ws1.title = "A"
    for row in [["품명", "금액"], ["항목가", 1000], ["합계", 1000]]:
        ws1.append(row)
    ws2 = wb.create_sheet("B")
    for row in [["품명", "금액"], ["항목나", 5000], ["합계", 5000]]:
        ws2.append(row)
    wb.save(x)
    out = tmp_path / "two_synced.hwpx"
    res = xref_excel(str(h), str(x), sync=True, output_path=str(out))
    assert res["ok"]
    t = text_of(out)
    assert "5,000" in t and "4,000" not in t
    after = xref_excel(str(out), str(x))
    assert not [f for f in after["findings"] if f["severity"] == "error"], after["findings"]


def test_multiple_round_formula() -> None:
    vals = {(1, 1): 1.4, (1, 2): 2.6}
    got = _eval_formula("=ROUND(A1,0)+ROUND(B1,0)", lambda r, c: vals[(r, c)], lambda r, c: None)
    assert got == Decimal(4)


def test_intl_mobile_mixed_separators() -> None:
    types = {f.type for f in PII.scan_text("연락처 +82 10-0000-0000")}
    assert "kr_mobile" in types
