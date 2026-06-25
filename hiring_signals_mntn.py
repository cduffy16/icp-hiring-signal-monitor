import json
import logging
import re
from anthropic import Anthropic # type: ignore
from dotenv import load_dotenv # type: ignore
from utils import (
    jsearch_get,
    post_signal_to_slack,
    sanitize_company_name,
    update_salesforce,
    validate_signal_result,
)

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

_MARKETING_TITLES = [
    "performance marketing", "paid media", "media buyer", "media planner",
    "growth marketing", "brand marketing", "demand generation",
    "digital marketing", "programmatic", "connected tv", "ctv",
    "ott", "streaming", "video advertising", "paid social",
    "paid acquisition", "user acquisition", "growth manager",
]

_SIGNAL_PATTERNS = {
    "actively buying CTV/OTT inventory": [
        "connected tv", r"\bctv\b", r"\bott\b", "streaming tv",
        "hulu", "roku", "peacock", "paramount+", "disney+",
    ],
    "scaling programmatic and paid media": [
        "programmatic", "dsp", "demand side platform", "trade desk",
        "display advertising", "media mix", "paid media strategy",
    ],
    "performance marketing with attribution focus": [
        "attribution", "incrementality", "media mix modeling",
        "mmm", "last click", "multi-touch", "brand lift",
    ],
    "upper-funnel and awareness investment": [
        "brand awareness", "upper funnel", "reach and frequency",
        "video advertising", "tv advertising", "linear tv",
        "broadcast", "awareness campaign",
    ],
    "audience targeting and retargeting": [
        "audience targeting", "retargeting", "lookalike",
        "first party data", "1p data", "customer match",
        "crm audience", "pixel",
    ],
    "scaling paid social adjacent to CTV": [
        "facebook ads", "meta ads", "tiktok ads", "youtube ads",
        "instagram ads", "paid social", "social advertising",
    ],
}

_SCORE_PROMPT = """You are a GTM analyst at a CTV (Connected TV) advertising platform evaluating
whether {company_name} is a high-priority prospect.

Your platform helps brands run performance-driven CTV ad campaigns across streaming platforms
like Hulu, Peacock, and Roku. Ideal customers are brands that already invest in digital
advertising, have a consumer audience worth targeting, and are looking for upper-funnel
awareness or retargeting at scale. You are NOT a fit for pure B2B SaaS companies with no
consumer audience.

Marketing and media job postings found at {company_name}:
{roles_json}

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


def extract_signals(jobs: list) -> list:
    """
    Pure function: filter job postings to marketing/media roles and tag each
    with detected CTV buying signals. No external calls — independently testable.
    """
    marketing_roles = []
    for job in jobs:
        title = job.get("job_title", "").lower()
        description = job.get("job_description", "").lower()

        if not any(t in title for t in _MARKETING_TITLES):
            continue

        signals = []
        for label, keywords in _SIGNAL_PATTERNS.items():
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
            "apply_link": job.get("job_apply_link", ""),
        })

    return marketing_roles


class MarketingSignalPipeline:
    """
    Structured evaluation pipeline for CTV/paid media buying signals.

    Each stage is independently invokable for testing:
      ingest()   → fetch job postings from JSearch
      evaluate() → extract signals and score with Claude (with output guardrails)
      deliver()  → route results to Slack and Salesforce
      run()      → orchestrate all stages; surfaces failures explicitly in return value

    All external dependencies (API clients, HTTP calls) are injected via __init__,
    making each stage independently testable without live credentials or network access.
    """

    def __init__(
        self,
        *,
        anthropic_client=None,
        jsearch_fn=None,
        post_slack_fn=None,
        update_sf_fn=None,
    ):
        self._client = anthropic_client or Anthropic()
        self._jsearch = jsearch_fn or jsearch_get
        self._post_slack = post_slack_fn or post_signal_to_slack
        self._update_sf = update_sf_fn or update_salesforce

    # ------------------------------------------------------------------
    # Stage 1: Ingest
    # ------------------------------------------------------------------

    def ingest(self, company_name: str) -> list:
        """Fetch marketing/media job postings for the given company."""
        return self._jsearch({
            "query": (
                f"performance marketing media buying growth advertising "
                f"brand marketing at {company_name}"
            ),
            "num_pages": "2",
            "date_posted": "month",
        })

    # ------------------------------------------------------------------
    # Stage 2: Evaluate
    # ------------------------------------------------------------------

    def _score(self, company_name: str, marketing_roles: list) -> dict:
        """
        Call Claude to score CTV buying signal strength. Output is validated
        against the expected schema before returning — invalid or malformed
        responses are coerced to a safe LOW result rather than propagated downstream.
        """
        if not marketing_roles:
            return validate_signal_result({
                "signal_strength": "LOW",
                "open_marketing_roles": 0,
                "key_signals": ["No relevant marketing job postings found"],
                "recommended_angle": "Research spend and traffic signals before reaching out",
            }, "open_marketing_roles")

        prompt = _SCORE_PROMPT.format(
            company_name=company_name,
            roles_json=json.dumps(marketing_roles, indent=2),
        )

        try:
            msg = self._client.messages.create(
                model="claude-sonnet-4-6",
                max_tokens=500,
                messages=[{"role": "user", "content": prompt}],
            )
            raw = msg.content[0].text.replace("```json", "").replace("```", "").strip()
        except Exception as e:
            logger.error(f"Anthropic API error for {company_name}: {e}")
            return validate_signal_result({
                "signal_strength": "LOW",
                "open_marketing_roles": len(marketing_roles),
                "key_signals": ["API error — manual review needed"],
                "recommended_angle": "Check your ANTHROPIC_API_KEY and try again",
            }, "open_marketing_roles")

        try:
            result = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning(f"Claude returned malformed JSON for {company_name}: {raw[:200]}")
            result = {
                "signal_strength": "LOW",
                "open_marketing_roles": len(marketing_roles),
                "key_signals": ["Parse error — manual review needed"],
                "recommended_angle": "Manual review needed",
            }

        result["open_marketing_roles"] = len(marketing_roles)
        return validate_signal_result(result, "open_marketing_roles")

    def evaluate(self, company_name: str, jobs: list) -> dict:
        """Extract signals from raw job postings and score. Returns validated result."""
        marketing_roles = extract_signals(jobs)
        logger.info(f"  {len(marketing_roles)} relevant marketing/media roles")
        return self._score(company_name, marketing_roles)

    # ------------------------------------------------------------------
    # Stage 3: Deliver
    # ------------------------------------------------------------------

    def deliver(self, company_name: str, account_id: str, result: dict) -> dict:
        """
        Route result to Slack and Salesforce. Returns a delivery status dict
        with explicit success/failure for each channel — never raises.
        Failures are captured in 'errors' rather than logged and forgotten.
        """
        slack_ok = False
        sf_ok = False
        errors = []

        try:
            self._post_slack(
                company_name, account_id, result,
                signal_label="CTV Buying Signal",
                roles_key="open_marketing_roles",
            )
            slack_ok = True
        except Exception as e:
            errors.append(f"slack: {e}")
            logger.error(f"Slack delivery failed for {company_name}: {e}")

        try:
            sf_ok = bool(self._update_sf(account_id, {
                "ICP_Hiring_Signal__c": result.get("signal_strength"),
                "ICP_Open_Marketing_Roles__c": result.get("open_marketing_roles", 0),
                "ICP_Key_Signals__c": "\n".join(result.get("key_signals", []))[:255],
            }))
            if not sf_ok:
                errors.append("salesforce: update returned False")
        except Exception as e:
            errors.append(f"salesforce: {e}")
            logger.error(f"Salesforce delivery failed for {company_name}: {e}")

        status = {"slack": slack_ok, "salesforce": sf_ok}
        if errors:
            status["errors"] = errors
        return status

    # ------------------------------------------------------------------
    # Orchestrator
    # ------------------------------------------------------------------

    def run(self, company_name: str, account_id: str) -> dict:
        """
        Orchestrate all pipeline stages. Returns the scored result merged with
        a 'delivery' key showing explicit success/failure for each downstream system.
        """
        company_name = sanitize_company_name(company_name)
        logger.info(f"Checking CTV buying signals for {company_name}")

        jobs = self.ingest(company_name)
        logger.info(f"  {len(jobs)} total postings found")

        result = self.evaluate(company_name, jobs)
        logger.info(f"  Signal strength: {result.get('signal_strength')}")

        delivery = self.deliver(company_name, account_id, result)
        if not all([delivery["slack"], delivery["salesforce"]]):
            logger.warning(
                f"Delivery incomplete for {company_name}: {delivery.get('errors', [])}"
            )

        return {**result, "delivery": delivery}


def run_hiring_signal_check(company_name: str, account_id: str) -> dict:
    """Convenience wrapper using the default (production) pipeline."""
    return MarketingSignalPipeline().run(company_name, account_id)


if __name__ == "__main__":
    result = run_hiring_signal_check(
        company_name="Patagonia",
        account_id="YOUR_SALESFORCE_ACCOUNT_ID",
    )
    print(json.dumps(result, indent=2))
