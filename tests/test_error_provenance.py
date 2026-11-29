"""Read failures do not describe the outcome of preceding inputs (fake browser)."""
import tempfile
import unittest

from browser_workstation.core import Controller, CoreError
from browser_workstation.errors import BrowserError
from test_core_capabilities import CapabilityBackend
from test_core import FaultingConnection
from unittest.mock import Mock


class ErrorProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.backend = CapabilityBackend()
        self.core = Controller(self.backend, self.temp.name)

    def tearDown(self):
        self.core.close()
        self.temp.cleanup()

    def call(self, method, params=None):
        return self.core.dispatch(method, params or {}, "test-actor")

    def context(self):
        lease = self.call("acquire", {"page_id": 1})
        observation = self.call("observe", {"page_id": 1})
        return {"page_id": 1, "lease_token": lease["lease_token"],
                "expected_epoch": observation["epoch"], "observation_token": observation["observation_token"],
                "request_id": "accepted-input", "target": {"role": "button", "name": "Submit"}}

    def fail_reads(self, count=3, diagnostics=None):
        for _ in range(count):
            error = BrowserError("stale_snapshot", "arbitrary backend text is not exposed")
            error.diagnostics = diagnostics
            self.backend.read_failures.append(error)

    def test_accepted_navigation_then_failed_observation_keeps_action_receipt(self):
        params = self.context()
        self.backend.after_execute = lambda: self.backend.pages[1].update(url="http://127.0.0.1/destination", document_id="new-document")
        self.backend.post_errors = [BrowserError("stale_snapshot", "navigation race") for _ in range(3)]
        accepted = self.call("click", params)
        self.assertTrue(accepted["ok"], accepted)
        self.assertTrue(accepted["dispatched"])
        self.assertTrue(accepted["input_acknowledged"])
        self.fail_reads()
        observed = self.call("observe", {"page_id": 1})
        self.assertEqual(observed["operation"], "observe")
        self.assertEqual(observed["failure_stage"], "observation")
        self.assertEqual(observed["prior_action_outcome"], "not_evaluated")
        self.assertFalse(observed["automatic_replay_allowed"])
        receipt = self.call("receipt", {"request_id": params["request_id"]})["receipt"]
        self.assertEqual(receipt["state"], "succeeded")
        self.assertEqual(receipt["dispatch_attempts"], 1)
        duplicate = self.call("click", params)
        self.assertTrue(duplicate["replayed"])
        self.assertEqual(len(self.backend.calls), 1)

    def test_mutation_preflight_failure_has_no_receipt_or_input(self):
        params = self.context()
        self.fail_reads(count=2)
        result = self.call("click", params)
        self.assertFalse(result["dispatched"])
        self.assertFalse(result["input_acknowledged"])
        self.assertEqual(result["failure_stage"], "preflight")
        self.assertEqual(len(self.backend.calls), 0)
        self.assertEqual(self.core._db.execute("select count(*) from actions").fetchone()[0], 0)

    def test_invalid_observation_token_is_preflight_not_input(self):
        params = self.context()
        params["observation_token"] = "missing"
        result = self.call("click", params)
        self.assertEqual(result["failure_stage"], "preflight")
        self.assertFalse(result["automatic_replay_allowed"])
        self.assertEqual(self.backend.calls, [])

    def test_diagnostics_preserve_only_bounded_reason_and_counts(self):
        self.fail_reads(diagnostics={"reason": "frame_url_mismatch", "phase": "frame_identity", "frame_count": 3,
                                     "url": "https://secret.invalid/?token=private", "frame_id": "private",
                                     "missing_context_count": True, "after_frame_count": 10001})
        result = self.call("observe", {"page_id": 1})
        self.assertEqual(result["error"]["diagnostics"],
                         {"reason": "frame_url_mismatch", "phase": "frame_identity", "frame_count": 3})
        self.assertNotIn("private", str(result))

    def test_untrusted_reason_text_is_not_forwarded(self):
        self.fail_reads(diagnostics={"reason": "https://private.invalid", "phase": "x" * 200})
        result = self.call("observe", {"page_id": 1})
        self.assertNotIn("diagnostics", result["error"])

    def test_invalid_method_still_returns_validation_error(self):
        result = self.call(["observe"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["operation"], "unknown")

    def fail_completion_journal(self):
        self.core._db = FaultingConnection(self.core._db, lambda sql: sql.startswith("UPDATE actions SET state=?"))

    def assert_failed_journal_never_replays(self, params, result, acknowledged):
        self.assertEqual(result["error"]["code"], "JOURNAL_UNAVAILABLE", result)
        self.assertTrue(result["error"]["ambiguous"])
        self.assertIs(result["dispatched"], True)
        self.assertIs(result["input_acknowledged"], acknowledged)
        self.assertEqual(result["failure_stage"], "journal_after_dispatch")
        self.assertFalse(result["automatic_replay_allowed"])
        replay = self.call("click", params)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["receipt"]["state"], "in_flight")
        self.assertEqual(replay["receipt"]["dispatch_attempts"], 1)
        self.assertFalse(self.call("status")["journal_available"])

    def test_acknowledged_input_then_observation_error_and_journal_failure_preserves_provenance(self):
        params = self.context()
        self.backend.post_errors = [BrowserError("backend_error", "post-input read failed")]
        self.fail_completion_journal()
        result = self.call("click", params)
        self.assert_failed_journal_never_replays(params, result, True)
        self.assertEqual(len(self.backend.calls), 1)
        self.assertIn("Submitted exactly once", self.backend.pages[1]["snapshot"])

    def test_uncertain_backend_input_then_journal_failure_is_not_reported_as_preflight(self):
        params = self.context()
        self.backend.execute_error = BrowserError("timeout", "response lost", ambiguous=True)
        self.fail_completion_journal()
        result = self.call("click", params)
        self.assert_failed_journal_never_replays(params, result, False)
        self.assertEqual(len(self.backend.calls), 1)
        self.assertIn("Submitted exactly once", self.backend.pages[1]["snapshot"])

    def test_unexpected_backend_exception_then_journal_failure_retains_dispatch_boundary(self):
        params = self.context()
        self.backend.execute = Mock(side_effect=RuntimeError("unexpected fixture error"))
        self.fail_completion_journal()
        result = self.call("click", params)
        self.assert_failed_journal_never_replays(params, result, False)
        self.assertEqual(self.backend.execute.call_count, 1)

    def test_outer_ambiguous_failure_without_provenance_stays_unknown(self):
        result = self.core._failure_context("click", CoreError("JOURNAL_UNAVAILABLE", "fixture", ambiguous=True))
        self.assertIsNone(result["dispatched"])
        self.assertIsNone(result["input_acknowledged"])
        self.assertEqual(result["failure_stage"], "uncertain")
        self.assertFalse(result["automatic_replay_allowed"])


if __name__ == "__main__":
    unittest.main()
