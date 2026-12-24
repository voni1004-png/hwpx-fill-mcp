"""End-to-end MCP stdio client/server test for hwpx-fill-mcp."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tests.fixtures import build_valid_template


async def _run_e2e(tmp_path: Path) -> None:
    tpl = build_valid_template(tmp_path / "e2e_tpl.hwpx")
    out = tmp_path / "e2e_out.hwpx"

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "hwpx_fill_mcp.server"],
    )

    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()

            tools_resp = await session.list_tools()
            tool_names = {t.name for t in tools_resp.tools}
            assert tool_names == {
                "hwpx_inspect",
                "hwpx_fill",
                "hwpx_extract_text",
                "hwpx_validate",
                "hwpx_check_credits",
                "hwpx_xref_excel",
                "hwpx_submission_audit",
                "hwpx_batch_fill",
            }
            assert len(tool_names) <= 8

            def _parse(res) -> dict:
                txt = res.content[0].text
                return json.loads(txt)

            # 1. Inspect
            ins = _parse(await session.call_tool("hwpx_inspect", {"file_path": str(tpl)}))
            assert ins["ok"] is True
            assert "company_name" in ins["placeholders"]

            # 2. Fill
            fil = _parse(
                await session.call_tool(
                    "hwpx_fill",
                    {
                        "template_path": str(tpl),
                        "output_path": str(out),
                        "values": {
                            "header_title": "E2E-001",
                            "footer_note": "MCP 테스트",
                            "doc_title": "MCP 종단간 테스트",
                            "company_name": "에이전트주식회사",
                            "total_amount": "3,000,000원",
                        },
                        "tables": {
                            "items": [
                                {"item_name": "항목A", "qty": "1", "price": "1,000,000원"},
                                {"item_name": "항목B", "qty": "2", "price": "2,000,000원"},
                            ]
                        },
                        "strict": True,
                    },
                )
            )
            assert fil["ok"] is True
            assert fil["unresolved_placeholders"] == []

            # 3. Extract
            ext = _parse(
                await session.call_tool(
                    "hwpx_extract_text",
                    {"file_path": str(out), "format": "markdown"},
                )
            )
            assert ext["ok"] is True
            assert "에이전트주식회사" in ext["content"]
            assert "항목B" in ext["content"]

            # 4. Validate
            val = _parse(await session.call_tool("hwpx_validate", {"file_path": str(out)}))
            assert val["ok"] is True
            assert val["gate_passed"] is True
            assert val["error_count"] == 0

            # 5. Credits
            cred = _parse(await session.call_tool("hwpx_check_credits", {}))
            assert cred["ok"] is True
            assert cred["mode"] == "local_free"


def test_mcp_stdio_e2e(tmp_path: Path) -> None:
    asyncio.run(_run_e2e(tmp_path))
