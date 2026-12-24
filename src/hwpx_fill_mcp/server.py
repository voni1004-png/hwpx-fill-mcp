"""FastMCP stdio server for hwpx-fill-mcp."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .engine import (
    check_credits,
    extract_text_hwpx,
    fill_hwpx,
    inspect_hwpx,
    validate_hwpx,
)
from .presubmit import batch_fill, submission_audit, xref_excel

mcp = FastMCP("hwpx-fill-mcp")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
def hwpx_inspect(file_path: str) -> dict[str, Any]:
    """Inspect a KS X 6101 .hwpx template and list placeholders, repeating markers, tables, and BinData images.

    Detects {{placeholder}} keys even when Hancom Hangul splits them across multiple <hp:run>/<hp:t> XML nodes.
    Always call this first before hwpx_fill.
    """
    return inspect_hwpx(file_path)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
def hwpx_fill(
    template_path: str,
    output_path: str,
    values: dict[str, Any],
    tables: dict[str, list[dict[str, Any]]] | list[dict[str, Any]] | None = None,
    images: dict[str, str] | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """Losslessly fill a .hwpx template with values, dynamic table rows, and optional BinData image replacements.

    Preserves original formatting (charPrIDRef), headers, footers, merged cells, and KS X 6101 ZIP packing
    (mimetype first, ZIP_STORED). Never overwrites template_path.

    Args:
        template_path: Source .hwpx template path.
        output_path: Destination .hwpx path (must differ from template_path).
        values: Mapping of placeholder key -> string value (e.g. {"company_name": "ACME"}).
        tables: Optional dynamic row data as either {"items": [{"col": "val"}]} (by marker/index key)
            or [{"table_index": 0, "rows": [{"col": "val"}]}].
        images: Optional BinData replacement mapping {"image1": "/abs/path/logo.png"}.
        strict: If True, fail without writing output when any {{placeholder}} remains unresolved (default False).
    """
    return fill_hwpx(
        template_path=template_path,
        output_path=output_path,
        values=values,
        tables=tables,
        images=images,
        strict=strict,
    )


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
def hwpx_extract_text(
    file_path: str,
    format: Literal["markdown", "json"] = "markdown",
    include_tables: bool = True,
) -> dict[str, Any]:
    """Deterministically extract text, headers, footers, and tables from a .hwpx file as markdown or JSON."""
    return extract_text_hwpx(
        file_path=file_path,
        output_format=format,
        include_tables=include_tables,
    )


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
def hwpx_validate(file_path: str) -> dict[str, Any]:
    """Validate a .hwpx file against KS X 6101 packaging, XML, table integrity, BinData, and placeholder rules.

    Returns gate_passed (bool) and actionable fix_hint entries for any errors or warnings.
    """
    return validate_hwpx(file_path)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
def hwpx_xref_excel(
    hwpx_path: str,
    statement_path: str,
    sheet_name: str | None = None,
    sync: bool = False,
    output_path: str | None = None,
    tolerance: float = 0,
    check_body_totals: bool = True,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Cross-check quantities, unit prices, amounts and totals in an HWPX document against an XLSX/CSV statement.

    Finds tables headed by 품명/품목 + 수량/단가/금액 in both files, matches rows by item name, and reports
    XREF_VALUE_MISMATCH, XREF_TOTAL_MISMATCH, XREF_BODY_TOTAL_MISMATCH (labelled totals in body text),
    XREF_MISSING_IN_STATEMENT and XREF_MISSING_IN_HWPX. With sync=true, writes a NEW .hwpx copy
    (output_path) whose mismatched numbers are replaced by the statement values. Inputs are never modified.

    Args:
        hwpx_path: The .hwpx document to check.
        statement_path: The statement .xlsx/.xlsm/.csv (simple formulas such as =B2*C2 and =SUM(D2:D5) are evaluated).
        sheet_name: Optional sheet to use (default: every sheet that has a statement table).
        sync: Write a corrected copy using statement values (requires output_path).
        output_path: New .hwpx path for the synced copy (must differ from inputs).
        tolerance: Allowed absolute numeric difference (default 0).
        check_body_totals: Also compare labelled body totals such as "합계: 1,000,000원" (default True).
        overwrite: Allow replacing an existing output_path (never an input).
    """
    return xref_excel(
        hwpx_path=hwpx_path,
        statement_path=statement_path,
        sheet_name=sheet_name,
        sync=sync,
        output_path=output_path,
        tolerance=tolerance,
        check_body_totals=check_body_totals,
        overwrite=overwrite,
    )


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
def hwpx_submission_audit(
    file_path: str,
    masked_output_path: str | None = None,
    write_masked_copy: bool = False,
    detect_pii: bool = True,
    pii_types: list[str] | None = None,
    min_confidence: Literal["low", "medium", "high"] = "medium",
    tolerance: float = 0,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Pre-submission audit of an HWPX: KS X 6101 structure, table arithmetic, unreplaced fields, broken images, Korean PII.

    Checks 수량 x 단가 = 금액 per line and line sums = total row, leftover {{fields}} / ○○○ / ____ markers,
    missing or corrupt BinData images, and Korean personal information (resident/foreigner registration numbers,
    mobile/landline numbers, e-mail, bank accounts near 계좌/은행, card numbers, passport, driver licence,
    labelled birth dates). PII is reported only as masked previews. With write_masked_copy=true or
    masked_output_path, writes a NEW masked .hwpx copy and verifies it by re-opening it. Input is never modified.
    """
    return submission_audit(
        file_path=file_path,
        masked_output_path=masked_output_path,
        write_masked_copy=write_masked_copy,
        detect_pii=detect_pii,
        pii_types=pii_types,
        min_confidence=min_confidence,
        tolerance=tolerance,
        overwrite=overwrite,
    )


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
def hwpx_batch_fill(
    template_path: str,
    data_path: str,
    output_dir: str,
    filename_pattern: str | None = None,
    key_column: str | None = None,
    sheet_name: str | None = None,
    field_map: dict[str, str] | None = None,
    strict: bool = True,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Generate many .hwpx documents from one template: one file per CSV/XLSX row (parcel or facility ledgers).

    Data columns map to {{placeholder}} keys by header name (or via field_map {placeholder: column}).
    Output names: filename_pattern (e.g. "ledger_{parcel_id}.hwpx", {_row} = row number), or
    <template>_<key_column>.hwpx, or <template>_001.hwpx. Existing outputs are not replaced unless overwrite=true;
    the template and data files are never modified.
    """
    return batch_fill(
        template_path=template_path,
        data_path=data_path,
        output_dir=output_dir,
        filename_pattern=filename_pattern,
        key_column=key_column,
        sheet_name=sheet_name,
        field_map=field_map,
        strict=strict,
        overwrite=overwrite,
    )


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
def hwpx_check_credits() -> dict[str, Any]:
    """Check current execution mode (local free unlimited) and upcoming hosted batch/PDF conversion add-ons."""
    return check_credits()


def main() -> None:
    """Entry point for the hwpx-fill-mcp stdio MCP server."""
    mcp.run()


if __name__ == "__main__":
    main()
