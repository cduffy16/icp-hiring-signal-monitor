# sf-deal-prep (MCP server)

A Model Context Protocol (MCP) server for conversational deal prep. Instead
of posting an account/opportunity ID to get one fixed brief, ask Claude
directly — "what's going on with the Acme deal," "did we ever discuss
pricing objections with them," "who owns the Acme opportunity" — and Claude
pulls only the Salesforce and Gong data each question actually needs.

## How Gong works here

The Gong for Salesforce managed package stores call data in a custom
Salesforce object (`Gong_Conversation__c`) with fields for Call Brief, Call
Key Points, and Next Steps on each call. This server queries that object
directly through your existing Salesforce connection — no separate Gong API
credentials needed.

> Gong also offers its own MCP server (`generate_brief`, `ask_account`,
> `ask_deal` tools) as an alternative integration path. See the Gong Help
> Center if you'd prefer that instead of the Salesforce-object approach
> used here.

## Tools

| Tool | Use for |
|---|---|
| `search_accounts(name)` | Find an Account Id from a company name |
| `get_account(account_id)` | Full Account details |
| `search_opportunities(account_id, name, stage)` | Find deals by account, name, or stage |
| `get_opportunity(opportunity_id)` | Full Opportunity details |
| `list_gong_calls(account_id, opportunity_id, limit)` | Recent calls for a deal |
| `get_gong_call(call_id)` | Full, untruncated detail for one call |
| `search_gong_calls(keyword, account_id, opportunity_id)` | "Did we ever discuss X" — keyword search over call briefs/key points/next steps |
| `get_website_summary(url)` | Scraped text of a company's website |

Tools are intentionally small and composable rather than one big
"get everything" call — Claude decides which ones a question needs, which
keeps responses fast and cheap. `search_gong_calls` in particular exists so
follow-up questions ("did pricing come up?") don't require re-pulling every
call and reading through it.

## Setup

```bash
pip install -r requirements.txt
playwright install chromium
cp .env.example .env
# fill in Salesforce credentials and confirm your Gong namespace
```

## Gong namespace configuration

The Gong managed package uses a namespace prefix on all object and field API
names. Check **Setup > Installed Packages** in your Salesforce org to
confirm — the default in `.env.example` is `Gong__`. If your org uses a
different prefix (or none), set `GONG_NAMESPACE` accordingly. Individual
field names can also be overridden if needed.

## Connecting to Claude Desktop / Cowork

Add this server to your MCP client config (e.g. `claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "sf-deal-prep": {
      "command": "python",
      "args": ["/absolute/path/to/mcp_server.py"],
      "cwd": "/absolute/path/to/sf-website-enricher"
    }
  }
}
```

The server runs over stdio and reads Salesforce/Gong credentials from `.env`
in its working directory. Restart the client after editing the config.

## Project layout

```
services/
  salesforce.py   # connection, auth, SOQL query, Account/Opportunity access
  gong.py         # Gong object/field config, call queries and search
  website.py      # static + JS-rendered website scraping
mcp_server.py     # MCP tool definitions — thin wrappers over services/
tests/            # unit tests, mocked Salesforce responses
```

All Salesforce/Gong access lives in `services/`. `mcp_server.py` only
defines tool schemas and calls into that layer — if you ever add another
entry point (a CLI, a scheduled job), it should import from `services/`
too rather than re-implementing the connection or query logic.

## Security notes

- Free-text inputs (`search_accounts` name, `search_gong_calls` keyword)
  are escaped before interpolation into SOQL (`services/salesforce.py:escape_soql`).
  Record ID inputs are validated against Salesforce's 15/18-char ID format
  before use.
- Use a dedicated Salesforce integration user scoped to read access on
  Account, Opportunity, and the Gong object. These tools are read-only by
  design — no create/update/delete tools are exposed.
- Credentials are read from `.env` (gitignored), same as before.

## Stack

Python 3.11+, MCP Python SDK, simple-salesforce, httpx, BeautifulSoup, Playwright

## Tests

```bash
pytest
```
