"""CLI interface for hwpx-fill-mcp."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .engine import (
    check_credits,
    extract_text_hwpx,
    fill_hwpx,
    inspect_hwpx,
    validate_hwpx,
)
from .presubmit import batch_fill, submission_audit, xref_excel


def _load_json_arg(raw: str | None) -> Any:
    if not raw:
        return None
    if raw.startswith("@"):
        return json.loads(Path(raw[1:]).read_text(encoding="utf-8"))
    p = Path(raw)
    if p.exists() and p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    return json.loads(raw)


def _print_json(data: dict[str, Any]) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hwpx-fill",
        description="Lossless KS X 6101 HWPX inspect, fill, extract, validate, statement cross-check, submission audit, and batch fill CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser("inspect", help="Inspect placeholders, tables, and images in a .hwpx file")
    p_inspect.add_argument("file_path", help="Path to .hwpx file")

    p_fill = sub.add_parser("fill", help="Fill a .hwpx template and write to output_path")
    p_fill.add_argument("template_path", help="Path to source .hwpx template")
    p_fill.add_argument("output_path", help="Path to output .hwpx file")
    p_fill.add_argument("--values", default="{}", help="JSON string or path to JSON file with placeholder values")
    p_fill.add_argument("--tables", default=None, help="JSON string or path to JSON file with table row data")
    p_fill.add_argument("--images", default=None, help="JSON string or path to JSON file mapping image ID -> path")
    p_fill.add_argument("--strict", action="store_true", help="Fail if any {{placeholder}} remains unresolved")

    p_extract = sub.add_parser("extract", help="Extract text and tables from a .hwpx file")
    p_extract.add_argument("file_path", help="Path to .hwpx file")
    p_extract.add_argument("--format", choices=["markdown", "json"], default="markdown")
    p_extract.add_argument("--no-tables", action="store_true", help="Exclude tables from output")

    p_validate = sub.add_parser("validate", help="Validate KS X 6101 structure and quality gate")
    p_validate.add_argument("file_path", help="Path to .hwpx file")

    p_x = sub.add_parser("xref", help="Cross-check HWPX quantities/prices/totals against an XLSX/CSV statement")
    p_x.add_argument("hwpx_path")
    p_x.add_argument("statement_path")
    p_x.add_argument("--sheet", default=None)
    p_x.add_argument("--sync", action="store_true", help="Write a corrected copy using statement values")
    p_x.add_argument("--output", default=None, help="New .hwpx path for the synced copy")
    p_x.add_argument("--tolerance", type=float, default=0)
    p_x.add_argument("--no-body-totals", action="store_true")
    p_x.add_argument("--overwrite", action="store_true")

    p_a = sub.add_parser("audit", help="Pre-submission audit (structure, arithmetic, unreplaced fields, images, PII)")
    p_a.add_argument("file_path")
    p_a.add_argument("--masked-output", default=None, help="Write a masked copy to this new .hwpx path")
    p_a.add_argument("--mask", action="store_true", help="Write a masked copy next to the input (*_masked.hwpx)")
    p_a.add_argument("--no-pii", action="store_true")
    p_a.add_argument("--pii-types", default=None, help="Comma-separated PII types")
    p_a.add_argument("--min-confidence", choices=["low", "medium", "high"], default="medium")
    p_a.add_argument("--tolerance", type=float, default=0)
    p_a.add_argument("--overwrite", action="store_true")

    p_b = sub.add_parser("batch", help="Generate one .hwpx per CSV/XLSX row from a template")
    p_b.add_argument("template_path")
    p_b.add_argument("data_path")
    p_b.add_argument("output_dir")
    p_b.add_argument("--filename-pattern", default=None)
    p_b.add_argument("--key-column", default=None)
    p_b.add_argument("--sheet", default=None)
    p_b.add_argument("--field-map", default=None, help="JSON object {placeholder: column}")
    p_b.add_argument("--no-strict", action="store_true")
    p_b.add_argument("--overwrite", action="store_true")

    sub.add_parser("credits", help="Check local mode / credits status")

    args = parser.parse_args(argv)

    try:
        if args.command == "inspect":
            res = inspect_hwpx(args.file_path)
            _print_json(res)
            return 0 if res.get("ok") else 1

        if args.command == "fill":
            values = _load_json_arg(args.values) or {}
            tables = _load_json_arg(args.tables)
            images = _load_json_arg(args.images)
            res = fill_hwpx(
                template_path=args.template_path,
                output_path=args.output_path,
                values=values,
                tables=tables,
                images=images,
                strict=args.strict,
            )
            _print_json(res)
            return 0 if res.get("ok") else 1

        if args.command == "extract":
            res = extract_text_hwpx(
                file_path=args.file_path,
                output_format=args.format,
                include_tables=not args.no_tables,
            )
            if args.format == "markdown" and res.get("ok"):
                print(res["content"])
            else:
                _print_json(res)
            return 0 if res.get("ok") else 1

        if args.command == "validate":
            res = validate_hwpx(args.file_path)
            _print_json(res)
            return 0 if (res.get("ok") and res.get("gate_passed")) else 1

        if args.command == "xref":
            res = xref_excel(args.hwpx_path, args.statement_path, sheet_name=args.sheet, sync=args.sync,
                             output_path=args.output, tolerance=args.tolerance,
                             check_body_totals=not args.no_body_totals, overwrite=args.overwrite)
            _print_json(res)
            if res.get("ok") and args.sync and "sync" in res:
                return 0  # synced copy written; remaining findings are listed in the JSON
            return 0 if (res.get("ok") and res.get("matched")) else 1

        if args.command == "audit":
            types = [t.strip() for t in args.pii_types.split(",") if t.strip()] if args.pii_types else None
            res = submission_audit(args.file_path, masked_output_path=args.masked_output, write_masked_copy=args.mask,
                                   detect_pii=not args.no_pii, pii_types=types, min_confidence=args.min_confidence,
                                   tolerance=args.tolerance, overwrite=args.overwrite)
            _print_json(res)
            return 0 if (res.get("ok") and res.get("gate_passed")) else 1

        if args.command == "batch":
            fmap = _load_json_arg(args.field_map)
            res = batch_fill(args.template_path, args.data_path, args.output_dir,
                             filename_pattern=args.filename_pattern, key_column=args.key_column,
                             sheet_name=args.sheet, field_map=fmap, strict=not args.no_strict,
                             overwrite=args.overwrite)
            _print_json(res)
            return 0 if (res.get("ok") and not res.get("failed_count")) else 1

        if args.command == "credits":
            res = check_credits()
            _print_json(res)
            return 0
    except Exception as exc:
        _print_json({"schema_version": "1.0", "ok": False, "error": {"code": "CLI_ERROR", "message": str(exc)},
                     "error_code": "CLI_ERROR", "next_step": "Check the command arguments (hwpx-fill --help) and retry."})
        return 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
