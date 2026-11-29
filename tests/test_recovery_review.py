"""Independent adversarial regressions for public recovery coordination.

Uses deterministic browser fixtures and a real disposable SQLite ledger only.
"""
import hashlib
import tempfile
import unittest

from browser_workstation.core import Controller
from browser_workstation.errors import BrowserError
from tests.test_core import FakeBackend, Clock


class RecoveryReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.backend = FakeBackend()
        self.clock = Clock()
        self.core = Controller(self.backend, self.temp.name, clock=self.clock)

    def tearDown(self):
        self.core.close()
        self.temp.cleanup()

    def call(self, method, params=None, client="agent-a"):
        return self.core.dispatch(method, params or {}, client)

    def test_foreign_reconnect_cannot_replace_draining_read_without_a_lease(self):
        self.backend.connection_status = lambda: {
            "transport": "connected", "browser_connection": "connected",
            "read_recovery": {"state": "draining", "pending_read_count": 1,
                              "outstanding_request_count": 1, "automatic_reconnect_allowed": False}}
        self.backend.read_failures = [BrowserError("read_timeout", "fixture")]
        timed_out = self.call("observe", {"page_id": 1})
        self.assertEqual(timed_out["error"]["code"], "READ_TIMEOUT")
        previous_epoch = self.core.epoch
        result = self.call("reconnect", client="agent-b")
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["code"], "READ_PENDING")
        self.assertEqual(self.backend.reconnections, 0)
        self.assertEqual(self.core.epoch, previous_epoch)

    def test_completed_upstream_deadline_retains_typed_code_and_does_not_reconnect(self):
        self.backend.read_failures = [BrowserError("operation_timeout", "fixture")]
        result = self.call("observe", {"page_id": 1})
        self.assertEqual(result["error"]["code"], "OPERATION_TIMEOUT")
        self.assertNotEqual(result["error"]["category"], "connection_failure")
        self.assertEqual(self.backend.observe_count, 1)
        self.assertEqual(self.backend.reconnections, 0)

    def test_reconnect_preserves_unsurfaced_late_terminal_notice(self):
        self.backend.connection_status = lambda: {
            "transport": "connected", "browser_connection": "connected",
            "read_recovery": {"state": "ready", "pending_read_count": 0,
                              "outstanding_request_count": 0,
                              "late_terminal_notice_pending": True, "last_late_code": "policy_denied"}}
        previous_epoch = self.core.epoch
        result = self.call("reconnect", client="agent-b")
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["code"], "POLICY_DENIED")
        self.assertEqual(result["recovery"]["state"], "stopped_for_operation")
        self.assertEqual(self.backend.reconnections, 0)
        self.assertEqual(self.core.epoch, previous_epoch)

    def test_reconnect_does_not_treat_missing_health_as_proven_quiescence(self):
        for status in (None, {}, {"read_recovery": {}}, {"read_recovery": {"state": "unknown"}}):
            with self.subTest(status=status):
                self.backend.connection_status = lambda: status
                previous_epoch = self.core.epoch
                result = self.call("reconnect")
                self.assertFalse(result["ok"], result)
                self.assertEqual(result["error"]["code"], "PROTOCOL_ERROR")
                self.assertEqual(self.backend.reconnections, 0)
                self.assertEqual(self.core.epoch, previous_epoch)

    def test_complete_frame_coverage_resolves_prior_partial_incident(self):
        self.backend.pages[1]["accessibility_coverage"] = {
            "state": "partial", "authoritative_frame_count": 2, "mapped_frame_count": 1,
            "missing_frame_count": 1, "reason": "missing_document_roots"}
        partial = self.call("observe", {"page_id": 1})
        incident = partial["recovery"]["incident"]["incident_id"]
        self.backend.pages[1]["accessibility_coverage"].update(
            state="complete", mapped_frame_count=2, missing_frame_count=0)
        complete = self.call("observe", {"page_id": 1})
        self.assertEqual(complete["page"]["accessibility_coverage"]["state"], "complete")
        result = self.call("recovery_plan", {"incident_id": incident})
        self.assertEqual(result["plan"]["state"], "ready", result)
        self.assertEqual(result["plan"]["incident"]["state"], "resolved")

    def test_unknown_coverage_does_not_resolve_partial_incident(self):
        self.backend.pages[1]["accessibility_coverage"] = {"state": "partial"}
        partial = self.call("observe", {"page_id": 1})
        incident = partial["recovery"]["incident"]["incident_id"]
        self.backend.pages[1]["accessibility_coverage"] = {"state": "unknown"}
        self.call("observe", {"page_id": 1})
        result = self.call("recovery_plan", {"incident_id": incident})
        self.assertEqual(result["plan"]["state"], "partial_observation")

    def test_recycled_page_number_cannot_reconcile_original_unknown_target(self):
        lease = self.call("acquire", {"page_id": 1})
        observed = self.call("observe", {"page_id": 1})
        self.backend.execute_error = BrowserError("transport_timeout", "fixture", ambiguous=True)
        uncertain = self.call("click", {
            "page_id": 1, "lease_token": lease["lease_token"], "expected_epoch": observed["epoch"],
            "observation_token": observed["observation_token"], "request_id": "unknown-original",
            "target": {"role": "button", "name": "Submit"}})
        self.assertEqual(uncertain["receipt"]["state"], "unknown")
        self.backend.epoch = "different-browser-epoch"
        self.backend.pages[1]["target_id"] = hashlib.sha256(b"unrelated-target").hexdigest()
        self.backend.pages[1]["document_id"] = "unrelated-document"
        fresh = self.call("observe", {"page_id": 1})
        reconciled = self.call("reconcile", {
            "page_id": 1, "expected_epoch": fresh["epoch"], "observation_token": fresh["observation_token"],
            "request_id": "unknown-original", "observed_outcome": "not_executed"})
        self.assertFalse(reconciled["ok"], reconciled)
        self.assertEqual(reconciled["error"]["code"], "RECONCILIATION_TARGET_MISMATCH")
        receipt = self.call("receipt", {"request_id": "unknown-original"})
        self.assertIsNone(receipt["receipt"]["reconciliation"])
        self.assertEqual(len(self.backend.calls), 1)

    def test_unknown_action_and_request_id_survive_explicit_owned_reconnect(self):
        lease = self.call("acquire", {"page_id": 1})
        observed = self.call("observe", {"page_id": 1})
        params = {
            "page_id": 1, "lease_token": lease["lease_token"], "expected_epoch": observed["epoch"],
            "observation_token": observed["observation_token"], "request_id": "owned-unknown",
            "target": {"role": "button", "name": "Submit"}}
        self.backend.execute_error = BrowserError("transport_timeout", "fixture", ambiguous=True)
        self.assertEqual(self.call("click", params)["receipt"]["state"], "unknown")
        # No transport handler is pending in this fixture: the explicit owner
        # reconnect may recover observation, but must not erase its receipt.
        self.assertTrue(self.call("reconnect")["ok"])
        fresh = self.call("observe", {"page_id": 1})
        self.assertTrue(fresh["ok"])
        repeated = self.call("click", params)
        self.assertTrue(repeated["replayed"])
        self.assertFalse(repeated["dispatched"])
        self.assertEqual(repeated["receipt"]["state"], "unknown")
        self.assertEqual(len(self.backend.calls), 1)
        plan = self.call("recovery_plan", {"page_id": 1})["plan"]
        self.assertEqual(plan["state"], "reconciliation_required")
        self.assertFalse(plan["automatic_replay_allowed"])

    def test_identity_rebind_cannot_turn_unknown_into_failed(self):
        lease = self.call("acquire", {"page_id": 1})
        observed = self.call("observe", {"page_id": 1})
        self.backend.execute_error = BrowserError("transport_timeout", "fixture", ambiguous=True)
        original = self.call("click", {
            "page_id": 1, "lease_token": lease["lease_token"], "expected_epoch": observed["epoch"],
            "observation_token": observed["observation_token"], "request_id": "preserved-unknown",
            "target": {"role": "button", "name": "Submit"}})
        self.backend.epoch = "new-epoch"
        self.backend.read_failures = [BrowserError("stale_snapshot", "fixture")]
        result = self.call("observe", {"page_id": 1})
        self.assertTrue(result["ok"])
        receipt = self.call("receipt", {"request_id": "preserved-unknown"})["receipt"]
        self.assertEqual(receipt, original["receipt"])
        self.assertEqual(len(self.backend.calls), 1)

    def test_denied_observation_plan_does_not_offer_another_control_path(self):
        self.backend.read_failures = [BrowserError("policy_denied", "private fixture detail")]
        observed = self.call("observe", {"page_id": 1})
        plan = self.call("recovery_plan", {"page_id": 1})["plan"]
        self.assertEqual(plan["state"], "stopped_for_operation")
        self.assertIsNone(plan["next_action"]["tool"])
        self.assertFalse(plan["automatic_reconnect_allowed"])
        self.assertEqual(self.backend.observe_count, 1)
        self.assertFalse(observed["dispatched"])
        self.assertEqual(observed["prior_action_outcome"], "not_evaluated")


if __name__ == "__main__":
    unittest.main()
