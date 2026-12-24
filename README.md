<!-- mcp-name: io.github.voni1004-png/hwpx-fill-mcp -->
# hwpx-fill-mcp

[![HWPX-Fill MCP on Glama](https://glama.ai/mcp/servers/voni1004-png/hwpx-fill-mcp/badges/score.svg)](https://glama.ai/mcp/servers/voni1004-png/hwpx-fill-mcp)

**Lossless KS X 6101 HWPX MCP Server & CLI for AI Agents — filling, statement cross-check, pre-submission audit, PII masking, and batch generation.**

Read, fill, dynamically clone table rows, replace embedded images, and structurally validate Korean `.hwpx` documents **without breaking original Hancom Hangul formatting, styles, merged cells, headers, or footers**.

## For AI Agents (Instant Run via GitHub)

PyPI publication is pending, so run the server straight from GitHub (requires [`uv`](https://docs.astral.sh/uv/)):

```bash
# MCP server over stdio (works now, no PyPI needed)
uvx --from git+https://github.com/voni1004-png/hwpx-fill-mcp.git hwpx-fill-mcp

# CLI
uvx --from git+https://github.com/voni1004-png/hwpx-fill-mcp.git hwpx-fill --help
```

MCP client config (Cursor / Claude Desktop / Claude Code):

```json
{
  "mcpServers": {
    "hwpx-fill": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/voni1004-png/hwpx-fill-mcp.git", "hwpx-fill-mcp"]
    }
  }
}
```

After the PyPI release: `uvx hwpx-fill-mcp`. Machine-readable metadata: [`llms.txt`](llms.txt), [`server.json`](server.json) (registry name `io.github.voni1004-png/hwpx-fill-mcp`), [`smithery.yaml`](smithery.yaml), [`mcp.json`](mcp.json), Agent Skill [`skills/hwpx-fill/SKILL.md`](skills/hwpx-fill/SKILL.md).

## Why hwpx-fill-mcp?

Korean public-sector and enterprise forms use **HWPX (KS X 6101)**. Naive string replacement breaks HWPX files because:
- Hancom Hangul frequently splits `{{company_name}}` across multiple `<hp:run>/<hp:t>` nodes.
- Cloning table rows without recalculating `<hp:tbl rowCnt>`, `<hp:cellAddr rowAddr>`, and vertical `rowSpan` corrupts tables.
- Leaving stale `<hp:linesegarray>` caches causes overlapping or clipped text.
- Packing `mimetype` compressed or not as ZIP entry #0 fails KS X 6101 validation.

`hwpx-fill-mcp` handles all of these deterministically in pure Python + `lxml`, with strict security guards (XXE, Zip-bomb, Zip-slip, path traversal, symlink, and `HWPX_ALLOWED_DIRS` confinement).

## MCP Tools (8)

| Tool | Purpose |
|---|---|
| `hwpx_inspect` | Detect `{{placeholders}}` (including split `<hp:t>` runs), `{{#markers}}`, table schemas, headers/footers, and `BinData` images. |
| `hwpx_fill` | Losslessly fill placeholders, dynamically clone table rows, replace images, drop stale `linesegarray`, and write atomic KS X 6101 ZIPs. |
| `hwpx_extract_text` | Extract headers, body paragraphs, tables, and footers as Markdown or JSON. |
| `hwpx_validate` | Pre-delivery quality gate checking `mimetype` order/storage, required parts, XML well-formedness, unresolved placeholders, `rowCnt`/`cellAddr`, `BinData`, and `CELL_OVERFLOW_RISK` with `fix_hint`. |
| `hwpx_check_credits` | Local unlimited free mode status and hosted add-ons roadmap. |
| `hwpx_xref_excel` | Cross-check HWPX quantities, unit prices, amounts and totals against an XLSX/CSV statement; optional synced copy. |
| `hwpx_submission_audit` | Pre-submission audit: KS X 6101, table arithmetic, unreplaced fields, broken images, Korean PII detection and masked copy. |
| `hwpx_batch_fill` | Generate one `.hwpx` per CSV/XLSX row from a template. |

## v0.2.0: Pre-submission cross-check, audit, and batch generation

hwpx-fill-mcp complements general HWPX converters and form fillers: it checks a finished `.hwpx` **before submission** against its spreadsheet statement, audits structure, arithmetic and personal information, and generates ledgers in bulk.

| Tool | Purpose |
|---|---|
| `hwpx_xref_excel` | Cross-check 수량 / 단가 / 금액 and totals in HWPX tables and labelled body totals (e.g. "합계: 1,000,000원") against an `.xlsx`/`.csv` statement. Reports `XREF_VALUE_MISMATCH`, `XREF_TOTAL_MISMATCH`, `XREF_BODY_TOTAL_MISMATCH`, `XREF_MISSING_IN_STATEMENT`, `XREF_MISSING_IN_HWPX`. `sync=true` writes a **new** corrected `.hwpx` copy using the statement values. |
| `hwpx_submission_audit` | KS X 6101 structure + table arithmetic (수량 x 단가 = 금액, line sum = 합계) + unreplaced fields (`{{...}}`, `{...}`, `${...}`, `<<...>>`, `[[...]]`, ○○○, ____) + missing/corrupt images + Korean personal-information detection (resident/foreigner numbers, phone, e-mail, bank account near 계좌/은행, card, passport, driver licence, labelled birth date). PII is reported only as masked previews; `write_masked_copy=true` writes a **new** masked copy and verifies it by re-opening it. |
| `hwpx_batch_fill` | Generate one `.hwpx` per CSV/XLSX row from a `{{placeholder}}` template (parcel / facility ledgers). Columns map to placeholders by header name or `field_map`. |

All three return machine-friendly JSON with `schema_version`, `ok`, `error.code` / `error_code` on failure, and a `next_step` hint. Input files are never modified, and existing outputs are not replaced unless `overwrite=true`.

![Before/After: statement cross-check and synced copy](docs/demo/before_after.png)

Synthetic demo files and results: [`docs/demo/`](docs/demo/) (`demo_summary.json`).

### CLI for the new tools

```bash
# Cross-check, then write a corrected copy
hwpx-fill xref doc.hwpx statement.xlsx
hwpx-fill xref doc.hwpx statement.xlsx --sync --output doc_synced.hwpx

# Pre-submission audit, with a masked copy
hwpx-fill audit doc.hwpx
hwpx-fill audit doc.hwpx --mask

# One document per row
hwpx-fill batch ledger_template.hwpx parcels.csv out_dir --filename-pattern "ledger_{parcel_id}.hwpx"
```

Exit codes: `xref` returns 1 when anything differs (with `--sync`, 0 when the synced copy was written), `audit` returns 1 when `gate_passed` is false, `batch` returns 1 when any row failed.

### Known limitations

- Tables are matched by header names (품명/품목 + 수량/단가/금액) and rows by item name; unusual headers need renaming.
- XLSX formulas are read from cached values; simple `=B2*C2`, `=SUM(..)`, `ROUND(..)` formulas are evaluated when no cache exists, but complex formulas are not.
- Sync updates numbers only; it does not add or delete rows for missing items.
- PII detection is pattern-based: names, addresses and free-text identifiers are not detected. Always review the masked copy.
- `hwpx_batch_fill` fills scalar placeholders only (no repeating table rows or images).

## Quickstart

### MCP Client Configuration (`mcp.json`)

```json
{
  "mcpServers": {
    "hwpx-fill": {
      "command": "uvx",
      "args": ["hwpx-fill-mcp"],
      "env": {
        "HWPX_ALLOWED_DIRS": "/path/to/your/documents"
      }
    }
  }
}
```

### CLI Usage

```bash
# 1. Inspect template
hwpx-fill inspect template.hwpx

# 2. Fill placeholders & dynamic table rows
hwpx-fill fill template.hwpx output.hwpx \
  --values '{"company_name": "로아엔지니어링(주)", "quote_date": "2026-12-20"}' \
  --tables '{"items": [{"item": "산림측량", "qty": "1", "price": "5,000,000"}]}' \
  --strict

# 3. Extract text as Markdown
hwpx-fill extract output.hwpx --format markdown

# 4. Run KS X 6101 validation gate (exit 0 = pass, 1 = fail)
hwpx-fill validate output.hwpx
```

## Security

- `HWPX_ALLOWED_DIRS`: Optional OS-separated directory allow-list.
- Rejects `..` path traversal, symlinks, UNC paths, and URL schemes.
- 50 MB archive limit + streaming Zip-bomb protection (entry count, 200 MB uncompressed cap, 100x compression ratio cap).
- Strict XXE blocking (`<!DOCTYPE` / `<!ENTITY` pre-scan + `resolve_entities=False, no_network=True, load_dtd=False`).
- Atomic file writes via temporary file + `os.replace`.

## Documentation

- [Korean README (한국어 문서)](README.ko.md)
- [Agent Skill (`SKILL.md`)](skills/hwpx-fill/SKILL.md)
- [`llms.txt`](llms.txt)

## License

MIT
