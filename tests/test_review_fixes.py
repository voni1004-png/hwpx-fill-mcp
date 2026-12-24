"""Regression tests for issues found in the Gemini review rounds (synthetic files, fake PII only)."""

from __future__ import annotations

import hashlib
import json
import os
import zipfile
from decimal import Decimal
from pathlib import Path

import pytest

from hwpx_fill_mcp import pii as PII
from hwpx_fill_mcp.cli import main as cli_main
from hwpx_fill_mcp.engine import extract_text_hwpx
from hwpx_fill_mcp.presubmit import batch_fill, para_model, submission_audit, xref_excel
from tests.synth import build_hwpx, para, statement_hwpx, statement_xlsx, table

FAKE_RRN = "000101-3000000"
FAKE_PHONE = "010-0000-0000"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def text_of(p: Path) -> str:
    return extract_text_hwpx(str(p), output_format="markdown")["content"]


def zip_texts(p: Path) -> str:
    out = []
    with zipfile.ZipFile(p) as zf:
        for n in zf.namelist():
            out.append(n)
            out.append(zf.read(n).decode("utf-8", errors="ignore"))
    return "\n".join(out)


def add_parts(src: Path, parts: dict[str, bytes]) -> None:
    tmp = src.with_suffix(".tmp")
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(tmp, "w") as zout:
        for info in zin.infolist():
            zout.writestr(info, zin.read(info.filename))
        for n, d in parts.items():
            zout.writestr(n, d)
    os.replace(tmp, src)


# ------------------------------------------------------------- preview / metadata leakage
def test_masked_copy_removes_preview_and_masks_metadata(tmp_path: Path) -> None:
    h = build_hwpx(tmp_path / "prev.hwpx", [para("주민등록번호: " + FAKE_RRN), para("연락처 " + FAKE_PHONE)])
    add_parts(h, {
        "Preview/PrvText.txt": ("주민등록번호: " + FAKE_RRN + " 연락처 " + FAKE_PHONE).encode("utf-8"),
        "Preview/PrvImage.png": b"\x89PNG fake thumbnail bytes",
    })
    h0 = sha(h)
    out = tmp_path / "prev_masked.hwpx"
    res = submission_audit(str(h), masked_output_path=str(out))
    assert res["summary"]["pii_findings"] == 4  # 2 in body + 2 in preview text
    mc = res["masked_copy"]
    blob = zip_texts(out)
    assert FAKE_RRN not in blob and FAKE_PHONE not in blob and "3000000" not in blob
    assert "Preview/PrvImage.png" not in blob.split("\n")
    assert "Preview/PrvImage.png" in mc["removed_preview_parts"]
    assert mc["verified_clean"] is True and mc["raw_values_left_in_package"] == 0
    assert sha(h) == h0


def test_column_header_table_context_detects_unhyphenated_ids(tmp_path: Path) -> None:
    h = build_hwpx(tmp_path / "roster.hwpx", [table([
        ["성명", "주민등록번호", "계좌번호", "생년월일"],
        ["샘플가", "0001013000000", "000000000000", "1900.01.01"],
    ])])
    res = submission_audit(str(h))
    kinds = sorted(f["pii_type"] for f in res["findings"] if f["code"] == "PII_DETECTED")
    assert "kr_rrn" in kinds and "kr_bank_account" in kinds and "kr_birth_date" in kinds, res["findings"]
    blob = json.dumps(res, ensure_ascii=False)
    assert "0001013000000" not in blob and "000000000000" not in blob
    out = tmp_path / "roster_masked.hwpx"
    m = submission_audit(str(h), masked_output_path=str(out))
    assert m["masked_copy"]["verified_clean"] is True
    t = zip_texts(out)
    assert "0001013000000" not in t and "000000000000" not in t


def test_left_label_account_without_hyphen(tmp_path: Path) -> None:
    h = build_hwpx(tmp_path / "acct.hwpx", [table([["계좌번호", "000000000000"]])])
    res = submission_audit(str(h))
    assert any(f.get("pii_type") == "kr_bank_account" for f in res["findings"]), res["findings"]


def test_no_false_account_from_common_words(tmp_path: Path) -> None:
    h = build_hwpx(tmp_path / "words.hwpx", [para("은행나무 가로수 현황"), para("문서번호 000-0000-0000-00"),
                                             para("우리 군 안내"), para("일련번호 000-0000-0000-01")])
    res = submission_audit(str(h))
    assert res["summary"]["pii_findings"] == 0, res["findings"]


def test_unreplaced_field_message_masks_pii(tmp_path: Path) -> None:
    h = build_hwpx(tmp_path / "u.hwpx", [para("{{연락처 " + FAKE_PHONE + "}}")])
    res = submission_audit(str(h))
    assert FAKE_PHONE not in json.dumps(res, ensure_ascii=False)


def test_weak_markers_are_warnings_only(tmp_path: Path) -> None:
    h = build_hwpx(tmp_path / "w.hwpx", [para("첨부: <<별첨 1>> 및 {참고}")])
    res = submission_audit(str(h))
    codes = [f["code"] for f in res["findings"]]
    assert "POSSIBLE_UNREPLACED_FIELD" in codes
    assert all(f["severity"] == "warning" for f in res["findings"] if f["code"] == "POSSIBLE_UNREPLACED_FIELD")


def test_other_pii_types_detected() -> None:
    cases = {
        "여권번호 M000A0000": "kr_passport",
        "면허번호 서울-00-000000-00": "kr_driver_license",
        "전화 02-000-0000": "kr_landline",
        "생년월일: 1900-01-01": "kr_birth_date",
    }
    for text, kind in cases.items():
        assert kind in [f.type for f in PII.scan_text(text)], text


def test_rrn_mask_hides_birth_digits() -> None:
    assert PII.mask_value(FAKE_RRN, "kr_rrn") == "******-*******"


def valid_brn() -> str:
    base = [1, 0, 1, 0, 1, 0, 0, 0, 1]
    # find a checksum-valid synthetic number deterministically
    for last in range(10):
        d = base + [last]
        if PII.brn_checksum_ok(d):
            return f"{''.join(map(str, d[:3]))}-{''.join(map(str, d[3:5]))}-{''.join(map(str, d[5:]))}"
    raise AssertionError


def test_business_number_opt_in_really_detects(tmp_path: Path) -> None:
    brn = valid_brn()
    h = build_hwpx(tmp_path / "brn.hwpx", [para("사업자등록번호 " + brn)])
    assert submission_audit(str(h))["summary"]["pii_findings"] == 0
    on = submission_audit(str(h), pii_types=["kr_brn"])
    assert [f.get("pii_type") for f in on["findings"] if f["code"] == "PII_DETECTED"] == ["kr_brn"]


# ------------------------------------------------------------- offsets with tabs / line breaks
def test_tab_in_paragraph_offsets(tmp_path: Path) -> None:
    body = ('<hp:p id="1"><hp:run charPrIDRef="0"><hp:t>연락처<hp:tab/>' + FAKE_PHONE + '</hp:t></hp:run></hp:p>')
    h = build_hwpx(tmp_path / "tab.hwpx", [body])
    out = tmp_path / "tab_masked.hwpx"
    res = submission_audit(str(h), masked_output_path=str(out))
    assert res["summary"]["pii_findings"] == 1
    t = text_of(out)
    assert FAKE_PHONE not in t and "연락처" in t and "010-****-****" in t, t
    assert res["masked_copy"]["verified_clean"] is True


# ------------------------------------------------------------- body totals
def test_multiple_body_totals_sync_right_to_left(tmp_path: Path) -> None:
    h = statement_hwpx(tmp_path / "doc.hwpx")
    # rebuild with two totals in one paragraph
    from tests.synth import HWPX_ROWS
    h = build_hwpx(tmp_path / "doc2.hwpx", [para("합계: 1,000원 / 합계: 570,000원"), table(HWPX_ROWS, spans={(5, 0): 4})])
    x = statement_xlsx(tmp_path / "s.xlsx")
    out = tmp_path / "doc2_sync.hwpx"
    res = xref_excel(str(h), str(x), sync=True, output_path=str(out))
    assert res["ok"]
    t = text_of(out)
    assert "합계: 620,000원 / 합계: 620,000원" in t, t


def test_body_subtotals_not_treated_as_grand_total(tmp_path: Path) -> None:
    from tests.synth import HWPX_ROWS
    h = build_hwpx(tmp_path / "sub.hwpx", [para("재료비 합계: 200,000원"), para("합계 5개"), table(HWPX_ROWS, spans={(5, 0): 4})])
    x = statement_xlsx(tmp_path / "s.xlsx")
    res = xref_excel(str(h), str(x))
    assert res["summary"]["body_totals_checked"] == 0


# ------------------------------------------------------------- merged cells / totals
def test_total_label_with_number_column_first(tmp_path: Path) -> None:
    import openpyxl
    h = build_hwpx(tmp_path / "m.hwpx", [table([
        ["번호", "품명", "수량", "단가", "금액"],
        ["1", "경계측량", "2", "100,000", "200,000"],
        ["2", "설계", "3", "50,000", "150,000"],
        ["소계", "", "5", "", "350,000"],
        ["합계", "", "5", "", "350,000"],
    ], spans={(3, 0): 2, (4, 0): 2})])
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in [["번호", "품명", "수량", "단가", "금액"], [1, "경계측량", 2, 100000, 200000], [2, "설계", 3, 50000, 150000],
              ["합계", None, 5, None, 350000]]:
        ws.append(r)
    x = tmp_path / "m.xlsx"
    wb.save(x)
    res = xref_excel(str(h), str(x))
    assert res["matched"] is True, res["findings"]
    a = submission_audit(str(h))
    assert a["gate_passed"] is True, a["findings"]


def test_vertical_merge_rows_not_dropped(tmp_path: Path) -> None:
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in [["품명", "규격", "수량", "단가", "금액"], ["목재휀스", "H1.2", 10, 20000, 200000],
              [None, "H1.5", 5, 30000, 150000], ["합계", None, 15, None, 350000]]:
        ws.append(r)
    ws.merge_cells("A2:A3")
    x = tmp_path / "v.xlsx"
    wb.save(x)
    h = build_hwpx(tmp_path / "v.hwpx", [table([
        ["품명", "규격", "수량", "단가", "금액"],
        ["목재휀스", "H1.2", "10", "20,000", "200,000"],
        ["목재휀스", "H1.5", "5", "30,000", "999,000"],
        ["합계", "", "15", "", "350,000"],
    ])])
    res = xref_excel(str(h), str(x))
    mm = [(f["code"], f.get("hwpx_value"), f.get("statement_value")) for f in res["findings"]]
    assert ("XREF_VALUE_MISMATCH", 999000, 150000) in mm, mm
    assert not any(c[0].startswith("XREF_MISSING") for c in mm), mm


def test_subtotal_plus_vat_rows_no_false_sum_error(tmp_path: Path) -> None:
    h = build_hwpx(tmp_path / "vat.hwpx", [table([
        ["품명", "수량", "단가", "금액"],
        ["A", "1", "1,000", "1,000"],
        ["B", "2", "1,000", "2,000"],
        ["소계", "3", "", "3,000"],
        ["부가세", "", "", "300"],
        ["합계", "", "", "3,300"],
    ])])
    res = submission_audit(str(h))
    assert "TABLE_SUM_MISMATCH" not in [f["code"] for f in res["findings"]], res["findings"]


# ------------------------------------------------------------- numbers
def test_number_units_and_signs() -> None:
    from hwpx_fill_mcp.presubmit import format_like, parse_number
    assert parse_number("1,000천원") == Decimal(1000000)
    assert parse_number("100만원") == Decimal(1000000)
    assert parse_number("1)") is None
    assert parse_number("50%") is None
    assert format_like(Decimal(-20000), "-10,000") == "-20,000"
    assert format_like(Decimal(20000), "-10,000") == "20,000"


def test_negative_tolerance_rejected(tmp_path: Path) -> None:
    h = statement_hwpx(tmp_path / "doc.hwpx")
    assert submission_audit(str(h), tolerance=-1)["error_code"] == "INVALID_ARGUMENT"
    assert submission_audit(str(h), tolerance=float("nan"))["error_code"] == "INVALID_ARGUMENT"


# ------------------------------------------------------------- batch safety
def _tpl(dest: Path) -> Path:
    return build_hwpx(dest, [para("번호: {{parcel_id}}")])


def test_batch_reserved_names_and_format_specs(tmp_path: Path) -> None:
    tpl = _tpl(tmp_path / "t.hwpx")
    data = tmp_path / "d.csv"
    data.write_text("parcel_id\nCON\nP-2\n", encoding="utf-8")
    out = tmp_path / "o"
    res = batch_fill(str(tpl), str(data), str(out), filename_pattern="{parcel_id}.hwpx")
    assert res["generated_count"] == 2, res
    names = sorted(p.name for p in out.iterdir())
    assert "_CON.hwpx" in names and "P-2.hwpx" in names
    out2 = tmp_path / "o2"
    res2 = batch_fill(str(tpl), str(data), str(out2), filename_pattern="row_{_row:03d}.hwpx")
    assert res2["generated_count"] == 2 and sorted(p.name for p in out2.iterdir()) == ["row_001.hwpx", "row_002.hwpx"]


def test_batch_dangling_symlink_not_followed(tmp_path: Path) -> None:
    tpl = _tpl(tmp_path / "t.hwpx")
    data = tmp_path / "d.csv"
    data.write_text("parcel_id\nA\n", encoding="utf-8")
    out = tmp_path / "o"
    out.mkdir()
    victim = tmp_path / "victim.hwpx"
    (out / "A.hwpx").symlink_to(victim)
    res = batch_fill(str(tpl), str(data), str(out), filename_pattern="{parcel_id}.hwpx", overwrite=True)
    assert res["failed_count"] == 1 and res["failures"][0]["error"] == "SYMLINK_FORBIDDEN"
    assert not victim.exists()


def test_batch_invalid_pattern_leaves_no_empty_dir(tmp_path: Path) -> None:
    tpl = _tpl(tmp_path / "t.hwpx")
    data = tmp_path / "d.csv"
    data.write_text("parcel_id\nA\n", encoding="utf-8")
    out = tmp_path / "never"
    res = batch_fill(str(tpl), str(data), str(out), filename_pattern="{nope}.hwpx")
    assert res["ok"] is False and not out.exists()


def test_batch_overwrite_replaces_previous_output(tmp_path: Path) -> None:
    tpl = _tpl(tmp_path / "t.hwpx")
    data = tmp_path / "d.csv"
    data.write_text("parcel_id\nA\n", encoding="utf-8")
    out = tmp_path / "o"
    assert batch_fill(str(tpl), str(data), str(out), key_column="parcel_id")["generated_count"] == 1
    res = batch_fill(str(tpl), str(data), str(out), key_column="parcel_id", overwrite=True)
    assert res["generated_count"] == 1 and res["failed_count"] == 0
    assert sorted(p.name for p in out.iterdir()) == ["t_A.hwpx"]
    assert "번호: A" in text_of(out / "t_A.hwpx")


def test_batch_duplicate_keys_numbered(tmp_path: Path) -> None:
    tpl = _tpl(tmp_path / "t.hwpx")
    data = tmp_path / "d.csv"
    data.write_text("parcel_id\nA\nA\n", encoding="utf-8")
    out = tmp_path / "o"
    res = batch_fill(str(tpl), str(data), str(out), key_column="parcel_id")
    assert res["generated_count"] == 2
    assert sorted(p.name for p in out.iterdir()) == ["t_A.hwpx", "t_A_2.hwpx"]


# ------------------------------------------------------------- CLI
def test_cli_xref_and_audit(tmp_path: Path, capsys) -> None:
    h = statement_hwpx(tmp_path / "doc.hwpx")
    x = statement_xlsx(tmp_path / "s.xlsx")
    rc = cli_main(["xref", str(h), str(x)])
    data = json.loads(capsys.readouterr().out)
    assert rc == 1 and data["schema_version"] == "1.0" and data["matched"] is False
    rc = cli_main(["xref", str(h), str(x), "--sync", "--output", str(tmp_path / "sync.hwpx")])
    data = json.loads(capsys.readouterr().out)
    assert rc == 0 and data["sync"]["changes_applied"] == 5
    rc = cli_main(["audit", str(h)])
    data = json.loads(capsys.readouterr().out)
    assert data["schema_version"] == "1.0"
