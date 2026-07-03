"""Smoke tests that the MCP server imports cleanly and registers the
expected tools — no live Salesforce connection required."""

import asyncio

import mcp_server


def test_expected_tools_are_registered():
    tools = asyncio.run(mcp_server.mcp.list_tools())
    names = {t.name for t in tools}
    assert names == {
        "search_accounts",
        "get_account",
        "search_opportunities",
        "get_opportunity",
        "list_gong_calls",
        "get_gong_call",
        "search_gong_calls",
        "get_website_summary",
    }


def test_tools_have_descriptions():
    tools = asyncio.run(mcp_server.mcp.list_tools())
    for tool in tools:
        assert tool.description, f"{tool.name} is missing a docstring/description"
