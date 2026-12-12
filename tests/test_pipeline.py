"""Tests for the deterministic parts (validation, extraction, routing, escalation).

The LLM is replaced by a stub, so these run offline and for free:
python -m unittest discover -s tests
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from arcvault import config  # noqa: E402
from arcvault.llm import LLMError  # noqa: E402
from arcvault.pipeline import (  # noqa: E402
    billing_error_amount, decide_route, process_message, reconcile_identifiers,
    regex_entities, validate_classification)

MSG1 = "Hi, I tried logging in this morning and keep getting a 403 error. My account is arcvault.io/user/jsmith. This started after your update last Tuesday."
MSG3 = "Invoice #8821 shows a charge of $1,240 but our contract rate is $980/month. Can someone look into this?"
MSG5 = "Your dashboard stopped loading for us around 2pm EST. Checked our end — it's definitely on yours. Multiple users affected."


def cls(category, confidence=0.95, priority="High"):
    return {"category": category, "priority": priority, "confidence": confidence, "rationale": ""}


class StubLLM:
    """Returns canned responses in order; raises LLMError for 'fail'."""
    model = "stub"

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def chat_json(self, system, user, validator, step):
        r = self.responses.pop(0)
        self.calls.append({"step": step})
        if r == "fail":
            raise LLMError("boom")
        return validator(r)


class TestValidation(unittest.TestCase):
    def test_rejects_unknown_category(self):
        with self.assertRaises(ValueError):
            validate_classification({"category": "Spam", "priority": "Low", "confidence": 0.9})

    def test_normalises_percent_confidence(self):
        out = validate_classification({"category": "Bug Report", "priority": "Low", "confidence": 85})
        self.assertEqual(out["confidence"], 0.85)
        out = validate_classification({"category": "Bug Report", "priority": "Low", "confidence": "85%"})
        self.assertEqual(out["confidence"], 0.85)


class TestExtraction(unittest.TestCase):
    def test_regex_entities(self):
        self.assertEqual(regex_entities(MSG1)["error_codes"], ["403"])
        self.assertEqual(regex_entities(MSG1)["account_ids"], ["arcvault.io/user/jsmith"])
        rx = regex_entities(MSG3)
        self.assertEqual(rx["invoice_numbers"], ["#8821"])
        self.assertEqual(rx["amounts"], ["$1,240", "$980"])

    def test_hallucinated_id_is_dropped_and_missed_id_added(self):
        llm_ids = {"account_ids": [], "invoice_numbers": ["#9999"], "error_codes": [],
                   "amounts": ["$1,240"], "other": []}
        ids, flags = reconcile_identifiers(llm_ids, MSG3)
        self.assertNotIn("#9999", ids["invoice_numbers"])
        self.assertIn("#8821", ids["invoice_numbers"])
        self.assertIn("$980", ids["amounts"])
        self.assertTrue(any("dropped" in f for f in flags))


    def test_amounts_deduplicated_by_value(self):
        # Real run: LLM returned "$980/month"; regex found "$980" -> must not duplicate.
        llm_ids = {"account_ids": [], "invoice_numbers": ["#8821"], "error_codes": [],
                   "amounts": ["$1,240", "$980/month"], "other": []}
        ids, _ = reconcile_identifiers(llm_ids, MSG3)
        self.assertEqual(ids["amounts"], ["$1,240", "$980/month"])


class TestRouting(unittest.TestCase):
    def test_standard_routes(self):
        for cat, q in config.ROUTING_MAP.items():
            if cat in config.ALWAYS_ESCALATE_CATEGORIES:
                continue
            r = decide_route(cls(cat), {}, "plain message")
            self.assertEqual(r["final_queue"], q)
            self.assertFalse(r["escalated"])

    def test_low_confidence_falls_back_to_human(self):
        r = decide_route(cls("Bug Report", 0.55), {}, "something odd")
        self.assertTrue(r["escalated"])
        self.assertEqual(r["final_queue"], config.QUEUE_ESCALATION)
        self.assertEqual(r["intended_queue"], config.QUEUE_ENGINEERING)

    def test_outage_category_and_phrase_escalate(self):
        r = decide_route(cls("Incident/Outage"), {}, MSG5)
        self.assertTrue(r["escalated"])
        self.assertTrue(any("multiple users affected" in x for x in r["escalation_reasons"]))
        # phrase alone escalates even if the LLM under-classified it
        r = decide_route(cls("Bug Report"), {}, "total outage here")
        self.assertTrue(r["escalated"])

    def test_billing_threshold(self):
        self.assertEqual(billing_error_amount(["$1,240", "$980"]), 260.0)
        r = decide_route(cls("Billing Issue"), {"amounts": ["$1,240", "$980"]}, MSG3)
        self.assertFalse(r["escalated"])  # $260 discrepancy is under $500
        r = decide_route(cls("Billing Issue"), {"amounts": ["$2,000", "$900"]}, "charged $2,000 not $900")
        self.assertTrue(r["escalated"])
        old = config.BILLING_ESCALATION_BASIS
        try:
            config.BILLING_ESCALATION_BASIS = "max_amount"
            r = decide_route(cls("Billing Issue"), {"amounts": ["$1,240", "$980"]}, MSG3)
            self.assertTrue(r["escalated"])
        finally:
            config.BILLING_ESCALATION_BASIS = old


class TestPipelineFailSafe(unittest.TestCase):
    ENRICH = {"core_issue": "x", "identifiers": {}, "urgency_signal": "High", "summary": "s"}

    def test_llm_failure_escalates(self):
        rec = process_message(StubLLM("fail", self.ENRICH), MSG1, "Email")
        self.assertTrue(rec["escalated"])
        self.assertIn("classification_failed", rec["meta"]["quality_flags"])
        self.assertEqual(rec["identifiers"]["error_codes"], ["403"])  # regex still works

    def test_happy_path(self):
        rec = process_message(StubLLM(cls("Bug Report", 0.93), self.ENRICH), MSG1, "Email")
        self.assertEqual(rec["final_queue"], config.QUEUE_ENGINEERING)
        self.assertFalse(rec["escalated"])


if __name__ == "__main__":
    unittest.main()
