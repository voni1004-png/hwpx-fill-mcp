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


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
def hwpx_check_credits() -> dict[str, Any]:
    """Check current execution mode (local free unlimited) and upcoming hosted batch/PDF conversion add-ons."""
    return check_credits()


def main() -> None:
    """Entry point for the hwpx-fill-mcp stdio MCP server."""
    mcp.run()


if __name__ == "__main__":
    main()
