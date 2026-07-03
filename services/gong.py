"""Gong-for-Salesforce access.

The Gong managed package stores call data in a custom Salesforce object
(Gong_Conversation__c by default) with a namespace prefix that varies by org.
All field-name resolution lives here so it's configured once.
"""

import os
import logging

from services.salesforce import sf_query, is_valid_sf_id, escape_soql

logger = logging.getLogger(__name__)

GONG_NS = os.getenv("GONG_NAMESPACE", "Gong__")

GONG_OBJECT          = os.getenv("GONG_OBJECT",          f"{GONG_NS}Gong_Conversation__c")
GONG_ACCOUNT_FIELD    = os.getenv("GONG_ACCOUNT_FIELD",   f"{GONG_NS}Primary_Account__c")
GONG_OPP_FIELD        = os.getenv("GONG_OPP_FIELD",       f"{GONG_NS}Primary_Opportunity__c")
GONG_TITLE_FIELD      = os.getenv("GONG_TITLE_FIELD",     f"{GONG_NS}Conversation_Title__c")
GONG_STARTED_FIELD    = os.getenv("GONG_STARTED_FIELD",   f"{GONG_NS}Started_Date_Time__c")
GONG_BRIEF_FIELD      = os.getenv("GONG_BRIEF_FIELD",     f"{GONG_NS}Call_Brief__c")
GONG_KEYPOINTS_FIELD  = os.getenv("GONG_KEYPOINTS_FIELD", f"{GONG_NS}Call_Key_Points__c")
GONG_NEXTSTEPS_FIELD  = os.getenv("GONG_NEXTSTEPS_FIELD", f"{GONG_NS}Call_Highlights_Next_Steps__c")

GONG_FIELDS = (
    f"Id, {GONG_TITLE_FIELD}, {GONG_STARTED_FIELD}, "
    f"{GONG_BRIEF_FIELD}, {GONG_KEYPOINTS_FIELD}, {GONG_NEXTSTEPS_FIELD}"
)


def _query_gong_conversations(filter_field: str, filter_id: str, limit: int = 5) -> list[dict]:
    result = sf_query(
        f"SELECT {GONG_FIELDS} "
        f"FROM {GONG_OBJECT} "
        f"WHERE {filter_field} = '{filter_id}' "
        f"ORDER BY {GONG_STARTED_FIELD} DESC LIMIT {int(limit)}"
    )
    return result.get("records", [])


def fetch_gong_conversations(account_id: str = "", opp_id: str = "", limit: int = 5) -> list[dict]:
    """Lists recent Gong calls for an opportunity (preferred) or account."""
    if opp_id and is_valid_sf_id(opp_id):
        try:
            records = _query_gong_conversations(GONG_OPP_FIELD, opp_id, limit)
            if records:
                return records
            logger.info("No Gong calls linked to opportunity, trying account")
        except Exception as e:
            logger.warning(f"Gong opp query failed: {e}")

    if account_id and is_valid_sf_id(account_id):
        try:
            return _query_gong_conversations(GONG_ACCOUNT_FIELD, account_id, limit)
        except Exception as e:
            logger.warning(f"Gong account query failed: {e}")

    return []


def get_gong_call(call_id: str) -> dict | None:
    """Fetches full detail for a single Gong call by record Id."""
    if not is_valid_sf_id(call_id):
        logger.warning(f"Invalid Salesforce record ID: {call_id}")
        return None
    try:
        result = sf_query(
            f"SELECT {GONG_FIELDS} FROM {GONG_OBJECT} WHERE Id = '{call_id}' LIMIT 1"
        )
        records = result.get("records", [])
        return records[0] if records else None
    except Exception as e:
        logger.warning(f"Could not fetch Gong call {call_id}: {e}")
        return None


def search_gong_calls(
    keyword: str,
    account_id: str = "",
    opp_id: str = "",
    limit: int = 5,
) -> list[dict]:
    """Keyword search across call brief/key points/next steps.

    Lets the agent answer "did we ever discuss X" without pulling every
    call and reading through them — narrows to calls whose text actually
    mentions the keyword, optionally scoped to an account or opportunity.
    """
    if not keyword or not keyword.strip():
        return []
    safe_kw = escape_soql(keyword.strip())

    text_match = (
        f"({GONG_BRIEF_FIELD} LIKE '%{safe_kw}%' "
        f"OR {GONG_KEYPOINTS_FIELD} LIKE '%{safe_kw}%' "
        f"OR {GONG_NEXTSTEPS_FIELD} LIKE '%{safe_kw}%')"
    )

    clauses = [text_match]
    if opp_id:
        if not is_valid_sf_id(opp_id):
            logger.warning(f"Invalid Salesforce opportunity ID: {opp_id}")
            return []
        clauses.append(f"{GONG_OPP_FIELD} = '{opp_id}'")
    elif account_id:
        if not is_valid_sf_id(account_id):
            logger.warning(f"Invalid Salesforce account ID: {account_id}")
            return []
        clauses.append(f"{GONG_ACCOUNT_FIELD} = '{account_id}'")

    where = " AND ".join(clauses)
    try:
        result = sf_query(
            f"SELECT {GONG_FIELDS} FROM {GONG_OBJECT} "
            f"WHERE {where} "
            f"ORDER BY {GONG_STARTED_FIELD} DESC LIMIT {int(limit)}"
        )
        return result.get("records", [])
    except Exception as e:
        logger.warning(f"Gong keyword search failed for '{keyword}': {e}")
        return []


def format_call(call: dict, truncate: int | None = 600) -> dict:
    """Shapes a raw Gong record into a compact, tool-friendly dict."""
    def _cut(text):
        if text and truncate:
            return text[:truncate]
        return text

    return {
        "id": call.get("Id"),
        "title": call.get(GONG_TITLE_FIELD) or "Untitled call",
        "date": (call.get(GONG_STARTED_FIELD) or "")[:10],
        "brief": _cut(call.get(GONG_BRIEF_FIELD)),
        "key_points": _cut(call.get(GONG_KEYPOINTS_FIELD)),
        "next_steps": _cut(call.get(GONG_NEXTSTEPS_FIELD)),
    }
