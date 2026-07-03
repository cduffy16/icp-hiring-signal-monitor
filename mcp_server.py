"""MCP server for conversational deal prep.

Exposes small, composable tools over Salesforce Accounts/Opportunities, Gong
call data, and company websites so an agent can pull only what a question
actually needs — e.g. "what's going on with the Acme deal" fetches the
account and opportunity; "did we ever talk pricing objections with them"
runs a keyword search over Gong calls instead of dumping all of them.

Every tool is a thin wrapper around services/. No Salesforce/Gong query
logic lives in this file — it belongs in services/ so it stays in one place
and stays testable without an MCP client.

Run locally (stdio transport, for Claude Desktop/Cowork):
    python mcp_server.py
"""

import logging

from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

mcp = FastMCP("sf-deal-prep")

from services import salesforce as sf
from services import gong
from services import website


# ── Accounts ─────────────────────────────────────────────────────────────────

@mcp.tool()
def search_accounts(name: str) -> list[dict]:
    """Find Salesforce Accounts by name (partial match, e.g. "Acme").

    Use this first when you only have a company name, to get its Account Id
    for follow-up lookups.
    """
    return sf.search_accounts(name)


@mcp.tool()
def get_account(account_id: str) -> dict | None:
    """Get full details for one Account by its Salesforce Id (15/18 chars)."""
    return sf.fetch_account(account_id)


# ── Opportunities ────────────────────────────────────────────────────────────

@mcp.tool()
def search_opportunities(account_id: str = "", name: str = "", stage: str = "") -> list[dict]:
    """Find Opportunities by Account Id, name (partial), and/or stage.

    At least one filter is required. Pass account_id when you already know
    the Account to list all its open (or closed) deals.
    """
    return sf.search_opportunities(account_id=account_id, name=name, stage=stage)


@mcp.tool()
def get_opportunity(opportunity_id: str) -> dict | None:
    """Get full details for one Opportunity by its Salesforce Id."""
    return sf.fetch_opportunity(opportunity_id)


# ── Gong calls ───────────────────────────────────────────────────────────────

@mcp.tool()
def list_gong_calls(account_id: str = "", opportunity_id: str = "", limit: int = 5) -> list[dict]:
    """List the most recent Gong calls for a deal, newest first.

    Prefer passing opportunity_id when known (more specific); falls back to
    account_id. Returns call briefs, key points, and next steps.
    """
    records = gong.fetch_gong_conversations(account_id=account_id, opp_id=opportunity_id, limit=limit)
    return [gong.format_call(r) for r in records]


@mcp.tool()
def get_gong_call(call_id: str) -> dict | None:
    """Get full, untruncated detail for a single Gong call by its record Id."""
    record = gong.get_gong_call(call_id)
    return gong.format_call(record, truncate=None) if record else None


@mcp.tool()
def search_gong_calls(keyword: str, account_id: str = "", opportunity_id: str = "") -> list[dict]:
    """Search Gong call briefs/key points/next steps for a keyword or topic.

    Use this for "did we ever discuss X" style questions (e.g. "pricing",
    "competitor", "security review") instead of pulling every call and
    reading through them. Scope with account_id or opportunity_id when known.
    """
    records = gong.search_gong_calls(keyword, account_id=account_id, opp_id=opportunity_id)
    return [gong.format_call(r) for r in records]


# ── Website ──────────────────────────────────────────────────────────────────

@mcp.tool()
def get_website_summary(url: str) -> str:
    """Fetch and return the visible text content of a company's website.

    Use when you need context on what a company does and it isn't already
    captured in the Account description. Content is truncated to ~3000
    characters; scraping is best-effort and may return nothing for
    JS-heavy or blocked sites.
    """
    content = website.get_page_content(url)
    return content or "No content could be retrieved from that URL."


if __name__ == "__main__":
    mcp.run(transport="stdio")
