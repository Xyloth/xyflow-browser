"""Exact pending-connection cancellation, using only owned in-memory fixtures."""
from __future__ import annotations

import copy
import hashlib
import json
import tempfile
import threading
import unittest
import uuid
from unittest.mock import patch

from browser_workstation.errors import BrowserError
from browser_workstation.pool import PoolSupervisor, failure
from browser_workstation.pool_cancel import cancel_pending, canceled_connection
from tests.test_browser_pool import PoolBackend, SharedBrowser
from tests.test_core import Clock, FaultingConnection


class CancelBackend(PoolBackend):
    def __init__(self, browser, config):
        super().__init__(browser, config)
        self.cancel_calls = []
        self.cancel_hook = None
        self.status_override = None
        self.connect_calls = 0

    def _connect(self):
        if self.status_override and self.status_override.get("browser_connection") in {"canceled", "cancellation_reserved"}:
            raise BrowserError("connection_canceled", "fixture explicitly canceled")
        self.connect_calls += 1
        return super()._connect()

    def connection_status(self):
        if self.status_override is not None:
            self.status_calls += 1
            return copy.deepcopy(self.status_override)
        return super().connection_status()

    def cancel_pending_connection(self, **params):
        self.cancel_calls.append(dict(params))
        proof = {"ok": True, "state": "canceled", "owned_helper_exit_verified": True,
                 "reader_drained": True, "helper_instance": params["expected_helper_instance"],
                 "attempt_id": params["expected_attempt_id"], "request_id": params["request_id"],
                 "consent_granted": False, "replacement_started": False, "browser_close_requested": False}
        if self.cancel_hook is not None:
            return self.cancel_hook(proof)
        self.status_override = canceled_connection(proof)
        return proof


class CancelBrowser(SharedBrowser):
    def factory(self, config):
        backend = CancelBackend(self, config)
        self.backends.append(backend)
        return backend


class PoolCancelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.browser = CancelBrowser()
        self.clock = Clock()
        self.config = {"state_dir": self.temp.name, "mode": "test", "pool_max_workers": 4, "pool_max_windows": 3}
        self.pool = self.make_pool()

    def make_pool(self):
        return PoolSupervisor(self.config, backend_factory=self.browser.factory, clock=self.clock, wall_clock=self.clock)

    def tearDown(self):
        for backend in self.browser.backends:
            backend.unblock.set()
        self.pool.close()
        self.temp.cleanup()

    def call(self, method, params=None, actor="actor-a"):
        return self.pool.dispatch(method, params or {}, actor)

    def lane(self, actor="actor-a"):
        result = self.call("workspace", {"request_id": "allocate-" + actor}, actor)
        self.assertTrue(result["ok"], result)
        return self.pool._lanes[result["worker_id"]]

    def pending(self, lane=None):
        lane = lane or self.lane()
        lane.backend.connection, lane.backend.gate = "awaiting_authorization", "pending"
        lane.backend.gate_error = "consent_required"
        self.pool._refresh_connection(lane, failure("CONSENT_REQUIRED", "fixture pending connection"))
        self.assertEqual(lane.stop_code, "CONSENT_REQUIRED")
        return lane

    def arguments(self, lane, request="cancel-one"):
        return {"worker_id": lane.id, "expected_epoch": lane.snapshot["epoch"],
                "expected_helper_instance": lane.backend.helper_instance,
                "expected_attempt_id": lane.backend.attempt_id, "request_id": request}

    def cancel(self, lane, request="cancel-one", actor="actor-a", **changes):
        return self.call("cancel_connection", {**self.arguments(lane, request), **changes}, actor)

    def direct_cancel(self, params, actor="actor-a"):
        # The production dispatcher owns exactly one level of the registry lock.
        with self.pool._lock:
            return cancel_pending(self.pool, params, actor)

    def code(self, result, expected):
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["code"], expected, result)

    def request_row(self, request="cancel-one"):
        row = self.pool._db.execute("SELECT * FROM requests WHERE request_id=?", (request,)).fetchone()
        return dict(row) if row else None

    def restart(self):
        self.pool.close()
        self.pool = self.make_pool()

    def test_exact_pending_cancellation_preserves_approved_worker_and_no_replacement(self):
        pending = self.lane()
        approved = self.lane("actor-b")
        self.assertNotEqual(approved.id, pending.id)
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        self.pending(pending)
        approved_before = copy.deepcopy(approved.connection)
        approved_identity = (approved.backend.helper_instance, approved.backend.attempt_id)
        workers_before = len(self.browser.backends)
        result = self.cancel(pending)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["state"], "canceled")
        for name in ("consent_granted", "replacement_started", "browser_close_requested", "prompt_visibility_verified", "historical_actions_settled", "dispatched"):
            self.assertIs(result[name], False)
        self.assertEqual(len(pending.backend.cancel_calls), 1)
        self.assertEqual(approved.backend.cancel_calls, [])
        self.assertEqual(approved.connection, approved_before)
        self.assertEqual((approved.backend.helper_instance, approved.backend.attempt_id), approved_identity)
        self.assertFalse(approved.backend.closed)
        self.assertEqual(approved.backend.closed_windows, [])
        self.assertEqual(len(self.browser.backends), workers_before)
        self.assertEqual(pending.backend.connect_calls, 0)
        self.assertIsNone(pending.stop_code)
        self.assertTrue(pending.unhealthy)
        self.assertEqual(pending.connection["browser_connection"], "canceled")
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        self.code(self.call("list_pages"), "CONNECTION_CANCELED")
        self.assertEqual(len(self.browser.backends), workers_before)
        self.assertEqual(pending.backend.connect_calls, 0)

    def test_request_is_bound_to_epoch_and_both_attempt_identities(self):
        lane = self.pending()
        self.assertTrue(self.call("pool_status")["ok"])
        original = copy.deepcopy(lane.connection)
        for field, value, expected in (("expected_epoch", "different-epoch", "SESSION_CHANGED"),
                                      ("expected_helper_instance", str(uuid.uuid4()), "CANCEL_NOT_PENDING"),
                                      ("expected_attempt_id", str(uuid.uuid4()), "CANCEL_NOT_PENDING"),
                                      ("worker_id", "lane-missing", "WORKER_MISSING")):
            with self.subTest(field=field):
                self.code(self.cancel(lane, **{field: value}), expected)
                self.assertEqual(lane.connection, original)
                self.assertEqual(lane.backend.cancel_calls, [])
                self.assertIsNone(self.request_row())

    def test_invalid_arguments_are_rejected_without_a_ticket(self):
        lane = self.pending()
        args = self.arguments(lane)
        malformed = [{}, {**args, "extra": True}, {**args, "expected_epoch": False},
                     {**args, "request_id": "contains space"}, {**args, "request_id": "x" * 129},
                     {**args, "expected_helper_instance": "invalid"}, {**args, "expected_attempt_id": None}]
        for value in malformed:
            with self.subTest(value=value):
                self.code(self.call("cancel_connection", value), "INVALID_ARGUMENT")
        self.assertEqual(lane.backend.cancel_calls, [])
        self.assertIsNone(self.request_row())

    def test_cached_or_deferred_pending_state_cannot_cancel(self):
        lane = self.pending()
        for field, value in (("fresh", False), ("deferred_for_pending_handler", True), ("state", "connected")):
            with self.subTest(field=field):
                original = copy.deepcopy(lane.connection)
                lane.connection["connection_gate"][field] = value
                self.code(self.direct_cancel(self.arguments(lane)), "CANCEL_NOT_PENDING")
                lane.connection = original
        self.assertEqual(lane.backend.cancel_calls, [])

    def test_busy_refreshing_and_protected_workers_are_not_canceled(self):
        lane = self.pending()
        for field in ("busy", "gate_refreshing"):
            setattr(lane, field, True)
            self.code(self.direct_cancel(self.arguments(lane)), "WORKER_BUSY")
            setattr(lane, field, False)
        for code in ("ACCESS_DENIED", "AUTH_REQUIRED", "DIALOG_OPEN"):
            lane.stop_code = code
            self.code(self.direct_cancel(self.arguments(lane)), code)
        self.assertEqual(lane.backend.cancel_calls, [])

    def test_foreign_live_lease_on_selected_worker_is_preserved(self):
        lane = self.pending()
        target = "a" * 64
        lease = {"actor": "actor-b", "worker": lane.id, "expires": self.clock() + 60, "token": "fixture-token"}
        self.pool._leases[target] = dict(lease)
        self.code(self.cancel(lane), "LEASE_BUSY")
        self.assertEqual(self.pool._leases[target], lease)
        self.assertEqual(lane.backend.cancel_calls, [])

    def test_foreign_unknown_action_on_selected_worker_is_preserved(self):
        lane = self.pending()
        self.pool._db.execute("INSERT INTO requests (request_id,actor,worker,operation,kind,state,target_id) VALUES (?,?,?,'click','action','unknown',?)",
                              ("foreign-action", "actor-b", lane.id, "b" * 64))
        original = self.request_row("foreign-action")
        self.code(self.cancel(lane), "UNSETTLED_ACTIONS")
        self.assertEqual(self.request_row("foreign-action"), original)
        self.assertEqual(lane.backend.cancel_calls, [])

    def test_other_worker_unknown_action_and_lease_are_not_modified(self):
        lane = self.lane()
        other = self.lane("actor-b")
        self.pending(lane)
        target = "c" * 64
        lease = {"actor": "actor-b", "worker": other.id, "expires": self.clock() + 60, "token": "fixture-token"}
        self.pool._leases[target] = dict(lease)
        self.pool._db.execute("INSERT INTO requests (request_id,actor,worker,operation,kind,state,target_id) VALUES (?,?,?,'click','action','unknown',?)",
                              ("other-action", "actor-b", other.id, target))
        original = self.request_row("other-action")
        self.assertTrue(self.cancel(lane)["ok"])
        self.assertEqual(self.pool._leases[target], lease)
        self.assertEqual(self.request_row("other-action"), original)
        self.assertEqual(other.backend.cancel_calls, [])

    def test_controller_quiet_and_epoch_are_rechecked_after_reservation(self):
        lane = self.pending()
        original = lane.controller.coordination_snapshot()
        for index, (key, value, expected) in enumerate((("busy", True, "CANCEL_WORKER_NOT_QUIET"),
                ("leases", [{"client": "actor-b"}], "CANCEL_WORKER_NOT_QUIET"),
                ("unresolved", [{"request_id": "foreign"}], "CANCEL_WORKER_NOT_QUIET"),
                ("repair_pending", True, "CANCEL_WORKER_NOT_QUIET"),
                ("journal_available", False, "CANCEL_WORKER_NOT_QUIET"),
                ("epoch", "changed-epoch", "SESSION_CHANGED"))):
            with self.subTest(key=key), patch.object(lane.controller, "coordination_snapshot", return_value={**original, key: value}):
                self.code(self.direct_cancel(self.arguments(lane, "quiet-" + str(index))), expected)
        self.assertEqual(lane.backend.cancel_calls, [])

    def test_duplicate_and_conflicting_request_never_repeat_cancellation(self):
        lane = self.pending()
        args = self.arguments(lane)
        result = self.call("cancel_connection", args)
        self.assertTrue(result["ok"], result)
        replay = self.call("cancel_connection", args)
        self.assertEqual(replay, {**result, "replayed_receipt": True})
        self.code(self.call("cancel_connection", {**args, "expected_epoch": "changed"}), "REQUEST_ID_REUSED")
        self.code(self.call("cancel_connection", args, "actor-b"), "REQUEST_OWNER_MISMATCH")
        self.assertEqual(len(lane.backend.cancel_calls), 1)

    def test_existing_workspace_ticket_cannot_be_used_for_cancellation(self):
        lane = self.pending()
        self.code(self.cancel(lane, request="allocate-actor-a"), "REQUEST_ID_REUSED")
        self.assertEqual(lane.backend.cancel_calls, [])

    def test_unresolved_cancellation_ticket_is_never_reissued(self):
        lane = self.pending()
        args = self.arguments(lane)
        fingerprint = hashlib.sha256(json.dumps(args, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.pool._db.execute("INSERT INTO requests (request_id,actor,worker,operation,kind,state,fingerprint) VALUES (?,?,?,'cancel_connection','cancel','prepared',?)",
                              (args["request_id"], "actor-a", lane.id, fingerprint))
        self.code(self.call("cancel_connection", args), "CANCELLATION_OUTCOME_UNKNOWN")
        self.restart()
        self.code(self.call("cancel_connection", args), "CANCELLATION_OUTCOME_UNKNOWN")
        self.assertEqual(self.request_row()["state"], "unknown")
        self.assertTrue(all(not backend.cancel_calls for backend in self.browser.backends))
        self.code(self.call("receipt", {"request_id": args["request_id"]}), "CANCELLATION_OUTCOME_UNKNOWN")

    def test_complete_exit_and_reader_drain_proof_are_both_required(self):
        lane = self.pending()
        for index, field in enumerate(("owned_helper_exit_verified", "reader_drained", "consent_granted", "replacement_started", "browser_close_requested", "attempt_id")):
            with self.subTest(field=field):
                lane.backend.cancel_hook = lambda proof, field=field: {**proof, field: "incorrect"}
                request = "bad-proof-" + str(index)
                self.code(self.cancel(lane, request=request), "CANCELLATION_OUTCOME_UNKNOWN")
                self.assertEqual(self.request_row(request)["state"], "unknown")
                self.assertEqual(lane.stop_code, "CONSENT_REQUIRED")
                # Preserve the original unknown ticket; isolate the next case by
                # marking it reviewed rather than letting it fence this fixture.
                self.pool._db.execute("UPDATE requests SET reconciliation='fixture_reviewed' WHERE request_id=?", (request,))
        self.assertEqual(lane.backend.connect_calls, 0)

    def test_unattributed_cancel_error_stays_on_its_original_ticket(self):
        lane = self.pending()
        def denied(_proof):
            raise BrowserError("access_denied", "private text", ambiguous=True)
        lane.backend.cancel_hook = denied
        result = self.cancel(lane)
        self.code(result, "ACCESS_DENIED")
        self.assertEqual(lane.stop_code, "CONSENT_REQUIRED")
        self.assertNotIn("private text", json.dumps(result))
        self.restart()
        self.assertIsNone(self.pool._lanes[lane.id].stop_code)
        receipt = self.call("receipt", {"request_id": "cancel-one"})
        self.assertEqual(receipt["state"], "unknown")
        self.assertEqual(receipt["result"]["error"]["code"], "ACCESS_DENIED")
        self.assertEqual(len(lane.backend.cancel_calls), 1)

    def test_late_protected_cancellation_metadata_is_not_erased_by_exit_proof(self):
        lane = self.pending()
        def late_denial(proof):
            state = copy.deepcopy(lane.connection)
            state["browser_connection"] = "cancellation_reserved"
            state["connection_gate"].update(state="cancellation_reserved", cancellation={
                "request_id": proof["request_id"], "late_outcome": "rejected", "late_failure_subtype": "explicit_denial"})
            state["connection_gate"]["attempt"].update(settled=True, outcome="cancellation_reserved", terminal_source="explicit_cancel_request")
            lane.backend.status_override = state
            return proof
        lane.backend.cancel_hook = late_denial
        result = self.cancel(lane)
        self.code(result, "CANCEL_PROTECTED_STOP")
        self.assertEqual(lane.stop_code, "ACCESS_DENIED")
        self.assertEqual(self.pool._db.execute("SELECT code FROM gates WHERE worker=?", (lane.id,)).fetchone()[0], "ACCESS_DENIED")
        self.assertEqual(self.request_row()["state"], "unknown")
        self.assertEqual(lane.backend.connect_calls, 0)

    def test_receipt_is_available_without_reentering_backend_and_owner_bound(self):
        lane = self.pending()
        result = self.cancel(lane)
        self.assertTrue(result["ok"], result)
        reads = lane.backend.status_calls
        receipt = self.call("receipt", {"request_id": "cancel-one"})
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(receipt["kind"], "connection_cancellation")
        self.assertEqual(receipt["state"], "succeeded")
        self.assertEqual(receipt["result"], result)
        self.assertEqual(lane.backend.status_calls, reads)
        self.code(self.call("receipt", {"request_id": "cancel-one"}, "actor-b"), "REQUEST_OWNER_MISMATCH")
        self.code(self.call("receipt", {"request_id": "cancel-one", "extra": True}), "INVALID_ARGUMENT")

    def test_canceled_state_and_no_automatic_restart_survive_coordinator_restart(self):
        lane = self.pending()
        args = self.arguments(lane)
        result = self.call("cancel_connection", args)
        self.assertTrue(result["ok"], result)
        self.restart()
        restored = self.pool._lanes[lane.id]
        self.assertEqual(restored.connection["browser_connection"], "canceled")
        self.assertTrue(restored.unhealthy)
        self.assertEqual(self.call("cancel_connection", args), {**result, "replayed_receipt": True})
        for _ in range(3):
            current = self.call("status")
            self.assertTrue(current["ok"], current)
            self.assertEqual(current["browser_connection"]["browser_connection"], "canceled")
            self.code(self.call("list_pages"), "CONNECTION_CANCELED")
        self.assertEqual(restored.backend.connect_calls, 0)
        self.assertEqual(restored.backend.cancel_calls, [])

    def test_explicit_workspace_replacement_does_not_reopen_canceled_worker(self):
        lane = self.pending()
        result = self.cancel(lane)
        self.assertTrue(result["ok"], result)
        replacement = self.call("workspace", {"request_id": "explicit-next-workspace", "replace_unhealthy": True})
        self.assertTrue(replacement["ok"], replacement)
        self.assertNotEqual(replacement["worker_id"], lane.id)
        self.assertEqual(lane.backend.connect_calls, 0)
        self.assertEqual(len(lane.backend.cancel_calls), 1)
        self.assertTrue(self.call("receipt", {"request_id": "cancel-one"})["ok"])

    def test_final_journal_failure_rolls_back_gate_retirement_and_blocks_retry(self):
        lane = self.pending()
        args = self.arguments(lane)
        original_db = self.pool._db
        self.pool._db = FaultingConnection(original_db, lambda sql: "INSERT INTO gate_events" in sql)
        try:
            result = self.call("cancel_connection", args)
        finally:
            self.pool._db = original_db
        self.code(result, "POOL_JOURNAL_UNAVAILABLE")
        self.assertEqual(self.pool._db.execute("SELECT code FROM gates WHERE worker=?", (lane.id,)).fetchone()[0], "CONSENT_REQUIRED")
        self.assertEqual(self.request_row()["state"], "prepared")
        self.assertEqual(len(lane.backend.cancel_calls), 1)
        self.restart()
        self.code(self.call("cancel_connection", args), "CANCELLATION_OUTCOME_UNKNOWN")
        self.assertEqual(self.request_row()["state"], "unknown")
        self.assertEqual(len(lane.backend.cancel_calls), 1)

    def test_slow_cancellation_does_not_hold_global_lock_or_touch_other_worker(self):
        lane = self.lane()
        other = self.lane("actor-b")
        self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
        self.pending(lane)
        entered, release = threading.Event(), threading.Event()
        results = []
        def delayed(proof):
            entered.set()
            self.assertTrue(release.wait(5))
            lane.backend.status_override = canceled_connection(proof)
            return proof
        lane.backend.cancel_hook = delayed
        thread = threading.Thread(target=lambda: results.append(self.cancel(lane)))
        thread.start()
        try:
            self.assertTrue(entered.wait(5))
            self.code(self.cancel(lane, request="other-cancel"), "WORKER_BUSY")
            self.assertTrue(self.call("list_pages", actor="actor-b")["ok"])
            self.assertEqual(other.backend.cancel_calls, [])
        finally:
            release.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(results[0]["ok"], results)


if __name__ == "__main__":
    unittest.main()
