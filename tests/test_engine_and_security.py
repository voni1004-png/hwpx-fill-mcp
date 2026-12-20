"""Comprehensive tests for hwpx-fill-mcp engine, KS X 6101 round-trip, defects, and security."""

from __future__ import annotations

import os
import zipfile
from pathlib import Path

import pytest
from lxml import etree

from hwpx_fill_mcp.engine import (
    check_credits,
    extract_text_hwpx,
    fill_hwpx,
    inspect_hwpx,
    validate_hwpx,
)
from tests.fixtures import (
    TINY_JPG,
    build_bad_mimetype_hwpx,
    build_bad_table_hwpx,
    build_duplicate_entry_hwpx,
    build_valid_template,
    build_xxe_hwpx,
    build_zipbomb_hwpx,
)


def test_full_roundtrip_split_runs_dynamic_table_and_image_swap(tmp_path: Path) -> None:
    tpl = build_valid_template(tmp_path / "quote_tpl.hwpx")
    out = tmp_path / "quote_filled.hwpx"
    new_logo = tmp_path / "new_logo.jpg"
    new_logo.write_bytes(TINY_JPG)

    # 1. Inspect
    info = inspect_hwpx(str(tpl))
    assert info["ok"] is True
    assert info["has_header"] is True
    assert info["has_footer"] is True
    assert "company_name" in info["placeholders"]  # detected across 3 split hp:t runs!
    assert "header_title" in info["placeholders"]
    assert "footer_note" in info["placeholders"]
    assert "items" in info["repeating_markers"]
    assert len(info["tables"]) == 1
    assert info["tables"][0]["has_merged_cells"] is True
    assert len(info["images"]) == 1 and info["images"][0]["id"] == "logo1"

    # 2. Fill with 5 dynamic rows + Korean + XML special chars &<> + CRLF/control char + PNG->JPG swap
    rows = [
        {"item_name": f"산림조사 & 측량 #{i} <1차>", "qty": str(i), "price": f"{i * 1000000:,}원"}
        for i in range(1, 6)
    ]
    fill_res = fill_hwpx(
        template_path=str(tpl),
        output_path=str(out),
        values={
            "header_title": "2026-공공-001",
            "footer_note": "로아엔지니어링(주) <기밀 아님>",
            "doc_title": "2026년 용역 견적서\r\n(부가세 별도)\x07",
            "company_name": "테스트 & 파트너스 <주식회사>",
            "total_amount": "15,000,000원",
        },
        tables={"items": rows},
        images={"logo1": str(new_logo)},
        strict=True,
    )
    assert fill_res["ok"] is True
    assert fill_res["unresolved_placeholders"] == []
    assert fill_res["tables_filled"][0]["rows_written"] == 5
    assert fill_res["tables_filled"][0]["final_row_count"] == 7  # 1 header + 5 items + 1 total
    assert fill_res["images_replaced"][0]["new_href"] == "BinData/logo1.jpg"
    assert fill_res["images_replaced"][0]["media_type"] == "image/jpeg"

    # 3. Verify KS X 6101 low-level invariants
    with zipfile.ZipFile(out, "r") as zf:
        infos = zf.infolist()
        assert infos[0].filename == "mimetype"
        assert infos[0].compress_type == zipfile.ZIP_STORED
        assert zf.read("mimetype") == b"application/hwp+zip"
        assert "BinData/logo1.jpg" in zf.namelist()
        assert "BinData/logo1.png" not in zf.namelist()

        sec_root = etree.fromstring(zf.read("Contents/section0.xml"))
        # Verify split placeholder preserved first run's charPrIDRef="7"
        p2 = [e for e in sec_root.iter() if isinstance(e.tag, str) and e.tag.endswith("}p") and e.get("id") == "2"][0]
        runs_p2 = [c for c in p2 if isinstance(c.tag, str) and c.tag.endswith("}run")]
        assert runs_p2[0].get("charPrIDRef") == "7"
        # Modified paragraph p2 has linesegarray removed
        assert not any(c.tag.endswith("}linesegarray") for c in p2)
        # Untouched paragraph p3 keeps its linesegarray
        p3 = [e for e in sec_root.iter() if isinstance(e.tag, str) and e.tag.endswith("}p") and e.get("id") == "3"][0]
        assert any(c.tag.endswith("}linesegarray") for c in p3)

        # Verify table rowCnt=7 and cellAddr/@rowAddr == 0..6
        tbl = [e for e in sec_root.iter() if isinstance(e.tag, str) and e.tag.endswith("}tbl")][0]
        assert tbl.get("rowCnt") == "7"
        trs = [c for c in tbl if isinstance(c.tag, str) and c.tag.endswith("}tr")]
        assert len(trs) == 7
        for r_idx, tr in enumerate(trs):
            for tc in [c for c in tr if isinstance(c.tag, str) and c.tag.endswith("}tc")]:
                addr = [c for c in tc if isinstance(c.tag, str) and c.tag.endswith("}cellAddr")][0]
                assert int(addr.get("rowAddr")) == r_idx

    # 4. Extract text (markdown + json)
    md_res = extract_text_hwpx(str(out), output_format="markdown")
    assert md_res["ok"] is True
    assert "테스트 & 파트너스 <주식회사>" in md_res["content"]
    assert "산림조사 & 측량 #5 <1차>" in md_res["content"]
    assert "2026-공공-001" in md_res["content"]
    assert "15,000,000원" in md_res["content"]

    json_res = extract_text_hwpx(str(out), output_format="json")
    assert json_res["ok"] is True
    assert len(json_res["sections"][0]["tables"][0]) == 7

    # 5. Validate gate passes with 0 errors
    val_res = validate_hwpx(str(out))
    assert val_res["ok"] is True
    assert val_res["gate_passed"] is True
    assert val_res["error_count"] == 0


def test_strict_mode_blocks_unresolved_placeholders(tmp_path: Path) -> None:
    tpl = build_valid_template(tmp_path / "tpl.hwpx")
    out = tmp_path / "out.hwpx"
    res = fill_hwpx(str(tpl), str(out), values={"doc_title": "부분만 채움"}, strict=True)
    assert res["ok"] is False
    assert res["error"] == "UNRESOLVED_PLACEHOLDERS"
    assert "company_name" in res["unresolved_placeholders"]
    assert not out.exists()


def test_defective_fixtures_caught_by_validate(tmp_path: Path) -> None:
    # 1. Bad mimetype order & compression + unresolved placeholders
    bad_mime = build_bad_mimetype_hwpx(tmp_path / "bad_mime.hwpx")
    v1 = validate_hwpx(str(bad_mime))
    codes1 = {i["code"] for i in v1["issues"]}
    assert v1["gate_passed"] is False
    assert "INVALID_MIMETYPE_ORDER" in codes1
    assert "INVALID_MIMETYPE_COMPRESSION" in codes1
    assert "UNRESOLVED_PLACEHOLDER" in codes1
    assert all(i["fix_hint"] for i in v1["issues"])

    # 2. Bad rowCnt & cellAddr
    bad_tbl = build_bad_table_hwpx(tmp_path / "bad_tbl.hwpx")
    v2 = validate_hwpx(str(bad_tbl))
    codes2 = {i["code"] for i in v2["issues"]}
    assert v2["gate_passed"] is False
    assert "TABLE_ROWCNT_MISMATCH" in codes2
    assert "CELL_ADDR_MISMATCH" in codes2


def test_security_guards_xxe_zipbomb_duplicate_traversal_symlink_and_allowed_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. XXE UTF-8
    xxe1 = build_xxe_hwpx(tmp_path / "xxe_utf8.hwpx", utf16=False)
    r1 = inspect_hwpx(str(xxe1))
    assert r1["ok"] is False and "XXE_FORBIDDEN" in r1["message"]
    v1 = validate_hwpx(str(xxe1))
    assert v1["gate_passed"] is False and any(i["code"] == "XXE_FORBIDDEN" for i in v1["issues"])

    # 2. XXE UTF-16-LE
    xxe2 = build_xxe_hwpx(tmp_path / "xxe_utf16.hwpx", utf16=True)
    v2 = validate_hwpx(str(xxe2))
    assert v2["gate_passed"] is False and any(i["code"] == "XXE_FORBIDDEN" for i in v2["issues"])

    # 3. Zip bomb (>100x compression ratio)
    bomb = build_zipbomb_hwpx(tmp_path / "bomb.hwpx")
    r_bomb = inspect_hwpx(str(bomb))
    assert r_bomb["ok"] is False and r_bomb["error"] == "ZIP_BOMB_RATIO"

    # 4. Duplicate ZIP entry smuggling
    dup = build_duplicate_entry_hwpx(tmp_path / "dup.hwpx")
    r_dup = inspect_hwpx(str(dup))
    assert r_dup["ok"] is False and r_dup["error"] == "ZIP_DUPLICATE_ENTRY"

    # 5. Path traversal, URL, UNC, non-.hwpx extension, symlink
    assert inspect_hwpx("../secret.hwpx")["error"] == "PATH_TRAVERSAL"
    assert inspect_hwpx("https://evil.example/a.hwpx")["error"] == "URL_PATH_FORBIDDEN"
    assert inspect_hwpx("\\\\server\\share\\a.hwpx")["error"] == "UNC_PATH_FORBIDDEN"
    assert inspect_hwpx(str(tmp_path / "etc_passwd.txt"))["error"] == "INVALID_EXTENSION"

    tpl = build_valid_template(tmp_path / "real.hwpx")
    sym = tmp_path / "link.hwpx"
    os.symlink(tpl, sym)
    assert inspect_hwpx(str(sym))["error"] == "SYMLINK_FORBIDDEN"

    # 6. HWPX_ALLOWED_DIRS confinement
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    monkeypatch.setenv("HWPX_ALLOWED_DIRS", str(allowed))
    assert inspect_hwpx(str(tpl))["error"] == "PATH_OUTSIDE_ALLOWED_DIRS"

    # 7. Credits check
    cred = check_credits()
    assert cred["ok"] is True and cred["mode"] == "local_free"


def test_cell_overflow_risk_warning(tmp_path: Path) -> None:
    tpl = build_valid_template(tmp_path / "ov_tpl.hwpx")
    out = tmp_path / "ov_out.hwpx"
    res = fill_hwpx(
        template_path=str(tpl),
        output_path=str(out),
        values={
            "header_title": "OV-1",
            "footer_note": "OK",
            "doc_title": "Overflow Test",
            "company_name": "테스트",
            "total_amount": "1,000원",
        },
        tables={
            "items": [
                {
                    "item_name": "매우 긴 품목 설명 텍스트가 좁은 고정폭 셀에 들어가 넘침 경고를 발생시키는지 실측 검증하는 문장입니다 반복반복반복반복반복반복",
                    "qty": "9999999999999999999999999999999999999999",
                    "price": "1,000원",
                }
            ]
        },
        strict=True,
    )
    assert res["ok"] is True
    val = validate_hwpx(str(out))
    assert val["gate_passed"] is True
    assert val["warning_count"] >= 1
    assert any(i["code"] == "CELL_OVERFLOW_RISK" for i in val["issues"])
