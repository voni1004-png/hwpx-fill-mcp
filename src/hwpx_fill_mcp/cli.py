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
        description="Lossless KS X 6101 HWPX inspect, fill, extract, and validate CLI.",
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

        if args.command == "credits":
            res = check_credits()
            _print_json(res)
            return 0
    except Exception as exc:
        _print_json({"ok": False, "error": "CLI_ERROR", "message": str(exc)})
        return 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
