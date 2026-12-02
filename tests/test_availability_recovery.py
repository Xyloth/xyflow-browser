"""Observation repair regressions: real ledgers, deterministic browser transport.

No production browser, profile, credentials, or network is used here.
"""
import copy
import hashlib
import json
import sys
import tempfile
import threading
import unittest

from browser_workstation.core import Controller
from browser_workstation.backend import GoogleBackend, StdioRPC
from browser_workstation.errors import BrowserError
from tests.test_core import Clock, FakeBackend, FaultingConnection
from tests.test_transport_recovery import SERVER


class RepairBackend(FakeBackend):
    def __init__(self):
        super().__init__()
        self.repair_calls = []
        self.repair_error = None
        self.bad_proof = False
        self.status = {"browser_connection": "connected", "connection_gate": {"state": "connected"},
                       "read_recovery": {"state": "ready", "pending_read_count": 0,
                                         "outstanding_request_count": 0, "late_terminal_notice_pending": False}}
        for page_id in (2, 3):
            self.pages[page_id] = {**copy.deepcopy(self.pages[1]), "page_id": page_id,
                                   "target_id": hashlib.sha256(f"target-{page_id}".encode()).hexdigest()}

    def fail(self):
        self.status["browser_connection"] = "reconnect_required"
        self.status["connection_gate"]["state"] = "failed"

    def connection_status(self):
        return copy.deepcopy(self.status)

    def repair_connection(self, *, expected_backend_epoch):
        self.repair_calls.append(expected_backend_epoch)
        if self.repair_error:
            raise self.repair_error
        previous = self.epoch
        self.epoch = f"repaired-{len(self.repair_calls)}"
        self.status["browser_connection"] = "connected"
        self.status["connection_gate"]["state"] = "connected"
        self.status["read_recovery"]["state"] = "ready"
        return {"ok": True, "owned_helper_exit_verified": not self.bad_proof,
                "previous_epoch": previous, "epoch": self.epoch, "browser_preserved": True,
                "browser_close_requested": False, "input_replayed": False,
                "retired_helper_instance": "opaque-helper-1"}


class AvailabilityRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.backend = RepairBackend()
        self.core = Controller(self.backend, self.temp.name, clock=self.clock)

    def tearDown(self):
        self.core.close()
        self.temp.cleanup()

    def call(self, operation, params=None, actor="repair-agent"):
        return self.core.dispatch(operation, params or {}, actor)

    def context(self, page_id=1, actor="repair-agent"):
        lease = self.call("acquire", {"page_id": page_id}, actor)
        observed = self.call("observe", {"page_id": page_id}, actor)
        self.assertTrue(lease["ok"], lease)
        self.assertTrue(observed["ok"], observed)
        return {"page_id": page_id, "lease_token": lease["lease_token"], "expected_epoch": observed["epoch"],
                "observation_token": observed["observation_token"]}

    def click(self, context, request_id, actor="repair-agent"):
        return self.call("click", {**context, "request_id": request_id,
                                  "target": {"role": "button", "name": "Submit"}}, actor)

    def unknown(self, page_id, actor, request_id):
        context = self.context(page_id, actor)
        self.backend.execute_error = BrowserError("transport_timeout", "PRIVATE_ERROR", ambiguous=True)
        result = self.click(context, request_id, actor)
        self.assertEqual(result["receipt"]["state"], "unknown", result)
        self.backend.execute_error = None
        self.call("release", {"page_id": page_id, "lease_token": context["lease_token"]}, actor)
        return context

    def repair(self, request_id="repair-1", epoch=None, actor="repair-agent"):
        return self.call("repair_connection", {"request_id": request_id, "expected_epoch": epoch or self.core.epoch}, actor)

    def action_rows(self):
        return [dict(row) for row in self.core._db.execute("SELECT * FROM actions ORDER BY request_id")]

    def test_two_foreign_unknowns_repair_without_fabricated_reconciliation_or_replay(self):
        first = self.unknown(1, "owner-one", "private-action-one")
        self.unknown(2, "owner-two", "private-action-two")
        before = self.action_rows()
        self.backend.fail()
        denied = self.call("reconnect")
        self.assertEqual(denied["error"]["code"], "UNRESOLVED_ACTION")
        result = self.repair()
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["proof"]["owned_helper_exit_verified"])
        self.assertEqual(result["unresolved_actions_preserved"], 2)
        self.assertEqual(before, self.action_rows())
        self.assertEqual(len(self.backend.calls), 2)
        self.assertTrue(self.call("list_pages")["ok"])
        self.assertTrue(self.call("observe", {"page_id": 1})["ok"])
        blocked = self.click(self.context(1), "new-uncertain-target")
        self.assertEqual(blocked["error"]["code"], "UNRESOLVED_ACTION")
        good = self.click(self.context(3), "new-unrelated-target")
        self.assertTrue(good["ok"], good)
        replay = self.click(first, "private-action-one", "owner-one")
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["receipt"]["state"], "unknown")
        self.assertEqual(len(self.backend.calls), 3)

    def test_failed_connection_plan_does_not_claim_reads_work_or_wait_for_foreign_owner(self):
        self.unknown(1, "private-owner", "private-request")
        self.backend.fail()
        plan = self.call("recovery_plan")["plan"]
        self.assertEqual(plan["state"], "connection_repair_available")
        self.assertFalse(plan["reads_available"])
        self.assertTrue(plan["explicit_observation_repair_available"])
        self.assertEqual(plan["next_action"]["tool"], "browser_repair_connection")
        self.assertEqual(plan["next_action"]["params"]["expected_epoch"], self.core.epoch)
        self.assertNotIn("private-owner", json.dumps(plan))
        self.assertNotIn("private-request", json.dumps(plan))
        self.assertEqual(plan["fences"]["unresolved_owners"][0]["stages"], {"unknown": 1})

    def test_healthy_unknown_target_plan_still_requires_reconciliation(self):
        self.unknown(1, "repair-agent", "uncertain-1")
        plan = self.call("recovery_plan", {"page_id": 1})["plan"]
        self.assertEqual(plan["state"], "reconciliation_required")
        self.assertTrue(plan["reads_available"])

    def test_every_live_lease_blocks_repair_even_requesting_owners(self):
        for actor in ("repair-agent", "foreign-agent"):
            with self.subTest(actor=actor):
                context = self.context(1, actor)
                self.backend.fail()
                result = self.repair()
                self.assertEqual(result["error"]["code"], "LEASE_BUSY")
                self.call("release", {"page_id": 1, "lease_token": context["lease_token"]}, actor)
        self.assertEqual(self.backend.repair_calls, [])

    def test_expired_lease_does_not_permanently_block_repair(self):
        self.context()
        self.clock.value = 121
        self.backend.fail()
        self.assertTrue(self.repair()["ok"])

    def test_operator_pause_and_journal_failure_prevent_repair(self):
        self.backend.fail()
        self.call("pause")
        self.assertEqual(self.repair()["error"]["code"], "PAUSED")
        self.assertEqual(self.call("recovery_plan")["plan"]["state"], "operator_paused")
        self.call("resume")
        self.core._journal_fault = True
        self.assertEqual(self.repair()["error"]["code"], "JOURNAL_UNAVAILABLE")
        self.assertEqual(self.backend.repair_calls, [])

    def test_pending_read_or_input_handler_blocks_repair(self):
        self.backend.fail()
        for key in ("pending_read_count", "outstanding_request_count"):
            with self.subTest(key=key):
                self.backend.status["read_recovery"][key] = 1
                self.assertEqual(self.repair()["error"]["code"], "READ_PENDING")
                self.assertEqual(self.call("recovery_plan")["plan"]["state"], "wait_for_read_drain")
                self.backend.status["read_recovery"][key] = 0
        self.assertEqual(self.backend.repair_calls, [])

    def test_late_denial_auth_consent_or_dialog_never_discarded(self):
        self.backend.fail()
        health = self.backend.status["read_recovery"]
        health["late_terminal_notice_pending"] = True
        for code in ("POLICY_DENIED", "AUTH_REQUIRED", "CONSENT_REQUIRED", "DIALOG_OPEN"):
            with self.subTest(code=code):
                health["last_late_code"] = code
                self.assertEqual(self.repair()["error"]["code"], code)
                self.assertFalse(self.call("recovery_plan")["plan"]["explicit_observation_repair_available"])
        self.assertEqual(self.backend.repair_calls, [])

    def test_pending_consent_and_access_denial_are_not_transport_errors(self):
        for state, code in (("awaiting_authorization", "CONSENT_REQUIRED"), ("access_denied", "ACCESS_DENIED")):
            self.backend.status["browser_connection"] = state
            self.assertEqual(self.repair()["error"]["code"], code)
        self.assertEqual(self.backend.repair_calls, [])

    def test_gate_failure_subtypes_are_respected_before_backend_replacement(self):
        self.backend.fail()
        for subtype, code, state in (("explicit_denial", "ACCESS_DENIED", "stopped_for_operation"),
                                      ("authentication_required", "AUTHENTICATION_REQUIRED", "needs_user_action"),
                                      ("consent_required", "CONSENT_REQUIRED", "consent_pending"),
                                      ("dialog_open", "DIALOG_OPEN", "dialog_needs_observation")):
            with self.subTest(subtype=subtype):
                self.backend.status["connection_gate"]["failure"] = {"subtype": subtype, "private": "PRIVATE_URL"}
                self.assertEqual(self.repair()["error"]["code"], code)
                plan = self.call("recovery_plan")["plan"]
                self.assertEqual(plan["state"], state)
                self.assertNotIn("PRIVATE_URL", json.dumps(plan))
        self.assertEqual(self.backend.repair_calls, [])

    def test_pending_handler_plan_precedes_unknown_action_reconciliation(self):
        self.unknown(1, "repair-agent", "uncertain-pending")
        self.backend.status["read_recovery"]["outstanding_request_count"] = 1
        self.assertEqual(self.call("recovery_plan")["plan"]["state"], "wait_for_read_drain")

    def test_healthy_connection_rejected_without_new_helper(self):
        self.assertEqual(self.repair()["error"]["code"], "CONNECTION_REPAIR_NOT_NEEDED")
        self.assertEqual(self.backend.repair_calls, [])

    def test_missing_handler_evidence_blocks_repair(self):
        self.backend.fail()
        del self.backend.status["read_recovery"]["outstanding_request_count"]
        self.assertEqual(self.repair()["error"]["code"], "PROTOCOL_ERROR")
        self.assertFalse(self.call("recovery_plan")["plan"]["explicit_observation_repair_available"])
        self.assertEqual(self.backend.repair_calls, [])

    def test_stale_epoch_and_missing_required_arguments_do_not_start_repair(self):
        self.backend.fail()
        self.assertEqual(self.repair(epoch="obsolete")["error"]["code"], "STALE_EPOCH")
        self.assertEqual(self.call("repair_connection", {"request_id": "repair-1"})["error"]["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.backend.repair_calls, [])

    def test_duplicate_repair_ticket_is_durable_and_does_not_replace_twice(self):
        self.backend.fail()
        old_epoch = self.core.epoch
        original = self.repair(epoch=old_epoch)
        again = self.repair(epoch=old_epoch)
        self.assertTrue(original["ok"])
        self.assertTrue(again["replayed"])
        self.assertEqual(again["proof"], original["proof"])
        self.assertEqual(len(self.backend.repair_calls), 1)
        self.core.close()
        self.core = Controller(self.backend, self.temp.name, clock=self.clock)
        self.assertTrue(self.repair(epoch=old_epoch)["replayed"])
        self.assertEqual(len(self.backend.repair_calls), 1)

    def test_repair_ticket_owner_and_parameter_conflicts(self):
        self.backend.fail()
        old_epoch = self.core.epoch
        self.repair(epoch=old_epoch)
        self.assertEqual(self.repair(epoch=old_epoch, actor="other")["error"]["code"], "REQUEST_OWNER_MISMATCH")
        self.assertEqual(self.repair()["error"]["code"], "REQUEST_CONFLICT")
        self.assertEqual(len(self.backend.repair_calls), 1)

    def test_action_and_repair_ids_share_conflict_namespace(self):
        self.unknown(1, "other", "existing-action")
        self.backend.fail()
        self.assertEqual(self.repair("existing-action")["error"]["code"], "REQUEST_CONFLICT")
        self.assertTrue(self.repair()["ok"])
        self.assertEqual(self.click(self.context(3), "repair-1")["error"]["code"], "REQUEST_CONFLICT")

    def test_zero_pending_counts_never_substitute_for_exit_proof(self):
        self.backend.fail()
        self.backend.bad_proof = True
        old_epoch = self.core.epoch
        result = self.repair(epoch=old_epoch)
        self.assertEqual(result["error"]["code"], "HELPER_RETIREMENT_UNCONFIRMED")
        self.assertEqual(result["repair_ticket"]["state"], "unknown")
        self.assertTrue(self.repair(epoch=old_epoch)["replayed"])
        self.assertEqual(len(self.backend.repair_calls), 1)

    def test_backend_denial_after_preflight_is_preserved_and_not_retried(self):
        self.backend.fail()
        self.backend.repair_error = BrowserError("policy_denied", "PRIVATE_PATH")
        epoch = self.core.epoch
        result = self.repair(epoch=epoch)
        self.assertEqual(result["error"]["code"], "POLICY_DENIED")
        self.assertTrue(self.repair(epoch=epoch)["replayed"])
        self.assertNotIn("PRIVATE_PATH", json.dumps(result))
        self.assertNotIn("PRIVATE_PATH", "\n".join(self.core._db.iterdump()))
        self.assertEqual(len(self.backend.repair_calls), 1)

    def test_unconfirmed_final_helper_drain_keeps_specific_stop_code(self):
        self.backend.fail()
        self.backend.repair_error = BrowserError("helper_drain_unconfirmed", "PRIVATE_READER_DETAIL")
        result = self.repair()
        self.assertEqual(result["error"]["code"], "HELPER_DRAIN_UNCONFIRMED")
        self.assertFalse(result["ok"])
        self.assertNotIn("PRIVATE_READER_DETAIL", json.dumps(result))

    def test_prepared_ticket_survives_controller_crash_without_repeat(self):
        epoch = self.core.epoch
        self.core._db.execute("INSERT INTO connection_repairs VALUES(?,?,?,?,?,?,?,?)",
                              ("crashed-repair", "repair-agent", epoch, self.backend.epoch, "prepared", None, 1, 1))
        self.core.close()
        self.core = Controller(self.backend, self.temp.name, clock=self.clock)
        result = self.repair("crashed-repair", epoch)
        self.assertEqual(result["error"]["code"], "REPAIR_OUTCOME_UNKNOWN")
        self.assertTrue(result["replayed"])
        self.assertEqual(self.backend.repair_calls, [])

    def test_journal_write_failure_before_helper_call_never_replaces(self):
        self.backend.fail()
        self.core._db = FaultingConnection(self.core._db, lambda sql: sql.startswith("INSERT INTO connection_repairs"))
        self.assertEqual(self.repair()["error"]["code"], "JOURNAL_UNAVAILABLE")
        self.assertEqual(self.backend.repair_calls, [])

    def test_journal_failure_after_replacement_never_repeats_the_repair(self):
        self.backend.fail()
        epoch = self.core.epoch
        self.core._db = FaultingConnection(self.core._db, lambda sql: sql.startswith("UPDATE connection_repairs SET state="))
        result = self.repair(epoch=epoch)
        self.assertEqual(result["error"]["code"], "JOURNAL_UNAVAILABLE")
        again = self.repair(epoch=epoch)
        self.assertEqual(again["error"]["code"], "REPAIR_OUTCOME_UNKNOWN")
        self.assertTrue(again["replayed"])
        self.assertEqual(len(self.backend.repair_calls), 1)

    def test_replacement_failure_retains_verified_helper_exit_without_claiming_success(self):
        self.backend.fail()
        old_backend_epoch = self.backend.epoch
        def fail_after_exit(*, expected_backend_epoch):
            self.backend.repair_calls.append(expected_backend_epoch)
            self.backend.epoch = "failed-new-generation"
            error = BrowserError("backend_unavailable", "PRIVATE_STARTUP_ERROR")
            error.diagnostics = {"owned_helper_exit_verified": True, "previous_epoch": old_backend_epoch,
                                 "epoch": self.backend.epoch, "phase": "helper_replacement"}
            raise error
        self.backend.repair_connection = fail_after_exit
        epoch = self.core.epoch
        result = self.repair(epoch=epoch)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "BACKEND_UNAVAILABLE")
        self.assertTrue(result["proof"]["owned_helper_exit_verified"])
        self.assertFalse(result["proof"]["replacement_completed"])
        self.assertNotEqual(result["epoch"], epoch)
        self.assertTrue(self.repair(epoch=epoch)["replayed"])
        self.assertEqual(len(self.backend.repair_calls), 1)
        self.assertNotIn("PRIVATE_STARTUP_ERROR", "\n".join(self.core._db.iterdump()))

    def test_coordination_snapshot_nonblocking_and_contains_only_internal_identity(self):
        self.unknown(1, "other", "retained-action")
        snapshot = self.core.coordination_snapshot()
        self.assertEqual(snapshot["actions"][0]["request_id"], "retained-action")
        self.assertNotIn("PRIVATE_ERROR", json.dumps(snapshot))
        self.assertTrue(self.core.is_idle())
        acquired = threading.Event()
        release = threading.Event()
        def hold():
            with self.core._lock:
                acquired.set()
                release.wait(5)
        thread = threading.Thread(target=hold)
        thread.start()
        self.assertTrue(acquired.wait(2))
        try:
            self.assertEqual(self.core.coordination_snapshot(), {"busy": True})
            self.assertFalse(self.core.is_idle())
        finally:
            release.set()
            thread.join(3)

    def test_connection_diagnostics_preserves_failed_gate_provenance_without_actor_data(self):
        self.unknown(1, "foreign-owner", "foreign-request")
        before = self.action_rows()
        self.backend.fail()
        self.backend.status.update(transport="connected", private="PRIVATE_URL")
        self.backend.status["connection_gate"].update(fresh=True, attempt_count=1,
            deferred_for_pending_handler=False, failure={"subtype": "endpoint_unavailable",
                "phase": "connection_attempt", "timestamp": "2026-12-02T12:00:00.000Z",
                "event_id": "11111111-1111-1111-1111-111111111111", "private": "PRIVATE_URL"})
        self.backend.status["read_recovery"].update(active_caller_count=0, unsettled_dispatch_count=0,
            pending_approval_possible=False, owned_helper_exit_observed=False)
        status = self.core.connection_diagnostics()
        self.assertTrue(status["read_only"])
        self.assertTrue(status["connection_observed"])
        self.assertEqual(status["epoch"], self.core.epoch)
        gate = status["connection"]["connection_gate"]
        self.assertTrue(gate["fresh"])
        self.assertEqual(gate["failure"]["phase"], "connection_attempt")
        self.assertEqual(gate["failure"]["event_id"], "11111111-1111-1111-1111-111111111111")
        self.assertFalse(status["connection"]["read_recovery"]["pending_approval_possible"])
        for private in ("PRIVATE_URL", "foreign-owner", "foreign-request"):
            self.assertNotIn(private, json.dumps(status))
        self.assertEqual(self.action_rows(), before)
        self.assertEqual(len(self.backend.calls), 1)
        self.assertEqual(self.backend.repair_calls, [])

    def test_connection_diagnostics_does_not_wait_for_busy_controller_or_call_backend(self):
        acquired, release = threading.Event(), threading.Event()
        def hold():
            with self.core._lock:
                acquired.set()
                release.wait(5)
        def unexpected_status():
            self.fail("A busy controller must not query its backend")
        self.backend.connection_status = unexpected_status
        thread = threading.Thread(target=hold)
        thread.start()
        self.assertTrue(acquired.wait(2))
        try:
            self.assertEqual(self.core.connection_diagnostics(),
                             {"busy": True, "read_only": True, "connection_observed": False})
        finally:
            release.set()
            thread.join(3)

    def test_connection_diagnostics_cannot_invent_freshness_from_malformed_or_failed_status(self):
        self.backend.status["connection_gate"].update(fresh="true", attempt_count=True,
            failure={"subtype": "endpoint_unavailable", "phase": "PRIVATE_VALUE",
                     "event_id": "PRIVATE_ID", "timestamp": "PRIVATE_TIME"})
        self.backend.status["read_recovery"].update(active_caller_count=False, pending_approval_possible=0)
        status = self.core.connection_diagnostics()["connection"]
        self.assertNotIn("fresh", status["connection_gate"])
        self.assertNotIn("attempt_count", status["connection_gate"])
        self.assertEqual(status["connection_gate"]["failure"], {"subtype": "endpoint_unavailable"})
        self.assertNotIn("active_caller_count", status["read_recovery"])
        self.assertNotIn("pending_approval_possible", status["read_recovery"])
        def unavailable():
            raise BrowserError("connection_lost", "PRIVATE_DETAIL")
        self.backend.connection_status = unavailable
        status = self.core.connection_diagnostics()
        self.assertFalse(status["connection_observed"])
        self.assertEqual(status["connection"], {"browser_connection": "unknown"})
        self.assertNotIn("PRIVATE", json.dumps(status))

    def test_connection_diagnostics_retains_complete_attempt_proof_without_synthesizing_legacy_proof(self):
        self.backend.fail()
        attempt = {"helper_instance": "11111111-1111-1111-1111-111111111111",
                   "attempt_id": "22222222-2222-2222-2222-222222222222", "settled": True,
                   "outcome": "transport_failed", "terminal_source": "node_transport_error",
                   "transport_code": "ECONNREFUSED"}
        gate = self.backend.status["connection_gate"]
        gate.update(fresh=True, attempt={**attempt, "private": "PRIVATE_DETAIL"})
        actual = self.core.connection_diagnostics()["connection"]["connection_gate"]["attempt"]
        self.assertEqual(actual, attempt)
        for key, invalid in (("helper_instance", "PRIVATE_URL"), ("attempt_id", "PRIVATE_PATH"),
                             ("settled", "true"), ("outcome", "success"),
                             ("terminal_source", "timeout_guess"), ("transport_code", "EACCES")):
            with self.subTest(field=key):
                gate["attempt"] = {**attempt, key: invalid}
                status = self.core.connection_diagnostics()["connection"]["connection_gate"]
                self.assertNotIn("attempt", status)
        gate.pop("attempt")
        gate["failure"] = {"subtype": "endpoint_unavailable", "phase": "connection_attempt"}
        self.assertNotIn("attempt", self.core.connection_diagnostics()["connection"]["connection_gate"])

    def test_failed_connection_attempt_outgrows_old_consent_incident_without_replaying_action(self):
        self.unknown(1, "foreign-owner", "retained-uncertain-action")
        before = self.action_rows()
        self.backend.status.update(browser_connection="awaiting_authorization")
        self.backend.status["connection_gate"].update(state="pending", fresh=True)
        self.backend.read_failures = [BrowserError("consent_required", "fixture pending approval")]
        pending = self.call("list_pages")
        self.assertEqual(pending["error"]["code"], "CONSENT_REQUIRED")
        self.assertEqual(self.call("recovery_plan")["plan"]["state"], "consent_pending")
        self.backend.fail()
        self.backend.status["connection_gate"].update(fresh=True, failure={
            "subtype": "endpoint_unavailable", "phase": "connection_attempt"})
        plan = self.call("recovery_plan")["plan"]
        self.assertEqual(plan["next_action"]["tool"], "browser_repair_connection")
        self.assertTrue(self.repair()["ok"])
        self.assertEqual(before, self.action_rows())
        self.assertEqual(len(self.backend.calls), 1)

    def test_failed_attempt_diagnostics_preserve_late_protected_stop(self):
        self.backend.fail()
        self.backend.status["connection_gate"].update(fresh=True, failure={
            "subtype": "endpoint_unavailable", "phase": "connection_attempt"})
        health = self.backend.status["read_recovery"]
        for code in ("POLICY_DENIED", "AUTHENTICATION_REQUIRED", "CONSENT_REQUIRED", "DIALOG_OPEN"):
            with self.subTest(code=code):
                health.update(late_terminal_notice_pending=True, last_late_code=code)
                status = self.core.connection_diagnostics()["connection"]
                self.assertEqual(status["read_recovery"]["last_late_code"], code)
                self.assertFalse(self.call("recovery_plan")["plan"]["explicit_observation_repair_available"])
                self.assertEqual(self.repair()["error"]["code"], code)
        self.assertEqual(self.backend.repair_calls, [])

    def test_liveness_is_informational_and_cannot_clear_unknowns(self):
        self.unknown(1, "departed-owner", "retained-action")
        self.core._owner_liveness = lambda actor: {"state": "exited", "secret": "DO_NOT_LOG"}
        summary = self.call("recovery_status")["fences"]["unresolved_owners"][0]
        self.assertEqual(summary["liveness"], "exited")
        self.assertNotIn("DO_NOT_LOG", json.dumps(summary))
        self.assertEqual(self.action_rows()[0]["state"], "unknown")
        self.core._owner_liveness = lambda actor: 1 / 0
        self.assertEqual(self.call("recovery_status")["fences"]["unresolved_owners"][0]["liveness"], "unknown")

    def test_core_repair_with_real_owned_subprocess_preserves_foreign_receipts(self):
        self.unknown(1, "owner-one", "foreign-action-one")
        self.unknown(2, "owner-two", "foreign-action-two")
        before = self.action_rows()
        backend = GoogleBackend()
        children = []
        def start_protocol_fixture():
            rpc = StdioRPC([sys.executable, "-B", "-u", "-c", SERVER.replace("STATUS_DELAY", "0")], timeout=1)
            children.append(rpc)
            self.addCleanup(rpc.close)
            rpc.request("ping")
            backend._rpc = rpc
        backend._start = start_protocol_fixture
        start_protocol_fixture()
        old_rpc = backend._rpc
        with self.assertRaises(BrowserError) as caught:
            old_rpc.request("tools/call", {"name": "click", "arguments": {"delay": 0.3}}, mutation=True, timeout=0.02)
        self.assertEqual(caught.exception.code, "transport_timeout")
        self.assertEqual(old_rpc.health()["outstanding_request_count"], 0)
        self.assertEqual(old_rpc.health()["unsettled_dispatch_count"], 1)
        backend._connection_state = "reconnect_required"
        self.core.backend = backend
        epoch = self.core.epoch
        result = self.repair(epoch=epoch)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["proof"]["owned_helper_exit_verified"])
        self.assertIsNotNone(old_rpc.process.poll())
        self.assertIsNone(backend._rpc.process.poll())
        self.assertNotEqual(old_rpc.process.pid, backend._rpc.process.pid)
        self.assertNotEqual(epoch, result["epoch"])
        self.assertEqual(before, self.action_rows())
        self.assertTrue(self.repair(epoch=epoch)["replayed"])
        self.assertEqual(len(children), 2)

    def test_already_exited_helper_with_retained_pure_read_does_not_trap_observation(self):
        self.unknown(1, "foreign-owner", "foreign-action")
        before = self.action_rows()
        backend = GoogleBackend()
        def start():
            rpc = StdioRPC([sys.executable, "-B", "-u", "-c", SERVER.replace("STATUS_DELAY", "0")], timeout=1)
            self.addCleanup(rpc.close)
            rpc.request("ping")
            backend._rpc = rpc
        backend._start = start
        start()
        old = backend._rpc
        with self.assertRaises(BrowserError) as caught:
            old.request("tools/call", {"name": "take_snapshot", "arguments": {"delay": 30}}, timeout=0.02)
        self.assertEqual(caught.exception.code, "read_timeout")
        old.process.terminate()
        old.process.wait(5)
        old._reader.join(1)
        self.assertEqual(old.health()["pending_read_count"], 1)
        self.assertTrue(old.health()["dead_helper_read_retirement_eligible"])
        self.core.backend = backend
        self.assertEqual(self.call("recovery_plan")["plan"]["state"], "connection_repair_available")
        result = self.repair()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["proof"]["retired_pending_read_count"], 1)
        self.assertEqual(before, self.action_rows())
        self.assertIsNone(backend._rpc.process.poll())

    def test_dead_read_eligibility_flag_never_retires_live_draining_helper(self):
        self.backend.fail()
        self.backend.status["read_recovery"].update(state="draining", pending_read_count=1,
            outstanding_request_count=1, dead_helper_read_retirement_eligible=True)
        self.assertEqual(self.repair()["error"]["code"], "READ_PENDING")
        self.assertEqual(self.call("recovery_plan")["plan"]["state"], "wait_for_read_drain")
        self.assertEqual(self.backend.repair_calls, [])


if __name__ == "__main__":
    unittest.main()
