import json
import logging
import re
from anthropic import Anthropic
from dotenv import load_dotenv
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

_ML_TITLES = [
    "machine learning", "data scientist", "ml engineer",
    "ai engineer", "nlp", "computer vision", "data science",
    "research scientist", "applied scientist",
]

_SIGNAL_PATTERNS = {
    "mentions training data/labeling pain": [
        "training data", "data labeling", "annotation", "labeled data",
    ],
    "actively fine-tuning models": [
        "fine-tun", "rlhf", "reinforcement learning",
        "model training", "custom model",
    ],
    "competitor signal or prototype-to-production gap": [
        "prototype to production", "scale ai", "labelbox", "weak supervision",
    ],
    "building with LLMs": [
        r"\bllm\b", "large language model", "generative ai", "foundation model",
    ],
    "needs domain-specific AI": [
        "domain-specific", "specialized model", "proprietary data",
    ],
}

_SCORE_PROMPT = """You are a GTM analyst evaluating whether {company_name} is a high-priority ICP account.

Your company builds AI/data infrastructure for enterprises — ideal customers are actively
fine-tuning models, struggling with data labeling at scale, or trying to get AI from
prototype to production.

ML/AI job postings found at {company_name}:
{roles_json}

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


def extract_signals(jobs: list) -> list:
    """
    Pure function: filter job postings to ML/AI roles and tag each with
    detected ICP signals. No external calls — independently testable.
    """
    ml_roles = []
    for job in jobs:
        title = job.get("job_title", "").lower()
        description = job.get("job_description", "").lower()

        if not any(t in title for t in _ML_TITLES):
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

        ml_roles.append({
            "title": job.get("job_title"),
            "employer": job.get("employer_name"),
            "posted": job.get("job_posted_at_datetime_utc", "")[:10],
            "signals": signals,
            "apply_link": job.get("job_apply_link", ""),
        })

    return ml_roles


class HiringSignalPipeline:
    """
    Structured evaluation pipeline for ML/AI hiring signals.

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
        """Fetch ML/AI job postings for the given company. Returns raw job list."""
        return self._jsearch({
            "query": f"machine learning data science AI engineer at {company_name}",
            "num_pages": "2",
            "date_posted": "month",
        })

    # ------------------------------------------------------------------
    # Stage 2: Evaluate
    # ------------------------------------------------------------------

    def _score(self, company_name: str, ml_roles: list) -> dict:
        """
        Call Claude to score signal strength. Output is validated against the
        expected schema before returning — invalid or malformed responses are
        coerced to a safe LOW result rather than propagated downstream.
        """
        if not ml_roles:
            return validate_signal_result({
                "signal_strength": "LOW",
                "open_ml_roles": 0,
                "key_signals": ["No ML/AI job postings found"],
                "recommended_angle": "Research other signals before reaching out",
            }, "open_ml_roles")

        prompt = _SCORE_PROMPT.format(
            company_name=company_name,
            roles_json=json.dumps(ml_roles, indent=2),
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
                "open_ml_roles": len(ml_roles),
                "key_signals": ["API error — manual review needed"],
                "recommended_angle": "Check your ANTHROPIC_API_KEY and try again",
            }, "open_ml_roles")

        try:
            result = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning(f"Claude returned malformed JSON for {company_name}: {raw[:200]}")
            result = {
                "signal_strength": "LOW",
                "open_ml_roles": len(ml_roles),
                "key_signals": ["Parse error — manual review needed"],
                "recommended_angle": "Manual review needed",
            }

        result["open_ml_roles"] = len(ml_roles)
        return validate_signal_result(result, "open_ml_roles")

    def evaluate(self, company_name: str, jobs: list) -> dict:
        """Extract signals from raw job postings and score. Returns validated result."""
        ml_roles = extract_signals(jobs)
        logger.info(f"  {len(ml_roles)} relevant ML/AI roles")
        return self._score(company_name, ml_roles)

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
                signal_label="ICP Hiring Signal",
                roles_key="open_ml_roles",
            )
            slack_ok = True
        except Exception as e:
            errors.append(f"slack: {e}")
            logger.error(f"Slack delivery failed for {company_name}: {e}")

        try:
            sf_ok = bool(self._update_sf(account_id, {
                "ICP_Hiring_Signal__c": result.get("signal_strength"),
                "ICP_Open_ML_Roles__c": result.get("open_ml_roles", 0),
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
        logger.info(f"Checking hiring signals for {company_name}")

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
    return HiringSignalPipeline().run(company_name, account_id)


if __name__ == "__main__":
    result = run_hiring_signal_check(
        company_name="Wayfair",
        account_id="YOUR_SALESFORCE_ACCOUNT_ID",
    )
    print(json.dumps(result, indent=2))
