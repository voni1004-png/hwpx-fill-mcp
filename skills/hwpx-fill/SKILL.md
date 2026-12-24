---
name: hwpx-fill
description: Losslessly inspect, fill, extract text from, and validate Korean HWPX (KS X 6101) documents, cross-check them against XLSX statements, audit before submission, mask personal information, and batch-generate ledgers using hwpx-fill-mcp without breaking original styles, tables, headers, or footers.
---

## Install / run

- MCP server (stdio), instant from GitHub: `uvx --from git+https://github.com/voni1004-png/hwpx-fill-mcp.git hwpx-fill-mcp`
- CLI: `uvx --from git+https://github.com/voni1004-png/hwpx-fill-mcp.git hwpx-fill --help`
- After PyPI release: `uvx hwpx-fill-mcp`

# HWPX-Fill Agent Skill

Use `hwpx-fill-mcp` whenever you need to read, populate, or quality-check Korean public-sector or enterprise `.hwpx` (KS X 6101) documents such as quotations, proposals, official forms, and reports.

## When to Use This Skill

- Reading `.hwpx` tables, headers, footers, and body text deterministically.
- Filling `{{placeholder}}` variables in a `.hwpx` template while preserving original Hancom Hangul fonts, styles (`charPrIDRef`), headers, footers, and merged cells.
- Dynamically cloning table rows for line items (quotes, schedules, budgets) with automatic `rowCnt`, `cellAddr`, and `rowSpan` recalculation.
- Validating a `.hwpx` deliverable before handing it to a user or external system.

## Mandatory 4-Step Workflow

Always follow this exact sequence:

1. **Inspect (`hwpx_inspect`)**
   - Call `hwpx_inspect(file_path=template_path)` first.
   - Read `placeholders`, `repeating_markers`, `tables` (index, `marker`, `placeholder_keys`), and `images` (slot IDs).
   - Never guess placeholder names or table indices.

2. **Fill (`hwpx_fill`)**
   - Call `hwpx_fill(template_path, output_path, values, tables=..., images=..., strict=True)`.
   - Payload examples: `tables={"items": [{"item_name": "A", "qty": "1"}]}` (or `[{"table_index": 0, "rows": [...]}]`), `images={"logo1": "/abs/path/logo.png"}`. Setting `strict=True` prevents writing partial output if any `{{key}}` is missing.
   - Always pass a **new** `output_path` (never overwrite `template_path`).
   - Pass `""` explicitly for intentionally blank fields so `strict=True` and `hwpx_validate` do not flag `UNRESOLVED_PLACEHOLDER`.

3. **Extract & Verify Semantics (`hwpx_extract_text`)**
   - Call `hwpx_extract_text(file_path=output_path, format="markdown")` to verify numbers, Korean strings, XML-escaped characters (`&`, `<`, `>`), headers/footers, and cloned table rows.

4. **Validate Gate (`hwpx_validate`)**
   - Call `hwpx_validate(file_path=output_path)`.
   - Only report success when `gate_passed` is `true`.
   - If `gate_passed` is `false`, read each issue's `code` and `fix_hint`, fix the input payload, and re-run `hwpx_fill` from the original template.

## Common Pitfalls to Avoid

- **Legacy `.hwp` files:** Only KS X 6101 `.hwpx` (ZIP+XML) is supported. Legacy binary `.hwp` files must be converted to `.hwpx` first.
- **Split XML runs:** You do not need to manually edit XML when Hangul splits `{{co` + `mpany}}` across runs — `hwpx_inspect` and `hwpx_fill` merge them automatically while keeping the first run's `charPrIDRef`.
- **Image formats:** Use PNG, JPEG, GIF, or BMP when replacing `BinData` images for Hancom Office compatibility.
- **Skipping validation:** Never skip `hwpx_validate` after `hwpx_fill`.

## Pre-submission Workflow (v0.2.0)

1. **Cross-check the statement (`hwpx_xref_excel`)**
   - Call `hwpx_xref_excel(hwpx_path, statement_path)`. If `matched` is `false`, read `findings` (`code`, `location`, `hwpx_value`, `statement_value`).
   - To correct numbers from the statement, call again with `sync=true` and a new `output_path`, then re-run the cross-check on the copy. Missing items must be fixed manually.
2. **Audit before submission (`hwpx_submission_audit`)**
   - Call `hwpx_submission_audit(file_path)`. `gate_passed` is `true` only when there are no errors.
   - If `PII_DETECTED` appears, call again with `write_masked_copy=true` (or `masked_output_path`), check `masked_copy.verified_clean`, and review the copy: names and addresses are not detected automatically.
3. **Batch ledgers (`hwpx_batch_fill`)**
   - Call `hwpx_inspect` on the template to learn placeholder keys; make sure the CSV/XLSX headers match them (or pass `field_map`).
   - Call `hwpx_batch_fill(template_path, data_path, output_dir, filename_pattern="ledger_{parcel_id}.hwpx")`, then audit a sample of outputs.

All v0.2.0 results include `schema_version`, `error.code`/`error_code` on failure, and `next_step`. Inputs are never modified.
