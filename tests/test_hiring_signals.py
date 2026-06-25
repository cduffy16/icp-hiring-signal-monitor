"""
Unit tests for the ML/AI hiring signal pipeline.

Each test class covers one pipeline stage in isolation. External dependencies
(Anthropic, JSearch, Slack, Salesforce) are replaced with injected mocks so
tests run without credentials or network access.

Run with:  python -m pytest tests/ -v
       or: python -m unittest discover tests/
"""

import json
import unittest
from unittest.mock import MagicMock

from hiring_signals import extract_signals, HiringSignalPipeline
from utils import validate_signal_result


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _job(title: str, description: str, employer: str = "Acme Corp") -> dict:
    return {
        "job_title": title,
        "employer_name": employer,
        "job_posted_at_datetime_utc": "2026-01-15T00:00:00Z",
        "job_description": description,
        "job_apply_link": "https://example.com/apply",
    }


def _mock_claude(response: dict):
    """Return a mock Anthropic client that yields *response* as a JSON string."""
    client = MagicMock()
    client.messages.create.return_value.content = [
        MagicMock(text=json.dumps(response))
    ]
    return client


def _noop_slack(*args, **kwargs):
    pass


def _ok_sf(account_id, fields):
    return True


# ---------------------------------------------------------------------------
# Stage 1 — Ingest
# ---------------------------------------------------------------------------

class TestIngest(unittest.TestCase):

    def test_passes_company_name_in_query(self):
        captured = {}

        def capture(params):
            captured.update(params)
            return []

        pipeline = HiringSignalPipeline(anthropic_client=MagicMock(), jsearch_fn=capture)
        pipeline.ingest("Wayfair")
        self.assertIn("Wayfair", captured["query"])

    def test_returns_raw_job_list(self):
        jobs = [_job("ML Engineer", "model training")]
        pipeline = HiringSignalPipeline(anthropic_client=MagicMock(), jsearch_fn=lambda p: jobs)
        self.assertEqual(pipeline.ingest("Acme"), jobs)

    def test_returns_empty_list_on_no_results(self):
        pipeline = HiringSignalPipeline(anthropic_client=MagicMock(), jsearch_fn=lambda p: [])
        self.assertEqual(pipeline.ingest("Acme"), [])


# ---------------------------------------------------------------------------
# Stage 2a — extract_signals (pure function)
# ---------------------------------------------------------------------------

class TestExtractSignals(unittest.TestCase):

    def test_ml_title_match(self):
        jobs = [_job("Machine Learning Engineer", "training data labeling")]
        result = extract_signals(jobs)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["title"], "Machine Learning Engineer")

    def test_non_ml_title_excluded(self):
        jobs = [_job("Software Engineer", "training data labeling at scale")]
        self.assertEqual(extract_signals(jobs), [])

    def test_detects_fine_tuning_signal(self):
        jobs = [_job("ML Engineer", "you will fine-tune large models on proprietary data")]
        result = extract_signals(jobs)
        self.assertIn("actively fine-tuning models", result[0]["signals"])

    def test_detects_training_data_signal(self):
        jobs = [_job("Data Scientist", "build training data pipelines and annotation tools")]
        result = extract_signals(jobs)
        self.assertIn("mentions training data/labeling pain", result[0]["signals"])

    def test_detects_llm_signal_via_regex(self):
        # "LLM" should match via word-boundary regex, not substring
        jobs = [_job("AI Engineer", "deploy LLM inference endpoints at scale")]
        result = extract_signals(jobs)
        self.assertIn("building with LLMs", result[0]["signals"])

    def test_llm_substring_not_false_positive(self):
        # "allm" should not match the \bllm\b pattern
        jobs = [_job("AI Engineer", "work on challm systems")]
        result = extract_signals(jobs)
        self.assertNotIn("building with LLMs", result[0]["signals"])

    def test_multiple_signals_detected(self):
        jobs = [_job("Research Scientist",
                     "fine-tuning models with custom training data and annotation pipelines")]
        result = extract_signals(jobs)
        signals = result[0]["signals"]
        self.assertIn("actively fine-tuning models", signals)
        self.assertIn("mentions training data/labeling pain", signals)

    def test_role_with_no_signals(self):
        jobs = [_job("ML Engineer", "general machine learning work")]
        result = extract_signals(jobs)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["signals"], [])

    def test_empty_input(self):
        self.assertEqual(extract_signals([]), [])


# ---------------------------------------------------------------------------
# Stage 2b — validate_signal_result (guardrails)
# ---------------------------------------------------------------------------

class TestValidateSignalResult(unittest.TestCase):

    def test_valid_result_passes_through(self):
        result = {
            "signal_strength": "HIGH",
            "open_ml_roles": 4,
            "key_signals": ["fine-tuning", "training data"],
            "recommended_angle": "Ask about their data pipeline",
        }
        out = validate_signal_result(result.copy(), "open_ml_roles")
        self.assertEqual(out["signal_strength"], "HIGH")
        self.assertEqual(out["key_signals"], ["fine-tuning", "training data"])

    def test_invalid_signal_strength_coerced_to_low(self):
        result = {"signal_strength": "CRITICAL", "open_ml_roles": 2,
                  "key_signals": ["x"], "recommended_angle": "reach out"}
        out = validate_signal_result(result, "open_ml_roles")
        self.assertEqual(out["signal_strength"], "LOW")

    def test_missing_signal_strength_coerced_to_low(self):
        result = {"open_ml_roles": 2, "key_signals": ["x"],
                  "recommended_angle": "reach out"}
        out = validate_signal_result(result, "open_ml_roles")
        self.assertEqual(out["signal_strength"], "LOW")

    def test_non_list_key_signals_replaced(self):
        result = {"signal_strength": "MEDIUM", "open_ml_roles": 1,
                  "key_signals": "fine-tuning", "recommended_angle": "reach out"}
        out = validate_signal_result(result, "open_ml_roles")
        self.assertIsInstance(out["key_signals"], list)

    def test_empty_key_signals_list_gets_fallback(self):
        result = {"signal_strength": "MEDIUM", "open_ml_roles": 1,
                  "key_signals": [], "recommended_angle": "reach out"}
        out = validate_signal_result(result, "open_ml_roles")
        self.assertTrue(len(out["key_signals"]) > 0)

    def test_key_signals_capped_at_five(self):
        result = {"signal_strength": "HIGH", "open_ml_roles": 3,
                  "key_signals": [f"signal {i}" for i in range(10)],
                  "recommended_angle": "reach out"}
        out = validate_signal_result(result, "open_ml_roles")
        self.assertLessEqual(len(out["key_signals"]), 5)

    def test_non_string_signals_filtered(self):
        result = {"signal_strength": "HIGH", "open_ml_roles": 2,
                  "key_signals": ["valid", 42, None, "also valid"],
                  "recommended_angle": "reach out"}
        out = validate_signal_result(result, "open_ml_roles")
        self.assertEqual(out["key_signals"], ["valid", "also valid"])

    def test_blank_recommended_angle_replaced(self):
        result = {"signal_strength": "HIGH", "open_ml_roles": 2,
                  "key_signals": ["x"], "recommended_angle": "   "}
        out = validate_signal_result(result, "open_ml_roles")
        self.assertNotEqual(out["recommended_angle"].strip(), "")

    def test_non_int_roles_count_replaced(self):
        result = {"signal_strength": "HIGH", "open_ml_roles": "five",
                  "key_signals": ["x"], "recommended_angle": "reach out"}
        out = validate_signal_result(result, "open_ml_roles")
        self.assertIsInstance(out["open_ml_roles"], int)


# ---------------------------------------------------------------------------
# Stage 2c — _score (Claude call + guardrail integration)
# ---------------------------------------------------------------------------

class TestScore(unittest.TestCase):

    def _pipeline(self, claude_response):
        return HiringSignalPipeline(
            anthropic_client=_mock_claude(claude_response),
            jsearch_fn=lambda p: [],
            post_slack_fn=_noop_slack,
            update_sf_fn=_ok_sf,
        )

    def test_valid_high_response(self):
        pipeline = self._pipeline({
            "signal_strength": "HIGH",
            "open_ml_roles": 3,
            "key_signals": ["fine-tuning", "training data", "LLM deployment"],
            "recommended_angle": "Lead with data labeling bottleneck",
        })
        roles = [_job("ML Engineer", "training data fine-tuning")]
        result = pipeline.evaluate("Acme Corp", [
            _job("ML Engineer", "fine-tuning models with training data"),
            _job("Data Scientist", "training data annotation pipelines"),
            _job("AI Engineer", "LLM deployment at scale"),
        ])
        self.assertEqual(result["signal_strength"], "HIGH")

    def test_guardrail_catches_invalid_strength(self):
        pipeline = self._pipeline({
            "signal_strength": "VERY_HIGH",  # invalid
            "open_ml_roles": 5,
            "key_signals": ["something"],
            "recommended_angle": "Reach out now",
        })
        result = pipeline.evaluate("Acme Corp", [
            _job("ML Engineer", "machine learning work"),
        ])
        self.assertEqual(result["signal_strength"], "LOW")

    def test_guardrail_catches_malformed_json(self):
        client = MagicMock()
        client.messages.create.return_value.content = [
            MagicMock(text="Here's my analysis: { definitely not valid json }")
        ]
        pipeline = HiringSignalPipeline(
            anthropic_client=client,
            jsearch_fn=lambda p: [],
            post_slack_fn=_noop_slack,
            update_sf_fn=_ok_sf,
        )
        result = pipeline.evaluate("Acme Corp", [
            _job("ML Engineer", "training data work"),
        ])
        self.assertEqual(result["signal_strength"], "LOW")
        self.assertIsInstance(result["key_signals"], list)
        self.assertIsInstance(result["recommended_angle"], str)

    def test_guardrail_catches_api_error(self):
        client = MagicMock()
        client.messages.create.side_effect = Exception("Connection refused")
        pipeline = HiringSignalPipeline(
            anthropic_client=client,
            jsearch_fn=lambda p: [],
            post_slack_fn=_noop_slack,
            update_sf_fn=_ok_sf,
        )
        result = pipeline.evaluate("Acme Corp", [
            _job("ML Engineer", "training data work"),
        ])
        self.assertEqual(result["signal_strength"], "LOW")

    def test_no_jobs_returns_low(self):
        pipeline = HiringSignalPipeline(
            anthropic_client=MagicMock(),
            jsearch_fn=lambda p: [],
            post_slack_fn=_noop_slack,
            update_sf_fn=_ok_sf,
        )
        result = pipeline.evaluate("Acme Corp", [])
        self.assertEqual(result["signal_strength"], "LOW")
        self.assertEqual(result["open_ml_roles"], 0)


# ---------------------------------------------------------------------------
# Stage 3 — Deliver (explicit failure surfacing)
# ---------------------------------------------------------------------------

class TestDeliver(unittest.TestCase):

    def _result(self, strength="HIGH"):
        return {
            "signal_strength": strength,
            "open_ml_roles": 3,
            "key_signals": ["fine-tuning", "training data"],
            "recommended_angle": "Ask about labeling pipeline",
        }

    def test_success_returns_both_true(self):
        pipeline = HiringSignalPipeline(
            anthropic_client=MagicMock(),
            post_slack_fn=_noop_slack,
            update_sf_fn=_ok_sf,
        )
        status = pipeline.deliver("Acme", "001ABC", self._result())
        self.assertTrue(status["slack"])
        self.assertTrue(status["salesforce"])
        self.assertNotIn("errors", status)

    def test_slack_failure_surfaced_explicitly(self):
        def bad_slack(*args, **kwargs):
            raise RuntimeError("Webhook unreachable")

        pipeline = HiringSignalPipeline(
            anthropic_client=MagicMock(),
            post_slack_fn=bad_slack,
            update_sf_fn=_ok_sf,
        )
        status = pipeline.deliver("Acme", "001ABC", self._result())
        self.assertFalse(status["slack"])
        self.assertTrue(status["salesforce"])
        self.assertIn("errors", status)
        self.assertTrue(any("slack" in e for e in status["errors"]))

    def test_salesforce_false_return_surfaced_explicitly(self):
        pipeline = HiringSignalPipeline(
            anthropic_client=MagicMock(),
            post_slack_fn=_noop_slack,
            update_sf_fn=lambda account_id, fields: False,
        )
        status = pipeline.deliver("Acme", "001ABC", self._result())
        self.assertTrue(status["slack"])
        self.assertFalse(status["salesforce"])
        self.assertIn("errors", status)

    def test_salesforce_exception_surfaced_explicitly(self):
        def bad_sf(account_id, fields):
            raise ConnectionError("SF session expired")

        pipeline = HiringSignalPipeline(
            anthropic_client=MagicMock(),
            post_slack_fn=_noop_slack,
            update_sf_fn=bad_sf,
        )
        status = pipeline.deliver("Acme", "001ABC", self._result())
        self.assertFalse(status["salesforce"])
        self.assertIn("errors", status)
        self.assertTrue(any("salesforce" in e for e in status["errors"]))

    def test_both_failures_captured(self):
        def bad_slack(*args, **kwargs):
            raise RuntimeError("Slack down")

        pipeline = HiringSignalPipeline(
            anthropic_client=MagicMock(),
            post_slack_fn=bad_slack,
            update_sf_fn=lambda *a, **k: False,
        )
        status = pipeline.deliver("Acme", "001ABC", self._result())
        self.assertFalse(status["slack"])
        self.assertFalse(status["salesforce"])
        self.assertEqual(len(status["errors"]), 2)

    def test_deliver_does_not_raise(self):
        """deliver() must never raise — failures belong in the status dict."""
        def exploding_slack(*args, **kwargs):
            raise SystemError("Total meltdown")

        def exploding_sf(*args, **kwargs):
            raise SystemError("Total meltdown")

        pipeline = HiringSignalPipeline(
            anthropic_client=MagicMock(),
            post_slack_fn=exploding_slack,
            update_sf_fn=exploding_sf,
        )
        try:
            pipeline.deliver("Acme", "001ABC", self._result())
        except Exception as e:
            self.fail(f"deliver() raised unexpectedly: {e}")


# ---------------------------------------------------------------------------
# Orchestrator — run()
# ---------------------------------------------------------------------------

class TestRun(unittest.TestCase):

    def _full_pipeline(self, claude_response=None, jobs=None):
        if claude_response is None:
            claude_response = {
                "signal_strength": "HIGH",
                "open_ml_roles": 2,
                "key_signals": ["training data", "fine-tuning"],
                "recommended_angle": "Lead with data labeling",
            }
        if jobs is None:
            jobs = [
                _job("ML Engineer", "fine-tuning models with training data"),
                _job("Data Scientist", "training data annotation"),
            ]
        return HiringSignalPipeline(
            anthropic_client=_mock_claude(claude_response),
            jsearch_fn=lambda p: jobs,
            post_slack_fn=_noop_slack,
            update_sf_fn=_ok_sf,
        )

    def test_run_includes_delivery_status(self):
        result = self._full_pipeline().run("Acme Corp", "001ABC")
        self.assertIn("delivery", result)
        self.assertIn("slack", result["delivery"])
        self.assertIn("salesforce", result["delivery"])

    def test_run_includes_signal_result(self):
        result = self._full_pipeline().run("Acme Corp", "001ABC")
        self.assertIn("signal_strength", result)
        self.assertIn("key_signals", result)
        self.assertIn("recommended_angle", result)

    def test_run_sanitizes_company_name(self):
        captured_query = {}

        def capture(params):
            captured_query["q"] = params["query"]
            return []

        pipeline = HiringSignalPipeline(
            anthropic_client=MagicMock(),
            jsearch_fn=capture,
            post_slack_fn=_noop_slack,
            update_sf_fn=_ok_sf,
        )
        pipeline.run('Acme "Corp"\nInc', "001ABC")
        self.assertNotIn('"', captured_query["q"])
        self.assertNotIn("\n", captured_query["q"])

    def test_run_delivery_failure_does_not_raise(self):
        pipeline = HiringSignalPipeline(
            anthropic_client=_mock_claude({
                "signal_strength": "MEDIUM",
                "open_ml_roles": 1,
                "key_signals": ["training data"],
                "recommended_angle": "Follow up",
            }),
            jsearch_fn=lambda p: [_job("ML Engineer", "training data")],
            post_slack_fn=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")),
            update_sf_fn=lambda *a, **k: False,
        )
        try:
            result = pipeline.run("Acme Corp", "001ABC")
        except Exception as e:
            self.fail(f"run() raised on delivery failure: {e}")

        self.assertFalse(result["delivery"]["slack"])
        self.assertFalse(result["delivery"]["salesforce"])


if __name__ == "__main__":
    unittest.main()
