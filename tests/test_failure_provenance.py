"""Durable failure provenance against SQLite and deterministic metadata fixtures.

No browser, profile, credentials, network connection or installed state is used.
"""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from browser_workstation.backend import classify_failure
from browser_workstation.core import Controller
from browser_workstation.errors import BrowserError
from browser_workstation.feedback import FeedbackService
from browser_workstation.recovery import RecoveryJournal, safe_failure_diagnostics
from tests.test_core import FakeBackend
from tests.test_denial_provenance import fixture_backend, identity


DIAGNOSTICS = {"phase": "document_identity", "reason": "frame_origin_unverified",
               "target_id": "b" * 64, "document_id": "a" * 64}


class FailureProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.core = None

    def tearDown(self):
        if self.core:
            self.core.close()
        self.temp.cleanup()

    def create(self, backend=None):
        if self.core:
            self.core.close()
        self.core = Controller(backend or FakeBackend(), self.temp.name)
        return self.core

    @staticmethod
    def wrapped_failures():
        upstream = classify_failure("permission denied https://private.invalid/?secret=DO_NOT_STORE", True)
        local = BrowserError("frame_identity_unverified", "The frame identity is unavailable.")
        local.diagnostics = dict(DIAGNOSTICS)
        for error in (upstream, local):
            expected = dict(error.diagnostics)
            error.diagnostics.update(url="https://private.invalid", raw="DO_NOT_STORE", frame_count=True)
            yield error, expected

    def test_google_execute_final_page_wrapper_preserves_diagnostics_and_acknowledgment(self):
        for original, expected in self.wrapped_failures():
            with self.subTest(code=original.code):
                backend = fixture_backend()
                # Real GoogleBackend.execute reaches _tool exactly once, then
                # the final post-input _page call fails (not preflight).
                backend._page.side_effect = [{"id": 1, "url": identity()["url"]}, original]
                with self.assertRaises(BrowserError) as caught:
                    backend.execute("click", 1, {"uid": "1_2"})
                failure = caught.exception
                self.assertIsNot(failure, original)
                self.assertEqual(failure.code, original.code)
                self.assertEqual(failure.diagnostics, expected)
                self.assertTrue(failure.ambiguous)
                self.assertTrue(failure.input_acknowledged)
                self.assertEqual(backend._page.call_count, 2)
                backend._tool.assert_called_once_with("click", {"pageId": 1, "uid": "1_2", "includeSnapshot": False}, mutation=True)
                self.assertNotIn("DO_NOT_STORE", json.dumps(failure.diagnostics))

    def test_google_new_page_post_creation_wrapper_preserves_diagnostics_and_uncertainty(self):
        for original, expected in self.wrapped_failures():
            with self.subTest(code=original.code):
                backend = fixture_backend()
                # Real new_page performs creation, then its second inventory
                # raises the exact failure being reviewed.
                backend.list_pages.side_effect = [[{"id": 1}], original]
                with self.assertRaises(BrowserError) as caught:
                    backend.new_page(identity()["url"])
                failure = caught.exception
                self.assertIsNot(failure, original)
                self.assertEqual(failure.code, original.code)
                self.assertEqual(failure.diagnostics, expected)
                self.assertTrue(failure.ambiguous)
                self.assertEqual(backend.list_pages.call_count, 2)
                backend._tool.assert_called_once_with("new_page", {"url": identity()["url"], "background": True,
                    "timeout": int(backend.timeout * 800)}, mutation=True)
                self.assertNotIn("DO_NOT_STORE", json.dumps(failure.diagnostics))

    def fail_first_observation(self):
        backend = fixture_backend()
        raw = identity()
        raw["frames"].append({"security_origin": "null"})
        backend._browser_request.return_value = raw
        self.create(backend)
        result = self.core.dispatch("observe", {"page_id": 1}, "actor-a")
        self.assertFalse(result["ok"])
        self.assertFalse(result["dispatched"])
        self.assertEqual(result["error"]["code"], "FRAME_IDENTITY_UNVERIFIED")
        self.assertEqual(result["error"]["diagnostics"], DIAGNOSTICS)
        backend._tool.assert_not_called()
        self.assertFalse(self.core._observations)
        return result

    def test_uncached_identity_reason_survive_controller_restart_and_actor_plan(self):
        original = self.fail_first_observation()["recovery"]["incident"]
        self.assertEqual(original["diagnostics"], DIAGNOSTICS)
        self.assertEqual(original["target_id"], "b" * 64)
        self.create()
        history = self.core.dispatch("recovery_status", {}, "actor-a")["incidents"]
        self.assertEqual(history, [original])
        plan = self.core.dispatch("recovery_plan", {"incident_id": original["incident_id"]}, "actor-a")["plan"]
        self.assertEqual(plan["incident"]["diagnostics"], DIAGNOSTICS)
        self.assertEqual(plan["incident"]["category"], "frame_identity_validation")
        self.assertFalse(plan["automatic_reconnect_allowed"])
        self.assertFalse(plan["automatic_replay_allowed"])
        self.assertFalse(self.core.dispatch("recovery_plan", {"incident_id": original["incident_id"]}, "actor-b")["ok"])

    def test_local_failure_gets_frame_plan_and_only_verified_fresh_observation_resolves(self):
        result = self.fail_first_observation()
        self.assertEqual(result["recovery"]["state"], "frame_identity_unverified")
        self.assertEqual(self.core.backend._browser_request.call_count, 1)
        self.core.backend._browser_request.return_value = identity()
        fresh = self.core.dispatch("observe", {"page_id": 1}, "actor-a")
        self.assertTrue(fresh["ok"], fresh)
        incident = self.core.dispatch("recovery_status", {}, "actor-a")["incidents"][0]
        self.assertEqual(incident["state"], "resolved")
        self.assertEqual(incident["diagnostics"], DIAGNOSTICS)

    def test_snapshot_cache_or_lease_is_not_needed_for_true_scope_denial_identity(self):
        backend = fixture_backend()
        raw = identity()
        raw["frames"].append({"security_origin": "https://outside.invalid"})
        backend._browser_request.return_value = raw
        self.create(backend)
        result = self.core.dispatch("observe", {"page_id": 1}, "actor-a")
        self.assertEqual(result["error"]["code"], "ACCESS_DENIED")
        self.assertEqual(result["recovery"]["state"], "stopped_for_operation")
        self.assertEqual(result["recovery"]["incident"]["diagnostics"],
                         {**DIAGNOSTICS, "reason": "frame_origin_outside_scope"})
        backend._tool.assert_not_called()

    def test_failed_helper_reply_never_claims_supplied_target_or_document_identity(self):
        backend = fixture_backend()
        backend._browser_request.return_value = {"ok": False, "error": "access_denied",
            "diagnostics": {**DIAGNOSTICS, "reason": "frame_origin_unverified"}}
        self.create(backend)
        result = self.core.dispatch("observe", {"page_id": 1}, "actor-a")
        self.assertEqual(result["error"]["code"], "ACCESS_DENIED")
        self.assertEqual(result["recovery"]["incident"]["diagnostics"],
                         {"phase": "document_identity", "reason": "helper_identity_access_denied"})
        self.assertIsNone(result["recovery"]["incident"]["target_id"])

    def test_opaque_frame_blocks_input_even_with_a_previously_valid_observation_and_lease(self):
        backend = fixture_backend()
        self.create(backend)
        lease = self.core.dispatch("acquire", {"page_id": 1}, "actor-a")
        observation = self.core.dispatch("observe", {"page_id": 1}, "actor-a")
        self.assertTrue(lease["ok"] and observation["ok"])
        raw = identity()
        raw["frames"].append({"security_origin": "null"})
        backend._browser_request.return_value = raw
        backend._tool.reset_mock()
        result = self.core.dispatch("fill", {"page_id": 1, "lease_token": lease["lease_token"],
            "expected_epoch": observation["epoch"], "observation_token": observation["observation_token"],
            "request_id": "must-not-dispatch", "target": {"role": "textbox", "name": "Password"},
            "value": "synthetic-value"}, "actor-a")
        self.assertEqual(result["error"]["code"], "FRAME_IDENTITY_UNVERIFIED")
        self.assertFalse(result["dispatched"])
        self.assertEqual(result["error"]["diagnostics"], DIAGNOSTICS)
        self.assertEqual(self.core._db.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 0)
        backend._tool.assert_not_called()

    def test_post_input_identity_failure_preserves_provenance_and_unknown_receipt_after_restart(self):
        class PostFailureBackend(FakeBackend):
            def execute(self, operation, page_id, args):
                result = super().execute(operation, page_id, args)
                error = BrowserError("frame_identity_unverified", "private")
                error.diagnostics = {**DIAGNOSTICS, "target_id": self.pages[page_id]["target_id"]}
                self.read_failures = [error]
                return result
        backend = PostFailureBackend()
        self.create(backend)
        lease = self.core.dispatch("acquire", {"page_id": 1}, "actor-a")
        observed = self.core.dispatch("observe", {"page_id": 1}, "actor-a")
        result = self.core.dispatch("click", {"page_id": 1, "lease_token": lease["lease_token"],
            "expected_epoch": observed["epoch"], "observation_token": observed["observation_token"],
            "request_id": "accepted-once", "target": {"role": "button", "name": "Submit"}}, "actor-a")
        self.assertTrue(result["dispatched"])
        self.assertTrue(result["input_acknowledged"])
        self.assertEqual(result["failure_stage"], "post_action_observation")
        self.assertEqual(result["receipt"]["state"], "unknown")
        self.assertEqual(result["error"]["diagnostics"]["reason"], "frame_origin_unverified")
        original = result["recovery"]["incident"]
        self.assertEqual(len(backend.calls), 1)
        self.create()
        self.assertEqual(self.core.dispatch("recovery_status", {}, "actor-a")["incidents"], [original])
        receipt = self.core.dispatch("receipt", {"request_id": "accepted-once"}, "actor-a")["receipt"]
        self.assertEqual(receipt["state"], "unknown")
        self.assertEqual(receipt["error_code"], "FRAME_IDENTITY_UNVERIFIED")
        self.assertEqual(receipt["dispatch_attempts"], 1)

    def test_malformed_and_secret_diagnostics_never_reach_response_sqlite_or_feedback(self):
        backend = FakeBackend()
        failure = BrowserError("frame_identity_unverified", "DO_NOT_STORE_MESSAGE")
        failure.diagnostics = {"phase": "private_phase_secret", "reason": "password_secret_token",
            "target_id": "https://private.invalid/?secret=DO_NOT_STORE", "document_id": ["DO_NOT_STORE"],
            "read_token": "A" * 64, "frame_count": True, "before_frame_count": -1,
            "missing_context_count": 10001, "retry_after_ms": 3600001, "pending_read": 1,
            "url": "https://private.invalid", "message": "DO_NOT_STORE", "raw": {"secret": "DO_NOT_STORE"}}
        backend.read_failures = [failure]
        self.create(backend)
        result = self.core.dispatch("observe", {"page_id": 1}, "actor-a")
        self.assertNotIn("diagnostics", result["error"])
        self.assertEqual(result["recovery"]["incident"]["diagnostics"], {})
        service = FeedbackService(Path(self.temp.name) / "feedback")
        try:
            service.record_result("observe", result, "actor-a")
            serialized = json.dumps(result) + "\n".join(self.core._db.iterdump()) + "\n".join(service.db.iterdump())
        finally:
            service.close()
        for value in ("DO_NOT_STORE", "private.invalid", "private_phase_secret", "password_secret_token"):
            self.assertNotIn(value, serialized)

    def test_allowlist_keeps_only_strict_typed_fixed_values(self):
        value = {**DIAGNOSTICS, "frame_count": 10000, "oldest_pending_ms": 3600000,
                 "pending_read": False, "extra": "forbidden"}
        self.assertEqual(safe_failure_diagnostics(value), {k: v for k, v in value.items() if k != "extra"})
        for malformed in (None, [], "secret", 3):
            self.assertEqual(safe_failure_diagnostics(malformed), {})

    def test_incident_failure_and_provenance_rollback_together(self):
        self.create()
        self.core._db.execute("CREATE TRIGGER fail_provenance_event BEFORE INSERT ON recovery_events BEGIN SELECT RAISE(FAIL,'fixture disk error'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.core._recovery.failure("actor-a", "observe", "FRAME_IDENTITY_UNVERIFIED", "e", 1, diagnostics=DIAGNOSTICS)
        self.assertEqual(self.core._db.execute("SELECT COUNT(*) FROM recovery_incidents").fetchone()[0], 0)
        self.assertEqual(self.core._db.execute("SELECT COUNT(*) FROM recovery_events").fetchone()[0], 0)

    def test_later_reason_or_missing_details_cannot_overwrite_initial_provenance(self):
        self.create()
        journal = self.core._recovery
        first = journal.failure("actor-a", "observe", "ACCESS_DENIED", "e", 1,
                                diagnostics={**DIAGNOSTICS, "reason": "frame_origin_outside_scope"})
        repeat = journal.failure("actor-a", "observe", "ACCESS_DENIED", "e", 1,
                                 diagnostics={**DIAGNOSTICS, "reason": "frame_origin_outside_scope"})
        later = journal.failure("actor-a", "observe", "ACCESS_DENIED", "e", 1, target_id="b" * 64,
                                diagnostics={"phase": "upstream_error", "reason": "upstream_permission_denied"})
        missing = journal.failure("actor-a", "observe", "ACCESS_DENIED", "e", 1, target_id="b" * 64)
        self.assertEqual(first["incident_id"], repeat["incident_id"])
        self.assertEqual(len({first["incident_id"], later["incident_id"], missing["incident_id"]}), 3)
        self.assertEqual(journal.public(journal.get("actor-a", first["incident_id"]))["diagnostics"]["reason"], "frame_origin_outside_scope")

    def test_legacy_schema_migrates_without_reclassifying_historical_denial(self):
        path = Path(self.temp.name) / "legacy.sqlite"
        db = sqlite3.connect(path, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            journal = RecoveryJournal(db)
            historical = journal.failure("actor-a", "observe", "ACCESS_DENIED", "old", 1)
            db.execute("ALTER TABLE recovery_incidents DROP COLUMN diagnostics_json")
            journal = RecoveryJournal(db)
            preserved = journal.public(journal.get("actor-a", historical["incident_id"]))
            self.assertEqual(preserved["error_code"], "ACCESS_DENIED")
            self.assertEqual(preserved["category"], "enforced_denial")
            self.assertEqual(preserved["diagnostics"], {})
            journal.failure("actor-a", "observe", "FRAME_IDENTITY_UNVERIFIED", "new", 1, diagnostics=DIAGNOSTICS)
            self.assertEqual(journal.public(journal.get("actor-a", historical["incident_id"])), preserved)
        finally:
            db.close()

    def test_feedback_contains_only_allowlisted_phase_and_reason(self):
        result = self.fail_first_observation()
        service = FeedbackService(Path(self.temp.name) / "feedback")
        try:
            service.record_result("observe", result, "actor-a")
            payload = json.loads(service.db.execute("SELECT payload FROM reports").fetchone()[0])
            self.assertIn("phase=document_identity", payload["summary"])
            self.assertIn("reason=frame_origin_unverified", payload["summary"])
            self.assertNotIn("target_id", payload["summary"])
        finally:
            service.close()

    def test_diagnostics_of_auto_retried_first_failure_survive_success(self):
        backend = FakeBackend()
        failure = BrowserError("stale_snapshot", "private")
        failure.diagnostics = {"phase": "document_identity", "reason": "frame_coverage_changed", "frame_count": 2}
        backend.read_failures = [failure]
        self.create(backend)
        result = self.core.dispatch("observe", {"page_id": 1}, "actor-a")
        self.assertTrue(result["ok"], result)
        incident = self.core.dispatch("recovery_status", {}, "actor-a")["incidents"][0]
        self.assertEqual(incident["state"], "resolved")
        self.assertEqual(incident["diagnostics"], failure.diagnostics)


if __name__ == "__main__":
    unittest.main()
