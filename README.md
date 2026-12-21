<!-- mcp-name: io.github.voni1004-png/hwpx-fill-mcp -->
# hwpx-fill-mcp

[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-voni1004-png-hwpx-fill-mcp-ba3c9aab/badge.svg)](https://www.tensorblock.co/mcp/servers/github-voni1004-png-hwpx-fill-mcp-ba3c9aab)

[![HWPX-Fill MCP on Glama](https://glama.ai/mcp/servers/voni1004-png/hwpx-fill-mcp/badges/score.svg)](https://glama.ai/mcp/servers/voni1004-png/hwpx-fill-mcp)

**Lossless KS X 6101 HWPX MCP Server & CLI for AI Agents.**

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

## MCP Tools (5)

| Tool | Purpose |
|---|---|
| `hwpx_inspect` | Detect `{{placeholders}}` (including split `<hp:t>` runs), `{{#markers}}`, table schemas, headers/footers, and `BinData` images. |
| `hwpx_fill` | Losslessly fill placeholders, dynamically clone table rows, replace images, drop stale `linesegarray`, and write atomic KS X 6101 ZIPs. |
| `hwpx_extract_text` | Extract headers, body paragraphs, tables, and footers as Markdown or JSON. |
| `hwpx_validate` | Pre-delivery quality gate checking `mimetype` order/storage, required parts, XML well-formedness, unresolved placeholders, `rowCnt`/`cellAddr`, `BinData`, and `CELL_OVERFLOW_RISK` with `fix_hint`. |
| `hwpx_check_credits` | Local unlimited free mode status and hosted add-ons roadmap. |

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
