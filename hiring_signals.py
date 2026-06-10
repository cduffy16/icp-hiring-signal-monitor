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


def search_ml_jobs(company_name: str) -> list:
    try:
        response = httpx.get(
            "https://jsearch.p.rapidapi.com/search",
            params={
                "query": (
                    f"machine learning data science AI engineer at {company_name}"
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
                        f"machine learning data science AI engineer at {company_name}"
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
    ml_titles = [
        "machine learning", "data scientist", "ml engineer",
        "ai engineer", "nlp", "computer vision", "data science",
        "research scientist", "applied scientist"
    ]

    signal_patterns = {
        "mentions training data/labeling pain": [
            "training data", "data labeling", "annotation", "labeled data"
        ],
        "actively fine-tuning models": [
            "fine-tun", "rlhf", "reinforcement learning",
            "model training", "custom model"
        ],
        "competitor signal or prototype-to-production gap": [
            "prototype to production", "scale ai", "labelbox", "weak supervision"
        ],
        "building with LLMs": [
            r"\bllm\b", "large language model", "generative ai", "foundation model"
        ],
        "needs domain-specific AI": [
            "domain-specific", "specialized model", "proprietary data"
        ]
    }

    ml_roles = []
    for job in jobs:
        title = job.get("job_title", "").lower()
        description = job.get("job_description", "").lower()

        if not any(t in title for t in ml_titles):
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

        ml_roles.append({
            "title": job.get("job_title"),
            "employer": job.get("employer_name"),
            "posted": job.get("job_posted_at_datetime_utc", "")[:10],
            "signals": signals,
            "apply_link": job.get("job_apply_link", "")
        })

    return ml_roles


def score_with_claude(company_name: str, ml_roles: list) -> dict:
    if not ml_roles:
        return {
            "signal_strength": "LOW",
            "open_ml_roles": 0,
            "key_signals": ["No ML/AI job postings found"],
            "recommended_angle": "Research other signals before reaching out"
        }

    prompt = f"""You are a GTM analyst evaluating whether {company_name} is a high-priority ICP account.

Your company builds AI/data infrastructure for enterprises — ideal customers are actively
fine-tuning models, struggling with data labeling at scale, or trying to get AI from
prototype to production.

ML/AI job postings found at {company_name}:
{json.dumps(ml_roles, indent=2)}

Rate their ICP signal strength:
HIGH: 3+ ML roles AND job descriptions mention training data, labeling, fine-tuning,
      or prototype-to-production pain
MEDIUM: ML roles exist but no specific data pain signals visible
LOW: Minimal or no relevant ML hiring

Respond ONLY as valid JSON with no markdown or preamble:
{{
    "signal_strength": "HIGH/MEDIUM/LOW",
    "open_ml_roles": <number>,
    "key_signals": ["signal 1", "signal 2", "signal 3"],
    "recommended_angle": "one specific sentence on how to open the conversation"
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
            "open_ml_roles": len(ml_roles),
            "key_signals": ["API error — manual review needed"],
            "recommended_angle": "Check your ANTHROPIC_API_KEY and try again"
        }

    try:
        result = json.loads(raw)
        result["open_ml_roles"] = len(ml_roles)
        return result
    except json.JSONDecodeError:
        logger.warning(
            f"Claude returned malformed JSON for {company_name}: {raw[:200]}"
        )
        return {
            "signal_strength": "LOW",
            "open_ml_roles": len(ml_roles),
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
        f"{emoji} *ICP Hiring Signal: {strength}* — {company_name}\n\n"
        f"*Open ML Roles:* {result.get('open_ml_roles', 0)}\n\n"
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
            "ICP_Open_ML_Roles__c": result.get("open_ml_roles", 0),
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
    logger.info(f"Checking hiring signals for {company_name}")

    jobs = search_ml_jobs(company_name)
    logger.info(f"  {len(jobs)} total postings found")

    ml_roles = extract_signals(jobs)
    logger.info(f"  {len(ml_roles)} relevant ML/AI roles")

    result = score_with_claude(company_name, ml_roles)
    logger.info(f"  Signal strength: {result.get('signal_strength')}")

    post_to_slack(company_name, result, account_id)
    update_salesforce(account_id, result)

    return result


if __name__ == "__main__":
    result = run_hiring_signal_check(
        company_name="Wayfair",
        account_id="YOUR_SALESFORCE_ACCOUNT_ID"
    )
    print(json.dumps(result, indent=2))
