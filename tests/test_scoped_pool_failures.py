"""Scope-correct pool failure evidence, using deterministic owned fixtures only."""
from __future__ import annotations

import copy
import hashlib
import json
import tempfile
import unittest

from browser_workstation.errors import BrowserError
from browser_workstation.pool import PoolSupervisor
from tests.test_browser_pool import SharedBrowser
from tests.test_core import Clock, FaultingConnection


class ScopedPoolFailuresTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.browser = SharedBrowser()
        self.clock = Clock()
        self.config = {"state_dir": self.temp.name, "mode": "test", "pool_max_workers": 4}
        self.pool = self.create_pool()

    def create_pool(self):
        return PoolSupervisor(self.config, backend_factory=self.browser.factory,
                              clock=self.clock, wall_clock=self.clock)

    def tearDown(self):
        self.pool.close()
        self.temp.cleanup()

    def call(self, method, params=None, actor="actor-a"):
        return self.pool.dispatch(method, params or {}, actor)

    def lane(self, actor="actor-a"):
        result = self.call("workspace", {"request_id": "allocate-" + actor}, actor)
        self.assertTrue(result["ok"], result)
        return self.pool._lanes[result["worker_id"]]

    def context(self, page=1, actor="actor-a"):
        lease = self.call("acquire", {"page_id": page}, actor)
        self.assertTrue(lease["ok"], lease)
        observed = self.call("observe", {"page_id": page}, actor)
        self.assertTrue(observed["ok"], observed)
        return {"page_id": page, "lease_token": lease["lease_token"],
                "expected_epoch": observed["epoch"], "observation_token": observed["observation_token"]}

    def deny(self, lane, *, code="access_denied", diagnostics=None, actor="actor-a"):
        error = BrowserError(code, "synthetic refusal without page contents")
        if diagnostics is not None:
            error.diagnostics = diagnostics
        lane.backend.read_failures.append(error)
        result = self.call("observe", {"page_id": 1}, actor)
        self.assertEqual(result["error"]["code"], code.upper(), result)
        return result

    def test_connected_affinities_new_actors_and_replacement_cannot_escape_denial(self):
        denied, sibling = self.lane(), self.lane("actor-b")
        self.assertTrue(self.call("list_pages")["ok"])
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        self.deny(denied)
        self.assertEqual(denied.connection["browser_connection"], "connected")
        self.assertEqual(sibling.connection["browser_connection"], "connected")
        count = len(self.browser.backends)
        observations = sum(item.observe_count for item in self.browser.backends)
        for actor in ("actor-a", "actor-b", "fresh-actor"):
            for method, params in (("list_pages", {}), ("observe", {"page_id": 1}),
                    ("reconnect", {}), ("workspace", {"request_id": actor + "-replace", "replace_unhealthy": True}),
                    ("workspace", {"request_id": actor + "-window", "new_window": True, "url": "http://127.0.0.1/fixture"})):
                with self.subTest(actor=actor, method=method):
                    result = self.call(method, params, actor)
                    self.assertEqual(result["error"]["code"], "POOL_ACCESS_DENIED", result)
                    self.assertFalse(result["dispatched"])
                    self.assertEqual(result["next_step"], "legacy_denial_evidence_required")
        self.assertEqual(len(self.browser.backends), count)
        self.assertEqual(sum(item.observe_count for item in self.browser.backends), observations)
        status = self.call("pool_status")
        self.assertTrue(status["access_restricted"])
        self.assertFalse(status["approval_pending"])
        self.assertEqual(status["blocking_workers"][0]["restriction_scope"], "unclassified")
        self.assertTrue(self.call("status", actor="fresh-actor")["ok"])

    def test_denial_provenance_and_restriction_survive_restart_and_fresh_connection_status(self):
        lane = self.lane()
        diagnostics = {"phase": "document_identity", "reason": "helper_identity_access_denied",
                       "target_id": hashlib.sha256(b"known-target").hexdigest(),
                       "document_id": hashlib.sha256(b"known-document").hexdigest()}
        result = self.deny(lane, diagnostics=diagnostics)
        stored = self.pool._db.execute("SELECT provenance_json FROM gates WHERE worker=?", (lane.id,)).fetchone()[0]
        provenance = json.loads(stored)
        self.assertEqual(provenance["diagnostics"], diagnostics)
        self.assertEqual(provenance["operation"], "observe")
        self.assertEqual(provenance["incident_id"], result["recovery"]["incident"]["incident_id"])
        event = self.pool._db.execute("SELECT kind,code,evidence_json FROM gate_events WHERE worker=?", (lane.id,)).fetchone()
        self.assertEqual(tuple(event[:2]), ("gate_stop_recorded", "ACCESS_DENIED"))
        self.assertEqual(json.loads(event[2]), provenance)
        self.pool.close()
        self.pool = self.create_pool()
        restored = self.pool._lanes[lane.id]
        restored.backend.connection = restored.backend.gate = "connected"
        status = self.call("pool_status")
        self.assertTrue(status["access_restricted"])
        self.assertFalse(status["approval_pending"])
        self.assertEqual(restored.gate_provenance, provenance)
        for actor in ("actor-a", "different-actor"):
            self.assertEqual(self.call("list_pages", actor=actor)["error"]["code"], "POOL_ACCESS_DENIED")
        self.assertEqual(self.pool._db.execute("SELECT COUNT(*) FROM gate_events").fetchone()[0], 1)

    def test_legacy_unclassified_gate_never_infers_scope_from_later_evidence(self):
        lane = self.lane()
        self.pool._db.execute("INSERT INTO gates(worker,code,provenance_json) VALUES (?, 'ACCESS_DENIED', NULL)", (lane.id,))
        self.pool.close()
        self.pool = self.create_pool()
        restored = self.pool._lanes[lane.id]
        restored.backend.connection = restored.backend.gate = "connected"
        self.pool._refresh_connection(restored, {"error": {"code": "FRAME_IDENTITY_UNVERIFIED", "diagnostics": {
            "phase": "document_identity", "reason": "frame_origin_unverified", "target_id": "a" * 64}}})
        result = self.call("list_pages", actor="another-actor")
        self.assertEqual(result["error"]["code"], "POOL_ACCESS_DENIED")
        self.assertEqual(result["next_step"], "legacy_denial_evidence_required")
        self.assertEqual(restored.gate_provenance, {"source": "legacy_unattributed"})
        self.assertEqual(result["blocking_workers"][0]["diagnostics"], {})
        self.assertEqual(self.pool._db.execute("SELECT COUNT(*) FROM gate_events").fetchone()[0], 0)

    def test_provenance_drops_untrusted_text_and_never_uses_target_as_grant(self):
        lane = self.lane()
        self.deny(lane, diagnostics={"phase": "untrusted_text", "reason": "untrusted_secret",
            "target_id": "https://private.example/secret", "document_id": "f" * 64,
            "url": "https://private.example/secret", "message": "sensitive-page-text"})
        payload = self.pool._db.execute("SELECT evidence_json FROM gate_events").fetchone()[0]
        provenance = json.loads(payload)
        self.assertEqual(provenance["diagnostics"], {"document_id": "f" * 64})
        for sensitive in ("untrusted_text", "untrusted_secret", "private.example", "sensitive-page-text"):
            self.assertNotIn(sensitive, payload)
        self.assertEqual(self.call("list_pages", actor="new")["next_step"], "legacy_denial_evidence_required")

    def test_gate_row_and_provenance_event_are_one_transaction_and_failure_stays_fenced(self):
        lane = self.lane()
        original = self.pool._db
        self.pool._db = FaultingConnection(original, lambda sql: "INSERT INTO gate_events" in sql)
        lane.backend.read_failures.append(BrowserError("access_denied", "synthetic refusal"))
        result = self.call("observe", {"page_id": 1})
        self.assertEqual(result["error"]["code"], "POOL_JOURNAL_UNAVAILABLE")
        self.assertEqual(original.execute("SELECT COUNT(*) FROM gates").fetchone()[0], 0)
        self.assertEqual(original.execute("SELECT COUNT(*) FROM gate_events").fetchone()[0], 0)
        self.pool._db = original
        self.assertEqual(lane.stop_code, "ACCESS_DENIED")
        self.assertEqual(self.call("list_pages", actor="new")["error"]["code"], "POOL_ACCESS_DENIED")
        self.assertEqual(original.execute("SELECT COUNT(*) FROM gates").fetchone()[0], 1)
        self.assertEqual(original.execute("SELECT COUNT(*) FROM gate_events WHERE kind='gate_stop_recorded'").fetchone()[0], 1)

    def test_known_local_frame_validation_does_not_poison_other_target_or_relax_input_checks(self):
        self.browser.pages[2] = {**copy.deepcopy(self.browser.pages[1]), "page_id": 2,
            "target_id": hashlib.sha256(b"second-target").hexdigest(), "document_id": "document-2"}
        lane = self.lane()
        context = self.context()
        original = lane.backend.observe
        def observe(page_id):
            if page_id == 1:
                error = BrowserError("frame_identity_unverified", "synthetic opaque frame")
                error.diagnostics = {"phase": "document_identity", "reason": "frame_origin_unverified",
                    "target_id": self.browser.pages[1]["target_id"]}
                raise error
            return original(page_id)
        lane.backend.observe = observe
        failed = self.call("observe", {"page_id": 1})
        self.assertEqual(failed["error"]["code"], "FRAME_IDENTITY_UNVERIFIED")
        self.assertIsNone(lane.stop_code)
        self.assertEqual(self.pool._db.execute("SELECT COUNT(*) FROM gates").fetchone()[0], 0)
        stale_input = self.call("click", {**context, "request_id": "must-revalidate", "target": {"role": "button", "name": "Submit"}})
        self.assertEqual(stale_input["error"]["code"], "FRAME_IDENTITY_UNVERIFIED", stale_input)
        self.assertEqual(lane.backend.calls, [])
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        other = self.context(2, "actor-b")
        succeeded = self.call("click", {**other, "request_id": "independent-safe-input", "target": {"role": "button", "name": "Submit"}}, "actor-b")
        self.assertTrue(succeeded["ok"], succeeded)
        self.assertEqual(lane.backend.calls[0][1], 2)
        self.assertFalse(self.call("pool_status")["access_restricted"])

    def test_local_scope_restrictions_deny_same_target_across_actors_without_blocking_other_targets(self):
        self.browser.pages[2] = {**copy.deepcopy(self.browser.pages[1]), "page_id": 2,
            "target_id": hashlib.sha256(b"allowed-target").hexdigest(), "document_id": "document-2"}
        lane = self.lane()
        self.assertTrue(self.call("list_pages")["ok"])
        original = lane.backend.observe
        for phase, reason in (("document_identity", "frame_origin_outside_scope"),
                              ("enrollment_scope", "destination_origin_outside_scope")):
            with self.subTest(reason=reason):
                def observe(page_id):
                    if page_id == 1:
                        error = BrowserError("access_denied", "synthetic local scope restriction")
                        error.diagnostics = {"phase": phase, "reason": reason,
                            "target_id": self.browser.pages[1]["target_id"]}
                        raise error
                    return original(page_id)
                lane.backend.observe = observe
                for actor in ("actor-a", "actor-b"):
                    denied = self.call("observe", {"page_id": 1}, actor)
                    self.assertEqual(denied["error"]["code"], "ACCESS_DENIED")
                    self.assertIsNone(lane.stop_code)
                    allowed = self.call("observe", {"page_id": 2}, actor)
                    self.assertTrue(allowed["ok"], allowed)
                self.assertFalse(self.call("pool_status")["access_restricted"])
        self.assertEqual(self.pool._db.execute("SELECT COUNT(*) FROM gates").fetchone()[0], 0)
        events = self.pool._db.execute("SELECT code,evidence_json FROM gate_events WHERE kind='operation_restriction_recorded'").fetchall()
        self.assertEqual(len(events), 4)
        self.assertTrue(all(row["code"] == "ACCESS_DENIED" for row in events))
        self.assertTrue(all(json.loads(row["evidence_json"])["classification"] == "local_scope_restriction" for row in events))

    def test_local_validation_metadata_does_not_reclassify_existing_access_gate(self):
        lane = self.lane()
        self.deny(lane)
        original = copy.deepcopy(lane.gate_provenance)
        self.pool._refresh_connection(lane, {"error": {"code": "ACCESS_DENIED", "diagnostics": {
            "phase": "document_identity", "reason": "frame_origin_outside_scope", "target_id": "a" * 64}}}, operation="observe")
        self.assertEqual(lane.stop_code, "ACCESS_DENIED")
        self.assertEqual(lane.gate_provenance, original)
        self.assertEqual(self.call("list_pages", actor="new")["error"]["code"], "POOL_ACCESS_DENIED")

    def test_local_validation_does_not_misattribute_concurrent_unclassified_late_denial(self):
        lane = self.lane()
        lane.backend.health["last_late_code"] = "ACCESS_DENIED"
        self.pool._refresh_connection(lane, {"error": {"code": "ACCESS_DENIED", "diagnostics": {
            "phase": "document_identity", "reason": "frame_origin_outside_scope", "target_id": "a" * 64}}}, operation="observe")
        self.assertEqual(lane.stop_code, "ACCESS_DENIED")
        self.assertEqual(lane.gate_provenance["source"], "observed_gate")
        self.assertNotIn("diagnostics", lane.gate_provenance)
        self.assertEqual(self.call("list_pages", actor="new")["next_step"], "legacy_denial_evidence_required")

    def test_local_scope_validation_rechecks_identity_before_previously_leased_input(self):
        lane = self.lane()
        context = self.context()
        def observe(page_id):
            error = BrowserError("access_denied", "synthetic scope changed after observation")
            error.diagnostics = {"phase": "document_identity", "reason": "frame_origin_outside_scope",
                                 "target_id": self.browser.pages[1]["target_id"]}
            raise error
        lane.backend.observe = observe
        rejected = self.call("click", {**context, "request_id": "scope-recheck", "target": {"role": "button", "name": "Submit"}})
        self.assertEqual(rejected["error"]["code"], "ACCESS_DENIED", rejected)
        self.assertEqual(lane.backend.calls, [])
        self.assertIsNone(lane.stop_code)
        receipt = self.call("receipt", {"request_id": "scope-recheck"})
        self.assertEqual(receipt["error"]["code"], "REQUEST_REJECTED", receipt)
        self.assertFalse(receipt["dispatched"])
        self.assertEqual(self.pool._db.execute("SELECT state FROM requests WHERE request_id='scope-recheck'").fetchone()[0], "rejected")

    def test_managed_window_preserves_local_scope_diagnostics_without_global_stop(self):
        lane = self.lane()
        error = BrowserError("access_denied", "synthetic destination outside enrollment")
        error.diagnostics = {"phase": "enrollment_scope", "reason": "destination_origin_outside_scope"}
        lane.backend.window_error = error
        rejected = self.call("workspace", {"request_id": "denied-window", "new_window": True, "url": "http://127.0.0.1/fixture"})
        self.assertEqual(rejected["error"]["code"], "ACCESS_DENIED")
        self.assertEqual(rejected["error"]["diagnostics"], error.diagnostics)
        self.assertIsNone(lane.stop_code)
        self.assertFalse(self.call("pool_status")["access_restricted"])
        self.assertTrue(self.call("list_pages", actor="another")["ok"])

    def test_access_stop_preserves_receipt_reads_and_unknown_action_records(self):
        lane = self.lane()
        context = self.context()
        succeeded = self.call("click", {**context, "request_id": "completed-before-stop", "target": {"role": "button", "name": "Submit"}})
        self.assertTrue(succeeded["ok"], succeeded)
        self.pool._db.execute("INSERT INTO requests(request_id,actor,worker,operation,kind,state,target_id) VALUES ('unknown-other-action','actor-b',?,'click','action','unknown',?)",
                              (lane.id, "c" * 64))
        self.deny(lane)
        receipt = self.call("receipt", {"request_id": "completed-before-stop"})
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(receipt["receipt"]["state"], "succeeded")
        self.assertTrue(self.call("release", {"page_id": 1, "lease_token": context["lease_token"]})["ok"])
        row = self.pool._db.execute("SELECT state,reconciliation FROM requests WHERE request_id='unknown-other-action'").fetchone()
        self.assertEqual(tuple(row), ("unknown", None))
        self.assertEqual(self.call("receipt", {"request_id": "completed-before-stop"}, "actor-b")["error"]["code"], "REQUEST_OWNER_MISMATCH")

    def test_authentication_and_dialog_failures_are_not_reported_as_chrome_approval(self):
        for code, expected in (("auth_required", "POOL_AUTH_REQUIRED"), ("dialog_open", "POOL_DIALOG_OPEN")):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as temporary:
                browser = SharedBrowser()
                pool = PoolSupervisor({"state_dir": temporary, "mode": "test"}, backend_factory=browser.factory)
                try:
                    browser.backends[0].read_failures.append(BrowserError(code, "fixture"))
                    pool.dispatch("list_pages", {}, "first")
                    result = pool.dispatch("list_pages", {}, "second")
                    self.assertEqual(result["error"]["code"], expected)
                    self.assertFalse(pool.dispatch("pool_status", {}, "second")["approval_pending"])
                finally:
                    pool.close()


if __name__ == "__main__":
    unittest.main()
