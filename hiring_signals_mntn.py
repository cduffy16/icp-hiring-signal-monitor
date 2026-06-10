import os
import re
import json
import time
import logging
import httpx
from datetime import datetime, timezone
from anthropic import Anthropic
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

client = Anthropic()

_slack = None
_sf_connection = None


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


def get_salesforce_connection():
    global _sf_connection
    if _sf_connection is None:
        from simple_salesforce import Salesforce
        _sf_connection = Salesforce(
            username=os.getenv("SF_USERNAME"),
            password=os.getenv("SF_PASSWORD"),
            security_token=os.getenv("SF_SECURITY_TOKEN"),
            domain=os.getenv("SF_DOMAIN", "login")
        )
    return _sf_connection


def sanitize_company_name(name: str) -> str:
    return name.strip()[:100].replace('"', '').replace('\n', ' ')


def search_marketing_jobs(company_name: str) -> list:
    try:
        response = httpx.get(
            "https://jsearch.p.rapidapi.com/search",
            params={
                "query": (
                    f"performance marketing media buying growth advertising "
                    f"brand marketing at {company_name}"
                ),
                "num_pages": "2",
                "date_posted": "month"
            },
            headers={
                "X-RapidAPI-Key": os.getenv("RAPIDAPI_KEY"),
                "X-RapidAPI-Host": "jsearch.p.rapidapi.com"
            },
            timeout=15
        )
        if response.status_code == 429:
            logger.warning("JSearch rate limit hit — backing off 5s and retrying")
            time.sleep(5)
            response = httpx.get(
                "https://jsearch.p.rapidapi.com/search",
                params={
                    "query": (
                        f"performance marketing media buying growth advertising "
                        f"brand marketing at {company_name}"
                    ),
                    "num_pages": "2",
                    "date_posted": "month"
                },
                headers={
                    "X-RapidAPI-Key": os.getenv("RAPIDAPI_KEY"),
                    "X-RapidAPI-Host": "jsearch.p.rapidapi.com"
                },
                timeout=15
            )
            if response.status_code != 200:
                logger.warning(f"JSearch retry also failed ({response.status_code})")
                return []
        if response.status_code != 200:
            logger.warning(
                f"JSearch returned {response.status_code} for {company_name}"
            )
            return []
        return response.json().get("data", [])
    except Exception as e:
        logger.error(f"JSearch error for {company_name}: {e}")
        return []


def extract_signals(jobs: list) -> list:
    # Job titles that indicate a brand is investing in paid media / performance marketing
    marketing_titles = [
        "performance marketing", "paid media", "media buyer", "media planner",
        "growth marketing", "brand marketing", "demand generation",
        "digital marketing", "programmatic", "connected tv", "ctv",
        "ott", "streaming", "video advertising", "paid social",
        "paid acquisition", "user acquisition", "growth manager"
    ]

    signal_patterns = {
        "actively buying CTV/OTT inventory": [
            "connected tv", r"\bctv\b", r"\bott\b", "streaming tv",
            "hulu", "roku", "peacock", "paramount+", "disney+"
        ],
        "scaling programmatic and paid media": [
            "programmatic", "dsp", "demand side platform", "trade desk",
            "display advertising", "media mix", "paid media strategy"
        ],
        "performance marketing with attribution focus": [
            "attribution", "incrementality", "media mix modeling",
            "mmm", "last click", "multi-touch", "brand lift"
        ],
        "upper-funnel and awareness investment": [
            "brand awareness", "upper funnel", "reach and frequency",
            "video advertising", "tv advertising", "linear tv",
            "broadcast", "awareness campaign"
        ],
        "audience targeting and retargeting": [
            "audience targeting", "retargeting", "lookalike",
            "first party data", "1p data", "customer match",
            "crm audience", "pixel"
        ],
        "scaling paid social adjacent to CTV": [
            "facebook ads", "meta ads", "tiktok ads", "youtube ads",
            "instagram ads", "paid social", "social advertising"
        ]
    }

    marketing_roles = []
    for job in jobs:
        title = job.get("job_title", "").lower()
        description = job.get("job_description", "").lower()

        if not any(t in title for t in marketing_titles):
            continue

        signals = []
        for label, keywords in signal_patterns.items():
            for kw in keywords:
                if kw.startswith(r"\b"):
                    if re.search(kw, description):
                        signals.append(label)
                        break
                elif kw in description:
                    signals.append(label)
                    break

        marketing_roles.append({
            "title": job.get("job_title"),
            "employer": job.get("employer_name"),
            "posted": job.get("job_posted_at_datetime_utc", "")[:10],
            "signals": signals,
            "apply_link": job.get("job_apply_link", "")
        })

    return marketing_roles


def score_with_claude(company_name: str, marketing_roles: list) -> dict:
    if not marketing_roles:
        return {
            "signal_strength": "LOW",
            "open_marketing_roles": 0,
            "key_signals": ["No relevant marketing job postings found"],
            "recommended_angle": "Research spend and traffic signals before reaching out"
        }

    prompt = f"""You are a GTM analyst at a CTV (Connected TV) advertising platform evaluating
whether {company_name} is a high-priority prospect.

Your platform helps brands run performance-driven CTV ad campaigns across streaming platforms
like Hulu, Peacock, and Roku. Ideal customers are brands that already invest in digital
advertising, have a consumer audience worth targeting, and are looking for upper-funnel
awareness or retargeting at scale. You are NOT a fit for pure B2B SaaS companies with no
consumer audience.

Marketing and media job postings found at {company_name}:
{json.dumps(marketing_roles, indent=2)}

Rate their CTV buying signal strength:
HIGH: 2+ relevant marketing roles AND job descriptions mention programmatic, CTV/OTT,
      paid media at scale, or performance attribution — strong indicator they are actively
      investing in paid media and likely evaluating or already running CTV
MEDIUM: Marketing roles exist and show paid media investment, but no specific CTV/OTT
        or programmatic signals — worth outreach to understand their media mix
LOW: Minimal marketing investment signals, likely B2B-focused, or early stage

Respond ONLY as valid JSON with no markdown or preamble:
{{
    "signal_strength": "HIGH/MEDIUM/LOW",
    "open_marketing_roles": <number>,
    "key_signals": ["signal 1", "signal 2", "signal 3"],
    "recommended_angle": "one specific sentence on how to open the conversation based on what you found"
}}"""

    try:
        msg = client.messages.create(
            model="claude-opus-4-5",
            max_tokens=500,
            messages=[{"role": "user", "content": prompt}]
        )
        raw = msg.content[0].text.replace("```json", "").replace("```", "").strip()
    except Exception as e:
        logger.error(f"Anthropic API error for {company_name}: {e}")
        return {
            "signal_strength": "LOW",
            "open_marketing_roles": len(marketing_roles),
            "key_signals": ["API error — manual review needed"],
            "recommended_angle": "Check your ANTHROPIC_API_KEY and try again"
        }

    try:
        result = json.loads(raw)
        result["open_marketing_roles"] = len(marketing_roles)
        return result
    except json.JSONDecodeError:
        logger.warning(
            f"Claude returned malformed JSON for {company_name}: {raw[:200]}"
        )
        return {
            "signal_strength": "LOW",
            "open_marketing_roles": len(marketing_roles),
            "key_signals": ["Parse error — manual review needed"],
            "recommended_angle": "Manual review needed"
        }


def post_to_slack(company_name: str, result: dict, account_id: str):
    strength = result.get("signal_strength", "LOW")
    if strength == "LOW":
        return

    slack = get_slack()
    if not slack:
        return

    emoji = "🔴" if strength == "HIGH" else "🟡"
    signals_text = "\n".join(
        f"• {s}" for s in result.get("key_signals", [])
    )
    sf_url = f"https://app.salesforce.com/lightning/r/Account/{account_id}/view"

    message = (
        f"{emoji} *CTV Buying Signal: {strength}* — {company_name}\n\n"
        f"*Open Media/Marketing Roles:* {result.get('open_marketing_roles', 0)}\n\n"
        f"*Key Signals:*\n{signals_text}\n\n"
        f"*Recommended Angle:*\n_{result.get('recommended_angle', '')}_\n\n"
        f"<{sf_url}|View in Salesforce>"
    )

    try:
        slack.send(text=message)
    except Exception as e:
        logger.warning(f"Slack alert failed for {company_name}: {e}")


def update_salesforce(account_id: str, result: dict) -> bool:
    try:
        sf = get_salesforce_connection()
        sf.Account.update(account_id, {
            "ICP_Hiring_Signal__c": result.get("signal_strength"),
            "ICP_Open_Marketing_Roles__c": result.get("open_marketing_roles", 0),
            "ICP_Key_Signals__c": "\n".join(
                result.get("key_signals", [])
            )[:255],
            "ICP_Last_Scored__c": datetime.now(timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
        })
        logger.info(f"Salesforce updated for account {account_id}")
        return True
    except Exception as e:
        logger.error(f"Salesforce update error for {account_id}: {e}")
        return False


def run_hiring_signal_check(company_name: str, account_id: str) -> dict:
    company_name = sanitize_company_name(company_name)
    logger.info(f"Checking CTV buying signals for {company_name}")

    jobs = search_marketing_jobs(company_name)
    logger.info(f"  {len(jobs)} total postings found")

    marketing_roles = extract_signals(jobs)
    logger.info(f"  {len(marketing_roles)} relevant marketing/media roles")

    result = score_with_claude(company_name, marketing_roles)
    logger.info(f"  Signal strength: {result.get('signal_strength')}")

    post_to_slack(company_name, result, account_id)
    update_salesforce(account_id, result)

    return result


if __name__ == "__main__":
    result = run_hiring_signal_check(
        company_name="Patagonia",
        account_id="YOUR_SALESFORCE_ACCOUNT_ID"
    )
    print(json.dumps(result, indent=2))
