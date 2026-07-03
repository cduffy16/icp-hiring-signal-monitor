"""Salesforce connection, query, and Account/Opportunity access.

All Salesforce auth and SOQL execution goes through this module so it lives
in exactly one place. Anything that needs Salesforce data (MCP tools, tests,
future scripts) should import functions from here rather than opening its
own connection.
"""

import os
import re
import logging

logger = logging.getLogger(__name__)

SF_ID_RE = re.compile(r"^[a-zA-Z0-9]{15,18}$")

_sf = None


# ── Connection ───────────────────────────────────────────────────────────────

def get_sf():
    global _sf
    if _sf is None:
        _sf = _connect_sf()
    return _sf


def _connect_sf():
    from simple_salesforce import Salesforce
    return Salesforce(
        username=os.getenv("SF_USERNAME"),
        password=os.getenv("SF_PASSWORD"),
        security_token=os.getenv("SF_SECURITY_TOKEN"),
        domain=os.getenv("SF_DOMAIN", "login"),
    )


def sf_query(soql: str) -> dict:
    """Runs a SOQL query, reconnecting once if the session has expired.

    Shared by every module in this package (salesforce.py, gong.py) so the
    reconnect-on-expiry behavior only needs to be correct in one place.
    """
    global _sf
    from simple_salesforce.exceptions import SalesforceExpiredSession
    try:
        return get_sf().query(soql)
    except SalesforceExpiredSession:
        logger.info("Salesforce session expired — reconnecting")
        try:
            _sf = _connect_sf()
        except Exception as e:
            logger.error(f"Salesforce reconnect failed: {e}")
            raise
        return _sf.query(soql)


# ── Input safety ─────────────────────────────────────────────────────────────

def is_valid_sf_id(sf_id: str) -> bool:
    return bool(sf_id) and bool(SF_ID_RE.match(sf_id))


def escape_soql(value: str) -> str:
    """Escapes a value for safe interpolation inside a SOQL string literal.

    simple_salesforce has no bind-parameter API, so any free-text search
    input (account name, keyword, etc.) must be escaped before it goes into
    an f-string query. ID fields should still be validated with
    is_valid_sf_id rather than relying on escaping alone.
    """
    return value.replace("\\", "\\\\").replace("'", "\\'")


def clean_record(record: dict) -> dict:
    """Strips simple_salesforce's 'attributes' noise and flattens Owner.Name.

    Keeps tool output compact and predictable for the model instead of
    leaking API metadata into every response.
    """
    if not record:
        return record
    cleaned = {k: v for k, v in record.items() if k != "attributes"}
    owner = cleaned.get("Owner")
    if isinstance(owner, dict):
        cleaned["Owner"] = owner.get("Name")
    return cleaned


# ── Accounts ─────────────────────────────────────────────────────────────────

ACCOUNT_FIELDS = (
    "Id, Name, Industry, AnnualRevenue, NumberOfEmployees, "
    "Description, Website, BillingCity, BillingState, Type, Owner.Name"
)


def fetch_account(account_id: str) -> dict | None:
    if not is_valid_sf_id(account_id):
        logger.warning(f"Invalid Salesforce account ID: {account_id}")
        return None
    try:
        result = sf_query(
            f"SELECT {ACCOUNT_FIELDS} FROM Account WHERE Id = '{account_id}' LIMIT 1"
        )
        records = result.get("records", [])
        return clean_record(records[0]) if records else None
    except Exception as e:
        logger.warning(f"Could not fetch Account {account_id}: {e}")
        return None


def search_accounts(name: str, limit: int = 10) -> list[dict]:
    """Finds accounts whose name matches (partial, case-insensitive)."""
    if not name or not name.strip():
        return []
    safe_name = escape_soql(name.strip())
    try:
        result = sf_query(
            f"SELECT {ACCOUNT_FIELDS} FROM Account "
            f"WHERE Name LIKE '%{safe_name}%' "
            f"ORDER BY LastModifiedDate DESC LIMIT {int(limit)}"
        )
        return [clean_record(r) for r in result.get("records", [])]
    except Exception as e:
        logger.warning(f"Account search failed for '{name}': {e}")
        return []


# ── Opportunities ────────────────────────────────────────────────────────────

OPPORTUNITY_FIELDS = (
    "Id, Name, StageName, Amount, CloseDate, Description, "
    "NextStep, Probability, LeadSource, Type, AccountId, Owner.Name"
)


def fetch_opportunity(opp_id: str) -> dict | None:
    if not is_valid_sf_id(opp_id):
        logger.warning(f"Invalid Salesforce opportunity ID: {opp_id}")
        return None
    try:
        result = sf_query(
            f"SELECT {OPPORTUNITY_FIELDS} FROM Opportunity WHERE Id = '{opp_id}' LIMIT 1"
        )
        records = result.get("records", [])
        return clean_record(records[0]) if records else None
    except Exception as e:
        logger.warning(f"Could not fetch Opportunity {opp_id}: {e}")
        return None


def search_opportunities(
    account_id: str = "",
    name: str = "",
    stage: str = "",
    limit: int = 10,
) -> list[dict]:
    """Finds opportunities by account, name (partial), and/or stage.

    At least one filter should be provided — an unfiltered query is refused
    to avoid accidentally pulling the whole org's pipeline.
    """
    clauses = []

    if account_id:
        if not is_valid_sf_id(account_id):
            logger.warning(f"Invalid Salesforce account ID: {account_id}")
            return []
        clauses.append(f"AccountId = '{account_id}'")

    if name and name.strip():
        clauses.append(f"Name LIKE '%{escape_soql(name.strip())}%'")

    if stage and stage.strip():
        clauses.append(f"StageName = '{escape_soql(stage.strip())}'")

    if not clauses:
        logger.warning("search_opportunities called with no filters — refusing")
        return []

    where = " AND ".join(clauses)
    try:
        result = sf_query(
            f"SELECT {OPPORTUNITY_FIELDS} FROM Opportunity "
            f"WHERE {where} "
            f"ORDER BY LastModifiedDate DESC LIMIT {int(limit)}"
        )
        return [clean_record(r) for r in result.get("records", [])]
    except Exception as e:
        logger.warning(f"Opportunity search failed ({where}): {e}")
        return []
