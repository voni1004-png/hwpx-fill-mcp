"""Ground-truth tests for hwpx_xref_excel, hwpx_submission_audit and hwpx_batch_fill (synthetic files only)."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from hwpx_fill_mcp.engine import extract_text_hwpx, validate_hwpx
from hwpx_fill_mcp.presubmit import batch_fill, submission_audit, xref_excel
from tests.fixtures import TINY_PNG
from tests.synth import BODY_TOTAL, HWPX_ROWS, build_hwpx, para, picture, statement_hwpx, statement_xlsx, table


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def codes(res: dict) -> list[str]:
    return [f["code"] for f in res["findings"]]


def text_of(p: Path) -> str:
    return extract_text_hwpx(str(p), output_format="markdown")["content"]


# ------------------------------------------------------------------ xref
def test_xref_exact_findings(tmp_path: Path) -> None:
    h = statement_hwpx(tmp_path / "doc.hwpx")
    x = statement_xlsx(tmp_path / "stmt.xlsx")
    h0, x0 = sha(h), sha(x)
    res = xref_excel(str(h), str(x))
    assert res["ok"] and res["schema_version"] == "1.0"
    assert res["matched"] is False
    got = [(f["code"], f.get("item"), f.get("field"), f.get("hwpx_value"), f.get("statement_value")) for f in res["findings"]]
    assert got == [
        ("XREF_VALUE_MISMATCH", "숲가꾸기 설계", "amount", 140000, 150000),
        ("XREF_VALUE_MISMATCH", "목재휀스", "qty", 10, 12),
        ("XREF_VALUE_MISMATCH", "목재휀스", "amount", 200000, 240000),
        ("XREF_MISSING_IN_STATEMENT", "운반", None, None, None),
        ("XREF_TOTAL_MISMATCH", None, "amount", 570000, 620000),
        ("XREF_MISSING_IN_HWPX", "표지판 설치", None, None, None),
        ("XREF_BODY_TOTAL_MISMATCH", None, None, 570000, 620000),
    ]
    assert res["summary"]["items_matched"] == 3
    assert res["summary"]["error_count"] == 5 and res["summary"]["warning_count"] == 2
    assert (sha(h), sha(x)) == (h0, x0)
    assert res["inputs_unchanged"] is True
    assert "sync=true" in res["next_step"]


def test_xref_identical_matches(tmp_path: Path) -> None:
    import openpyxl
    h = build_hwpx(tmp_path / "same.hwpx", [table([
        ["품명", "수량", "단가", "금액"],
        ["경계측량", "2", "100,000", "200,000"],
        ["합계", "2", "", "200,000"],
    ])])
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in [["품명", "수량", "단가", "금액"], ["경계측량", 2, 100000, 200000], ["합계", 2, None, 200000]]:
        ws.append(r)
    x = tmp_path / "same.xlsx"
    wb.save(x)
    res = xref_excel(str(h), str(x))
    assert res["matched"] is True and res["findings"] == []


def test_xref_sync_writes_copy_and_reconciles(tmp_path: Path) -> None:
    h = statement_hwpx(tmp_path / "doc.hwpx")
    x = statement_xlsx(tmp_path / "stmt.xlsx")
    h0, x0 = sha(h), sha(x)
    out = tmp_path / "doc_synced.hwpx"
    res = xref_excel(str(h), str(x), sync=True, output_path=str(out))
    assert res["ok"] and out.exists()
    assert res["sync"]["changes_applied"] == 5
    assert all(f["synced"] for f in res["findings"] if f["code"] in ("XREF_VALUE_MISMATCH", "XREF_TOTAL_MISMATCH", "XREF_BODY_TOTAL_MISMATCH"))
    assert (sha(h), sha(x)) == (h0, x0)
    again = xref_excel(str(out), str(x))
    assert codes(again) == ["XREF_MISSING_IN_STATEMENT", "XREF_MISSING_IN_HWPX"]
    t = text_of(out)
    assert "합계: 620,000원" in t and "| 목재휀스 | H1.2 | 12 | 20,000 | 240,000 |" in t
    assert validate_hwpx(str(out))["gate_passed"] is True
    with zipfile.ZipFile(out) as zf:
        assert zf.infolist()[0].filename == "mimetype" and zf.infolist()[0].compress_type == zipfile.ZIP_STORED


def test_xref_sync_never_overwrites_inputs_or_existing(tmp_path: Path) -> None:
    h = statement_hwpx(tmp_path / "doc.hwpx")
    x = statement_xlsx(tmp_path / "stmt.xlsx")
    h0 = sha(h)
    r1 = xref_excel(str(h), str(x), sync=True, output_path=str(h))
    assert r1["ok"] is False and r1["error_code"] == "WOULD_OVERWRITE_SOURCE"
    assert sha(h) == h0
    existing = tmp_path / "exists.hwpx"
    existing.write_bytes(b"keep")
    r2 = xref_excel(str(h), str(x), sync=True, output_path=str(existing))
    assert r2["ok"] is False and r2["error_code"] == "OUTPUT_EXISTS" and existing.read_bytes() == b"keep"
    r3 = xref_excel(str(h), str(x), sync=True)
    assert r3["ok"] is False and r3["error_code"] == "OUTPUT_REQUIRED"
    r4 = xref_excel(str(h), str(x), sync=True, output_path=str(existing), overwrite=True)
    assert r4["ok"] is True


def test_xref_csv_statement_and_tolerance(tmp_path: Path) -> None:
    h = statement_hwpx(tmp_path / "doc.hwpx")
    c = tmp_path / "stmt.csv"
    c.write_text("품명,규격,수량,단가,금액\n경계측량,1식,2,100000,200000\n숲가꾸기 설계,1ha,3,50000,150000\n"
                 "목재휀스,H1.2,12,20000,240000\n표지판 설치,1식,1,30000,30000\n합계,,,,620000\n", encoding="cp949")
    res = xref_excel(str(h), str(c))
    assert res["summary"]["error_count"] == 5
    res2 = xref_excel(str(h), str(c), tolerance=10000)
    # tolerance 10,000 hides the 10,000 amount diff and the qty diff of 2
    assert "XREF_VALUE_MISMATCH" in codes(res2)
    assert sum(1 for f in res2["findings"] if f["code"] == "XREF_VALUE_MISMATCH") == 1


def test_xref_errors(tmp_path: Path) -> None:
    h = statement_hwpx(tmp_path / "doc.hwpx")
    r = xref_excel(str(h), str(tmp_path / "nope.xlsx"))
    assert r["ok"] is False and r["error_code"] == "FILE_NOT_FOUND" and r["schema_version"] == "1.0" and r["next_step"]
    plain = build_hwpx(tmp_path / "plain.hwpx", [para("표 없음")])
    x = statement_xlsx(tmp_path / "stmt.xlsx")
    r2 = xref_excel(str(plain), str(x))
    assert r2["error_code"] == "NO_HWPX_TABLE"


# ------------------------------------------------------------------ submission audit
FAKE_RRN = "000101-3000000"
FAKE_PHONE = "010-0000-0000"
FAKE_EMAIL = "tester@example.invalid"
FAKE_ACCT = "000-0000-0000-00"


def audit_doc(dest: Path) -> Path:
    rows = [
        ["품명", "수량", "단가", "금액"],
        ["경계측량", "2", "100,000", "200,000"],
        ["설계", "3", "50,000", "140,000"],
        ["합계", "5", "", "340,000"],
    ]
    body = [
        para("담당자: {{manager_name}} / 확인: ○○○"),
        para(["주민등록번호: 000101-", "3000000"]),   # split across runs
        para("연락처 " + FAKE_PHONE + ", 이메일 " + FAKE_EMAIL),
        para("입금 계좌 농협 " + FAKE_ACCT),
        table(rows),
        picture("logo1"),
        picture("missing1"),
    ]
    return build_hwpx(dest, body, images={"BinData/logo1.png": TINY_PNG, "BinData/broken.png": b"not an image"},
                      manifest_extra={"logo1": "BinData/logo1.png", "broken": "BinData/broken.png",
                                      "missing1": "BinData/missing1.png"})


def test_audit_exact_findings(tmp_path: Path) -> None:
    h = audit_doc(tmp_path / "audit.hwpx")
    h0 = sha(h)
    res = submission_audit(str(h))
    assert res["ok"] and res["gate_passed"] is False
    got = sorted((f["code"], f.get("pii_type", "")) for f in res["findings"])
    assert got == sorted([
        ("MISSING_BINDATA", ""),
        ("MISSING_BINDATA", ""),
        ("BROKEN_IMAGE", ""),
        ("TABLE_LINE_AMOUNT_MISMATCH", ""),
        ("UNREPLACED_FIELD", ""),
        ("BLANK_MARKER", ""),
        ("PII_DETECTED", "kr_rrn"),
        ("PII_DETECTED", "kr_mobile"),
        ("PII_DETECTED", "email"),
        ("PII_DETECTED", "kr_bank_account"),
    ]), got
    blob = json.dumps(res, ensure_ascii=False)
    for raw in (FAKE_RRN, FAKE_PHONE, FAKE_EMAIL, FAKE_ACCT, "3000000"):
        assert raw not in blob, raw
    assert sha(h) == h0 and res["input_unchanged"] is True
    assert res["summary"]["pii_findings"] == 4


def test_audit_sum_mismatch_and_clean_doc(tmp_path: Path) -> None:
    bad = build_hwpx(tmp_path / "sum.hwpx", [table([
        ["품명", "수량", "단가", "금액"],
        ["A", "1", "1,000", "1,000"],
        ["B", "2", "1,000", "2,000"],
        ["합계", "3", "", "3,500"],
    ])])
    res = submission_audit(str(bad))
    assert codes(res) == ["TABLE_SUM_MISMATCH"]
    f = res["findings"][0]
    assert f["expected"] == 3000 and f["actual"] == 3500
    good = build_hwpx(tmp_path / "good.hwpx", [para("정상 문서입니다."), table([
        ["품명", "수량", "단가", "금액"],
        ["A", "1", "1,000", "1,000"],
        ["합계", "1", "", "1,000"],
    ])])
    ok = submission_audit(str(good))
    assert ok["gate_passed"] is True and ok["findings"] == []


def test_audit_masked_copy_verified_by_reopening(tmp_path: Path) -> None:
    h = audit_doc(tmp_path / "audit.hwpx")
    h0 = sha(h)
    out = tmp_path / "audit_masked.hwpx"
    res = submission_audit(str(h), masked_output_path=str(out))
    assert res["ok"] and out.exists()
    mc = res["masked_copy"]
    assert mc["masked_count"] == 4 and mc["verified_clean"] is True
    t = text_of(out)
    for raw in (FAKE_RRN, "000101-3000000", FAKE_PHONE, FAKE_EMAIL, FAKE_ACCT):
        assert raw not in t, raw
    assert "******-*******" in t and "010-****-****" in t
    again = submission_audit(str(out))
    assert again["summary"]["pii_findings"] == 0
    assert sha(h) == h0
    # default name
    res2 = submission_audit(str(h), write_masked_copy=True)
    assert Path(res2["masked_copy"]["output_path"]).name == "audit_masked_2.hwpx"
    r3 = submission_audit(str(h), masked_output_path=str(h))
    assert r3["ok"] is False and r3["error_code"] == "WOULD_OVERWRITE_SOURCE"


def test_audit_no_false_pii_on_amounts_and_dates(tmp_path: Path) -> None:
    h = build_hwpx(tmp_path / "nums.hwpx", [para("작성일 2026.12.24, 문서번호 2026-0012"), table([
        ["품명", "수량", "단가", "금액"],
        ["A", "1", "1,234,567", "1,234,567"],
        ["합계", "1", "", "1,234,567"],
    ])])
    res = submission_audit(str(h))
    assert res["summary"]["pii_findings"] == 0, res["findings"]


def test_audit_business_number_opt_in(tmp_path: Path) -> None:
    h = build_hwpx(tmp_path / "brn.hwpx", [para("사업자등록번호 000-00-00000")])
    assert submission_audit(str(h))["summary"]["pii_findings"] == 0


# ------------------------------------------------------------------ batch fill
def ledger_template(dest: Path) -> Path:
    return build_hwpx(dest, [
        para("필지 조서 (합성 서식)"),
        para(["필지번호: {{parcel_", "id}}"]),
        table([["소재지", "{{location}}"], ["면적(㎡)", "{{area}}"], ["소유 구분", "{{owner_type}}"]]),
    ])


def test_batch_fill_csv_rows(tmp_path: Path) -> None:
    tpl = ledger_template(tmp_path / "ledger.hwpx")
    data = tmp_path / "parcels.csv"
    data.write_text("parcel_id,location,area,owner_type\nP-001,합성리 1,1200,사유\nP-002,합성리 2,830.5,국유\nP-003,합성리 3,45,공유\n",
                    encoding="utf-8-sig")
    t0, d0 = sha(tpl), sha(data)
    out = tmp_path / "out"
    res = batch_fill(str(tpl), str(data), str(out), filename_pattern="ledger_{parcel_id}.hwpx")
    assert res["ok"] and res["generated_count"] == 3 and res["failed_count"] == 0, res
    names = sorted(p.name for p in out.iterdir())
    assert names == ["ledger_P-001.hwpx", "ledger_P-002.hwpx", "ledger_P-003.hwpx"]
    t2 = text_of(out / "ledger_P-002.hwpx")
    assert "필지번호: P-002" in t2 and "합성리 2" in t2 and "830.5" in t2 and "국유" in t2
    assert "{{" not in t2
    assert validate_hwpx(str(out / "ledger_P-002.hwpx"))["gate_passed"] is True
    assert (sha(tpl), sha(data)) == (t0, d0) and res["inputs_unchanged"] is True
    # rerun without overwrite fails each row, files untouched
    before = {p.name: sha(p) for p in out.iterdir()}
    res2 = batch_fill(str(tpl), str(data), str(out), filename_pattern="ledger_{parcel_id}.hwpx")
    assert res2["generated_count"] == 0 and res2["failed_count"] == 3
    assert {f["error"] for f in res2["failures"]} == {"OUTPUT_EXISTS"}
    assert {p.name: sha(p) for p in out.iterdir()} == before


def test_batch_fill_xlsx_key_column_and_field_map(tmp_path: Path) -> None:
    import openpyxl
    tpl = ledger_template(tmp_path / "ledger.hwpx")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["시설번호", "위치", "면적", "구분"])
    ws.append(["F-01", "합성동 1", 10, "벤치"])
    ws.append(["F-02", "합성동 2", 20, "쉼터"])
    x = tmp_path / "fac.xlsx"
    wb.save(x)
    out = tmp_path / "o2"
    res = batch_fill(str(tpl), str(x), str(out), key_column="시설번호",
                     field_map={"parcel_id": "시설번호", "location": "위치", "area": "면적", "owner_type": "구분"})
    assert res["generated_count"] == 2, res
    assert sorted(p.name for p in out.iterdir()) == ["ledger_F-01.hwpx", "ledger_F-02.hwpx"]
    assert "쉼터" in text_of(out / "ledger_F-02.hwpx")


def test_batch_fill_missing_column_strict(tmp_path: Path) -> None:
    tpl = ledger_template(tmp_path / "ledger.hwpx")
    data = tmp_path / "p.csv"
    data.write_text("parcel_id,location,area\nP-001,합성리 1,10\n", encoding="utf-8")
    out = tmp_path / "o3"
    res = batch_fill(str(tpl), str(data), str(out))
    assert res["missing_columns"] == ["owner_type"]
    assert res["generated_count"] == 0 and res["failures"][0]["error"] == "UNRESOLVED_PLACEHOLDERS"
    assert not list(out.glob("*.hwpx"))
    res2 = batch_fill(str(tpl), str(data), str(out), strict=False)
    assert res2["generated_count"] == 1
    assert "{{owner_type}}" in text_of(out / "ledger_001.hwpx")


def test_batch_fill_path_safety(tmp_path: Path) -> None:
    tpl = ledger_template(tmp_path / "ledger.hwpx")
    data = tmp_path / "p.csv"
    data.write_text("parcel_id,location,area,owner_type\n../../evil,a,1,b\n", encoding="utf-8")
    out = tmp_path / "o4"
    res = batch_fill(str(tpl), str(data), str(out), filename_pattern="{parcel_id}.hwpx")
    assert res["generated_count"] == 1
    files = list(out.iterdir())
    assert len(files) == 1 and files[0].parent == out
    assert not (tmp_path.parent / "evil.hwpx").exists()
    bad = batch_fill(str(tpl), str(data), str(out), filename_pattern="../{parcel_id}.hwpx")
    assert bad["ok"] is False and bad["error_code"] == "INVALID_ARGUMENT"
    bad2 = batch_fill(str(tpl), str(data), str(out), key_column="nope")
    assert bad2["error_code"] == "KEY_COLUMN_NOT_FOUND"
