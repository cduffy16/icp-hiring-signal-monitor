import os
import time
import logging
import httpx
from datetime import datetime, timezone
from dotenv import load_dotenv

VALID_SIGNAL_STRENGTHS = {"HIGH", "MEDIUM", "LOW"}

load_dotenv()

logger = logging.getLogger(__name__)

_slack = None
_sf_connection = None


# ---------------------------------------------------------------------------
# Output validation (guardrail)
# ---------------------------------------------------------------------------

def validate_signal_result(result: dict, roles_key: str) -> dict:
    """
    Validate and coerce Claude's output before it reaches Slack or Salesforce.

    Guarantees the returned dict has the expected shape regardless of what
    the model returned — invalid signal_strength, missing fields, and
    wrong types are all caught and replaced with safe defaults.
    """
    # signal_strength must be one of the known values
    strength = result.get("signal_strength", "")
    if strength not in VALID_SIGNAL_STRENGTHS:
        logger.warning(f"Invalid signal_strength '{strength}' from model — coercing to LOW")
        result["signal_strength"] = "LOW"

    # key_signals must be a non-empty list of strings
    signals = result.get("key_signals")
    if not isinstance(signals, list):
        logger.warning("key_signals is not a list — replacing with fallback")
        result["key_signals"] = ["Output validation failed — manual review needed"]
    else:
        result["key_signals"] = [s for s in signals if isinstance(s, str)][:5]
        if not result["key_signals"]:
            result["key_signals"] = ["No signals extracted — manual review needed"]

    # recommended_angle must be a non-empty string
    angle = result.get("recommended_angle", "")
    if not isinstance(angle, str) or not angle.strip():
        result["recommended_angle"] = "Manual review needed"

    # roles count must be an integer
    if not isinstance(result.get(roles_key), int):
        result[roles_key] = 0

    return result


# ---------------------------------------------------------------------------
# Slack
# ---------------------------------------------------------------------------

def get_slack():
    global _slack
    if _slack is None:
        webhook_url = os.getenv("SLACK_WEBHOOK_URL")
        if not webhook_url:
            logger.warning("SLACK_WEBHOOK_URL not set — Slack alerts disabled")
            _slack = False
            return None
        from slack_sdk.webhook import WebhookClient
        _slack = WebhookClient(webhook_url)
    return _slack if _slack is not False else None


# ---------------------------------------------------------------------------
# Salesforce  (reconnects automatically on session expiry)
# ---------------------------------------------------------------------------

def _build_sf_connection():
    from simple_salesforce import Salesforce
    return Salesforce(
        username=os.getenv("SF_USERNAME"),
        password=os.getenv("SF_PASSWORD"),
        security_token=os.getenv("SF_SECURITY_TOKEN"),
        domain=os.getenv("SF_DOMAIN", "login"),
    )


def get_salesforce_connection():
    global _sf_connection
    if _sf_connection is None:
        _sf_connection = _build_sf_connection()
    return _sf_connection


def _reset_sf_connection():
    global _sf_connection
    _sf_connection = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def sanitize_company_name(name: str) -> str:
    return name.strip()[:100].replace('"', "").replace("\n", " ")


def jsearch_get(params: dict) -> list:
    """
    Call the JSearch API with automatic one-shot retry on 429.
    Returns the list of job records, or [] on any error.
    """
    headers = {
        "X-RapidAPI-Key": os.getenv("RAPIDAPI_KEY"),
        "X-RapidAPI-Host": "jsearch.p.rapidapi.com",
    }

    def _call() -> httpx.Response:
        return httpx.get(
            "https://jsearch.p.rapidapi.com/search",
            params=params,
            headers=headers,
            timeout=15,
        )

    try:
        response = _call()
        if response.status_code == 429:
            logger.warning("JSearch rate limit hit — backing off 5s and retrying")
            time.sleep(5)
            response = _call()
        if response.status_code != 200:
            logger.warning(f"JSearch returned {response.status_code}")
            return []
        return response.json().get("data", [])
    except Exception as e:
        logger.error(f"JSearch error: {e}")
        return []


# ---------------------------------------------------------------------------
# Salesforce update  (retries once after re-authenticating on session errors)
# ---------------------------------------------------------------------------

def update_salesforce(account_id: str, fields: dict) -> bool:
    """
    Write *fields* to the given Salesforce Account.
    Automatically re-authenticates once if the session has expired.
    """
    fields["ICP_Last_Scored__c"] = datetime.now(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )

    for attempt in range(2):
        try:
            sf = get_salesforce_connection()
            sf.Account.update(account_id, fields)
            logger.info(f"Salesforce updated for account {account_id}")
            return True
        except Exception as e:
            err = str(e).lower()
            if attempt == 0 and ("expired" in err or "invalid session" in err or "session" in err):
                logger.warning(
                    f"Salesforce session expired — re-authenticating (account {account_id})"
                )
                _reset_sf_connection()
                continue
            logger.error(f"Salesforce update error for {account_id}: {e}")
            return False
    return False


# ---------------------------------------------------------------------------
# Slack alert  (shared formatter — caller supplies product-specific label)
# ---------------------------------------------------------------------------

def post_signal_to_slack(
    company_name: str,
    account_id: str,
    result: dict,
    *,
    signal_label: str,
    roles_key: str,
):
    """
    Post a Slack alert for HIGH or MEDIUM signal strength.

    signal_label  — e.g. "ICP Hiring Signal" or "CTV Buying Signal"
    roles_key     — the key in *result* that holds the open-role count
                    (e.g. "open_ml_roles" or "open_marketing_roles")
    """
    strength = result.get("signal_strength", "LOW")
    if strength == "LOW":
        return

    slack = get_slack()
    if not slack:
        return

    emoji = "🟢" if strength == "HIGH" else "🟡"
    signals_text = "\n".join(f"• {s}" for s in result.get("key_signals", []))
    sf_url = f"https://app.salesforce.com/lightning/r/Account/{account_id}/view"
    role_count = result.get(roles_key, 0)
    role_label = roles_key.replace("open_", "").replace("_", " ").replace("roles", "roles").title()

    message = (
        f"{emoji} *{signal_label}: {strength}* — {company_name}\n\n"
        f"*Open {role_label}:* {role_count}\n\n"
        f"*Key Signals:*\n{signals_text}\n\n"
        f"*Recommended Angle:*\n_{result.get('recommended_angle', '')}_\n\n"
        f"<{sf_url}|View in Salesforce>"
    )

    try:
        slack.send(text=message)
    except Exception as e:
        logger.warning(f"Slack alert failed for {company_name}: {e}")
